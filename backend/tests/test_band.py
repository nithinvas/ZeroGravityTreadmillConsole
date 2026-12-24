"""The wrist band: its protocol, staying connected, measuring while worn, and the session.

The protocol figures are the ones the real JCVital V8 sent on 11 December 2026.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from treadmill.api.app import create_app
from treadmill.band import controller as band_module
from treadmill.band import protocol as p
from treadmill.band.controller import (
    EXERCISE_SILENT_S,
    EXPIRE_S,
    HR_MEASURE_S,
    SPO2_MEASURE_S,
    BandController,
    BandState,
)
from treadmill.band.link import SimulatedBand
from treadmill.belt.controller import TreadmillController
from treadmill.belt.link import SimulatedTreadmill
from treadmill.device.simulator import CELL_COUNTS_PER_KG, ZERO_OFFSETS, SimulatedBoard
from treadmill.logs import setup_logging
from treadmill.service import Console, ConsoleConfig

# ---- the protocol -----------------------------------------------------------


def test_commands_match_what_the_band_accepted() -> None:
    # Written to the band on 11 Dec, byte for byte; real-time now asks for the
    # temperature too, as JCVital's own example does (23 Dec).
    assert p.real_time(True).hex() == "0901010000000000000000000000000b"
    assert p.measure(p.Measurement.SPO2, 60, start=True).hex() == "280301003c0000000000000000000068"
    assert p.measure(p.Measurement.HEART_RATE, 30, start=True).hex() == "280201001e0000000000000000000049"
    assert len(p.battery()) == 16 and p.battery()[0] == 0x13


def test_the_v8_numbers_spo2_three_not_two() -> None:
    # The 2301 SDK's numbering (SpO2 = 2) is a heart-rate measurement on the V8.
    assert p.Measurement.SPO2 == 3 and p.Measurement.HEART_RATE == 2


def test_a_real_packet_from_the_band_is_read() -> None:
    packet = bytes.fromhex("09b0040000450e00005c00000081020000050000003b4b016162626033000000")
    reading = p.parse(packet)
    assert reading == p.RealTime(steps=1200, heart_rate_bpm=59, spo2_percent=97, skin_temp_c=33.1)


def test_zeros_off_the_wrist_are_no_reading() -> None:
    packet = bytes.fromhex("094b000000d90000000400000026000000000000000015010000000000000000")
    reading = p.parse(packet)
    assert reading == p.RealTime(steps=75, heart_rate_bpm=None, spo2_percent=None, skin_temp_c=27.7)


def test_a_short_packet_gives_what_it_has() -> None:
    assert p.parse(bytes.fromhex("09b004000045")) == p.RealTime(1200, None, None, None)
    assert p.parse(b"") is None
    assert p.parse(bytes([0x13, 93]) + bytes(14)) == p.Battery(93)


# ---- the controller ---------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def band_and_controller(registered: bool = True) -> tuple[SimulatedBand, BandController, Clock]:
    band = SimulatedBand(tick_s=0, spo2_after_s=10, hr_after_s=12)
    if registered:
        band.address = SimulatedBand.ADDRESS
    clock = Clock()
    return band, BandController(band, clock=clock), clock


async def run_for(band: SimulatedBand, controller: BandController, clock: Clock, seconds: int) -> None:
    for _ in range(int(seconds)):
        clock.t += 1
        band.advance(1)
        await controller.watch_once()


async def test_no_band_registered_means_no_connection_at_all() -> None:
    band, controller, _ = band_and_controller(registered=False)
    await controller.watch_once()
    assert band.connect_attempts == 0
    assert controller.state is BandState.NOT_REGISTERED


async def test_it_connects_only_to_the_registered_band() -> None:
    band, controller, _ = band_and_controller()
    band.address = "AA:BB:CC:DD:EE:FF"       # registered to some other band
    await controller.watch_once()
    assert not controller.ready and band.connect_attempts == 1
    await controller.register(SimulatedBand.ADDRESS)
    await controller.watch_once()
    assert controller.ready


async def test_a_worn_band_measures_heart_rate_then_spo2_in_turn() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    assert controller.worn is True
    assert any(w[0] == p.OP_MEASURE and w[1] == p.Measurement.HEART_RATE and w[2] == 1 for w in band.written)
    await run_for(band, controller, clock, 15)
    v = controller.vitals()
    assert 70 <= v["heart_rate_bpm"] <= 74 and v["spo2_percent"] is None
    assert v["heart_rate_age_s"] is not None and v["heart_rate_age_s"] <= 1
    assert v["skin_temp_c"] == pytest.approx(33.4)
    await run_for(band, controller, clock, HR_MEASURE_S + 15)       # now the SpO2 turn
    assert any(w[0] == p.OP_MEASURE and w[1] == p.Measurement.SPO2 and w[2] == 1 for w in band.written)
    v = controller.vitals()
    assert v["spo2_percent"] == 97
    assert v["heart_rate_bpm"] is not None          # the last heart rate, still recent enough


async def test_the_leftover_heart_rate_during_spo2_is_not_taken_as_a_reading() -> None:
    """The real band keeps its last heart rate in the packet while SpO2 runs."""
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, HR_MEASURE_S + 15)       # into the SpO2 turn
    taken = controller.heart_rate.at
    await run_for(band, controller, clock, 20)
    assert controller.heart_rate.at == taken        # nothing new, though the byte is not zero
    assert controller.vitals()["heart_rate_age_s"] >= 20


async def test_no_heart_rate_without_a_heart_rate_measurement() -> None:
    _, controller, clock = band_and_controller()
    controller._kind = p.Measurement.SPO2
    controller._on_packet(p.real_time_packet(heart_rate_bpm=59, spo2_percent=97, skin_temp_c=33.0))
    v = controller.vitals()
    assert v["heart_rate_bpm"] is None and v["spo2_percent"] == 97


async def test_an_unworn_band_gives_no_readings() -> None:
    band, controller, clock = band_and_controller()
    band.worn = False
    await controller.watch_once()
    await run_for(band, controller, clock, 10)
    assert controller.worn is False
    # A short check runs (see test_off_the_wrist_it_only_checks_now_and_then), and finds nothing.
    assert controller.vitals()["heart_rate_bpm"] is None and controller.vitals()["spo2_percent"] is None


async def test_taking_the_band_off_hides_its_last_pulse_at_once() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, 40)
    assert controller.vitals()["heart_rate_bpm"] is not None
    band.worn = False
    await run_for(band, controller, clock, 6)
    v = controller.vitals()
    assert v["worn"] is False and v["heart_rate_bpm"] is None and v["spo2_percent"] is None
    assert v["skin_temp_c"] == 26.5


async def test_taking_the_band_off_stops_the_measurement_and_putting_it_on_restarts_it() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    assert controller.measuring
    band.worn = False
    await run_for(band, controller, clock, 6)          # the next keep-alive reads 26.5 °C
    assert not controller.measuring
    assert any(w[0] == p.OP_MEASURE and w[2] == 0 for w in band.written)      # stopped
    band.worn = True
    await run_for(band, controller, clock, 6)
    assert controller.measuring


async def test_measurements_follow_one_another_with_a_stop_between() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, HR_MEASURE_S + SPO2_MEASURE_S + 15)
    starts = [w for w in band.written if w[0] == p.OP_MEASURE and w[2] == 1]
    stops = [w for w in band.written if w[0] == p.OP_MEASURE and w[2] == 0]
    assert [w[1] for w in starts] == [p.Measurement.HEART_RATE, p.Measurement.SPO2, p.Measurement.HEART_RATE]
    assert len(stops) == 2


async def test_the_link_is_kept_alive_every_few_seconds() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    before = sum(1 for w in band.written if w[0] == p.OP_REAL_TIME)
    await run_for(band, controller, clock, 20)
    after = sum(1 for w in band.written if w[0] == p.OP_REAL_TIME)
    assert after - before >= 3


async def test_old_readings_expire() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, 40)
    assert controller.vitals()["heart_rate_bpm"] is not None
    band.lose_connection()
    assert band_module.RETRY_DELAYS_S[-1] == 60.0
    clock.t += EXPIRE_S + 1
    await controller.watch_once()
    v = controller.vitals()
    assert v["heart_rate_bpm"] is None and v["spo2_percent"] is None and v["connected"] is False


async def test_a_dropped_band_is_reconnected() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    band.lose_connection()
    await controller.watch_once()
    assert controller.state is BandState.FAILED and controller.link_lost
    band.powered = True
    clock.t += 3
    await controller.watch_once()
    assert controller.ready and not controller.link_lost


async def test_an_operators_disconnect_is_respected() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await controller.disconnect()
    clock.t += 100
    await controller.watch_once()
    assert not controller.ready and band.connect_attempts == 1


async def test_scan_lists_the_band_and_marks_the_registered_one() -> None:
    band, controller, _ = band_and_controller()
    found = await controller.scan()
    assert found == [{"name": SimulatedBand.DEVICE_NAME, "address": SimulatedBand.ADDRESS,
                      "rssi": -52, "registered": True, "connected": False}]
    await controller.watch_once()
    found = await controller.scan()         # connected bands stop advertising: still listed
    assert found[0]["connected"] is True


# ---- through the console and the API ----------------------------------------


def console_for(tmp_path: Path, band: SimulatedBand) -> Console:
    setup_logging(None, console=False)
    return Console(SimulatedBoard(rate_hz=500.0, cadence_spm=110.0),
                   ConsoleConfig(data_dir=tmp_path, nominal_rate_hz=500.0),
                   TreadmillController(SimulatedTreadmill(broadcast_s=0.2)),
                   band=BandController(band))


def wait_for(predicate, timeout_s: float = 4.0) -> bool:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def fast_band() -> SimulatedBand:
    return SimulatedBand(tick_s=0.1, spo2_after_s=0.2, hr_after_s=0.3)


def test_register_through_the_api_and_it_is_kept(tmp_path: Path) -> None:
    band = fast_band()
    with TestClient(create_app(console_for(tmp_path, band))) as c:
        assert c.get("/api/band").json()["state"] == "not_registered"
        found = c.post("/api/band/scan").json()["found"]
        assert [f["address"] for f in found] == [SimulatedBand.ADDRESS]
        c.post("/api/band/register", json={"address": SimulatedBand.ADDRESS, "name": "JCV8B SIM001"})
        assert wait_for(lambda: c.get("/api/band").json()["connected"])
        assert c.get("/api/status").json()["band"]["registered_name"] == "JCV8B SIM001"
        assert c.post("/api/band/register", json={"address": "no spaces"}).status_code == 400

    fresh = fast_band()
    console_for(tmp_path, fresh)
    assert fresh.address == SimulatedBand.ADDRESS


def test_the_session_shows_and_saves_the_bands_readings(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(band_module, "HR_MEASURE_S", 2)      # quick turns, so both values come
    monkeypatch.setattr(band_module, "SPO2_MEASURE_S", 2)
    monkeypatch.setattr(band_module, "HR_IGNORE_FIRST_S", 0.0)
    band = fast_band()
    band.address = SimulatedBand.ADDRESS
    band.heart_rate_bpm, band.spo2_percent = 88, 96
    with TestClient(create_app(console_for(tmp_path, band))) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        assert wait_for(lambda: c.get("/api/band").json()["heart_rate_bpm"] is not None)
        c.post("/api/band/spo2")            # the onboarding: SpO2 first, at rest
        assert wait_for(lambda: c.get("/api/band").json()["spo2_percent"] == 96, timeout_s=10)
        live = c.post("/api/sessions", json={"patient_name": "Asha Rao",
                                             "without_treadmill": True}).json()
        session_id = live["id"]
        assert wait_for(lambda: (c.get("/api/status").json()["session"]["operation"]
                                 .get("heart_rate_bpm") or 0) > 0)
        op = c.get("/api/status").json()["session"]["operation"]
        assert 86 <= op["heart_rate_bpm"] <= 90
        assert op["vitals"]["spo2_percent"] == 96
        assert op["vitals"]["skin_temp_c"] == pytest.approx(33.4)
        # Mid-session the band cannot be changed or dropped.
        for path, body in (("/api/band/disconnect", None), ("/api/band/scan", None),
                           ("/api/band/register", {"address": None})):
            assert c.post(path, json=body).status_code == 409, path
        # Exercise mode: heart rate every second.
        assert wait_for(lambda: c.get("/api/band").json()["continuous_hr"], timeout_s=10)
        time.sleep(2.2)
        c.post("/api/sessions/current/stop", json={})
        detail = c.get(f"/api/sessions/{session_id}").json()
        vitals_csv = c.get(f"/api/sessions/{session_id}/files/vitals.csv")
    assert vitals_csv.status_code == 200 and "heart_rate_bpm" in vitals_csv.text
    summary = detail["summary"]["operation"]["vitals"]
    assert summary["resting_spo2_percent"] == 96 and 86 <= summary["heart_rate_mean"] <= 90


def test_the_simulator_can_take_the_band_off(tmp_path: Path) -> None:
    band = fast_band()
    band.address = SimulatedBand.ADDRESS
    with TestClient(create_app(console_for(tmp_path, band))) as c:
        assert wait_for(lambda: c.get("/api/band").json()["worn"] is True)
        c.post("/api/simulator/band", json={"worn": False})
        assert wait_for(lambda: c.get("/api/band").json()["worn"] is False, timeout_s=8)


async def test_worn_with_no_readings_for_a_minute_is_flagged() -> None:
    band, controller, clock = band_and_controller()
    band.spo2_after_s = band.hr_after_s = 10_000      # the sensor never sees a pulse
    await controller.watch_once()
    await run_for(band, controller, clock, 50)
    assert controller.vitals()["no_data"] is False     # still within the normal wait
    await run_for(band, controller, clock, 15)
    assert controller.vitals()["no_data"] is True


async def test_readings_arriving_means_no_fault() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, 90)
    assert controller.vitals()["no_data"] is False


async def test_a_drop_while_worn_is_told_apart_from_a_drop_off_the_wrist() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    band.lose_connection()
    await controller.watch_once()
    assert controller.snapshot()["lost_while_worn"] is True

    band2, controller2, _ = band_and_controller()
    band2.worn = False
    await controller2.watch_once()
    band2.lose_connection()
    await controller2.watch_once()
    assert controller2.snapshot()["link_lost"] is True
    assert controller2.snapshot()["lost_while_worn"] is False


# ---- a band that reads cool on a real wrist (12 Dec 2026, on the rig: 27.5 °C) ----


async def test_a_worn_band_that_reads_cool_is_found_worn_by_its_readings() -> None:
    band, controller, clock = band_and_controller()
    band.skin_temp_c = 27.5                 # on the wrist, but below the "worn" temperature
    await controller.watch_once()
    assert controller.worn is False         # the temperature alone says off...
    await run_for(band, controller, clock, 15)
    v = controller.vitals()
    assert v["worn"] is True and 70 <= v["heart_rate_bpm"] <= 74     # ...the heart rate says on
    await run_for(band, controller, clock, 30)
    assert controller.measuring             # and it keeps measuring, on a cool reading


async def test_a_cool_band_stays_worn_between_packets_without_readings() -> None:
    band, controller, clock = band_and_controller()
    band.skin_temp_c = 27.5
    await controller.watch_once()
    await run_for(band, controller, clock, 15)
    # A measurement ends and the next starts: SpO2 pauses for ~10 s, the keep-alive
    # still brings 27.5 °C. That must not flip it to "taken off".
    await run_for(band, controller, clock, HR_MEASURE_S + SPO2_MEASURE_S + 30)
    assert controller.worn is True
    assert not any(n["text"].startswith("Band taken off") for n in controller.log)


async def test_a_cool_band_taken_off_is_noticed_when_its_readings_stop() -> None:
    band, controller, clock = band_and_controller()
    band.skin_temp_c = 27.5
    await controller.watch_once()
    await run_for(band, controller, clock, 40)
    band.worn = False
    await run_for(band, controller, clock, band_module.READINGS_HOLD_S + 6)
    v = controller.vitals()
    assert v["worn"] is False and v["heart_rate_bpm"] is None


async def test_off_the_wrist_it_only_checks_now_and_then() -> None:
    band, controller, clock = band_and_controller()
    band.worn = False
    await controller.watch_once()
    await run_for(band, controller, clock, band_module.PROBE_S + 5)
    assert controller.worn is False and not controller.measuring     # the check found nothing

    def starts() -> int:
        return sum(1 for w in band.written if w[0] == p.OP_MEASURE and w[2] == 1)

    assert starts() == 1
    await run_for(band, controller, clock, band_module.PROBE_EVERY_S)
    assert starts() == 2                    # the next check, minutes later


async def test_during_a_session_it_measures_whatever_the_temperature() -> None:
    band, controller, clock = band_and_controller()
    band.worn = False
    controller.session_active = True
    await controller.watch_once()
    await run_for(band, controller, clock, band_module.PROBE_S + 20)
    assert controller.measuring             # no checking-and-giving-up mid-session


def test_the_console_tells_the_band_when_a_session_runs(tmp_path: Path) -> None:
    band = fast_band()
    band.address = SimulatedBand.ADDRESS
    console = console_for(tmp_path, band)
    with TestClient(create_app(console)) as c:
        c.post("/api/calibration", json={"zeros": list(ZERO_OFFSETS),
                                         "counts_per_kg": list(CELL_COUNTS_PER_KG)})
        assert console.band.session_active is False
        started = c.post("/api/sessions", json={"patient_name": "Asha", "without_treadmill": True})
        assert started.status_code == 200, started.text
        assert console.band.session_active is True
        c.post("/api/sessions/current/stop", json={})
        assert console.band.session_active is False


async def test_the_last_raw_packets_are_kept_for_diagnosis() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, 15)
    raw = controller.snapshot()["recent_packets"]
    assert 1 <= len(raw) <= 6
    assert all(len(bytes.fromhex(r["hex"].replace(" ", ""))) in (16, 32) for r in raw)


# ---- during a session: heart rate every second (exercise mode) -------------


def test_exercise_mode_packets_are_read() -> None:
    assert p.exercise(p.ExerciseAction.START).hex()[:6] == "190109"     # start, Walk
    assert p.exercise_heartbeat()[0] == 0x17 and len(p.exercise_heartbeat()) == 16
    assert p.wear_detection(True)[:2] == bytes([0x86, 1])
    assert p.parse(p.exercise_packet(heart_rate_bpm=84, steps=300)) == p.ExerciseData(84, 300)
    assert p.parse(p.exercise_packet(heart_rate_bpm=0, steps=3)) == p.ExerciseData(None, 3)
    assert p.parse(bytes([0x18, 0xFF, 0x02]) + bytes(13)) == p.ExerciseEnded(auto=True)
    assert p.parse(bytes([0x18, 0xAA, 0x01]) + bytes(13)) == p.ExercisePrompt(1)
    assert p.parse(bytes.fromhex("19012409031551470000000000f7")) == p.ExerciseReply(ok=True)
    assert p.parse(bytes([0xA6]) + bytes(15)) == p.ExerciseReply(ok=False)
    assert p.parse(bytes([0x86, 2, 0]) + bytes(14)) == p.WearReply(event=2, worn=False)
    assert p.parse(bytes([0x86, 3, 0]) + bytes(14)) == p.WearReply(event=3, worn=None)


def written(band: SimulatedBand, op: int, *head: int) -> int:
    return sum(1 for w in band.written if w[0] == op and tuple(w[1:1 + len(head)]) == head)


async def session_started(**band_options: object) -> tuple[SimulatedBand, BandController, Clock]:
    band = SimulatedBand(tick_s=0, spo2_after_s=10, hr_after_s=8, **band_options)  # type: ignore[arg-type]
    band.address = SimulatedBand.ADDRESS
    clock = Clock()
    controller = BandController(band, clock=clock)
    await controller.watch_once()
    controller.session_active = True
    return band, controller, clock


async def test_a_session_runs_exercise_mode_and_heart_rate_comes_every_second() -> None:
    band, controller, clock = await session_started()
    await run_for(band, controller, clock, 15)
    assert band.in_exercise and controller.continuous_hr
    assert written(band, p.OP_EXERCISE, p.ExerciseAction.START, p.WALK) == 1
    taken = []
    for _ in range(10):
        await run_for(band, controller, clock, 1)
        taken.append(controller.heart_rate.at)
    assert len(set(taken)) == 10                     # a new heart rate every second
    assert written(band, p.OP_EXERCISE_HEARTBEAT) >= 20     # the host's heartbeat, every second
    v = controller.vitals()
    assert 70 <= v["heart_rate_bpm"] <= 74 and v["continuous_hr"] is True
    # No heart-rate measurement in turns: exercise mode gives it.
    assert written(band, p.OP_MEASURE, p.Measurement.HEART_RATE, 1) <= 1


async def test_a_band_without_exercise_mode_falls_back_to_measuring_in_turns() -> None:
    band, controller, clock = await session_started(exercise_supported=False)
    await run_for(band, controller, clock, EXERCISE_SILENT_S + 20)
    assert not controller.continuous_hr
    assert written(band, p.OP_MEASURE, p.Measurement.HEART_RATE, 1) >= 1
    assert controller.vitals()["heart_rate_bpm"] is not None


async def test_exercise_mode_is_restarted_when_the_band_ends_it() -> None:
    band, controller, clock = await session_started()
    await run_for(band, controller, clock, 15)
    band._exercise_s = None                          # the band gives up on the walk
    band._emit(bytes([0x18, 0xFF, 0x02]) + bytes(13))
    await run_for(band, controller, clock, 10)
    assert band.in_exercise and written(band, p.OP_EXERCISE, p.ExerciseAction.START) == 2


async def test_a_mode_left_running_is_ended_then_started_again() -> None:
    band = SimulatedBand(tick_s=0, spo2_after_s=10, hr_after_s=8)
    band.address = SimulatedBand.ADDRESS
    clock = Clock()
    controller = BandController(band, clock=clock)
    await controller.watch_once()
    band._exercise_s = 500.0                         # from a console that was restarted
    controller.session_active = True
    await run_for(band, controller, clock, 25)
    assert written(band, p.OP_EXERCISE, p.ExerciseAction.END) == 1
    assert written(band, p.OP_EXERCISE, p.ExerciseAction.START) == 2
    assert controller.continuous_hr and controller.vitals()["heart_rate_bpm"] is not None


async def test_the_end_of_the_session_ends_exercise_mode() -> None:
    band, controller, clock = await session_started()
    await run_for(band, controller, clock, 15)
    controller.session_active = False
    await run_for(band, controller, clock, 2)
    assert not band.in_exercise and written(band, p.OP_EXERCISE, p.ExerciseAction.END) == 1
    assert not controller.continuous_hr


async def test_the_bands_own_removal_report_wins_over_a_warm_temperature() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    assert written(band, p.OP_WEAR, 1) == 1          # wear detection switched on
    await run_for(band, controller, clock, 15)
    assert controller.worn is True and controller.vitals()["heart_rate_bpm"] is not None
    band._emit(bytes([0x86, 2, 0]) + bytes(14))      # taken off...
    band._emit(p.real_time_packet(skin_temp_c=33.0))  # ...and still warm
    assert controller.worn is False and controller.vitals()["heart_rate_bpm"] is None


# ---- SpO2 first, in the onboarding ------------------------------------------


async def test_the_onboarding_gets_spo2_first_and_the_session_keeps_it() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    await run_for(band, controller, clock, 20)          # a heart-rate turn is under way
    assert controller._kind == p.Measurement.HEART_RATE
    assert controller.request_spo2() is True             # the onboarding opens
    await run_for(band, controller, clock, 5)
    assert controller._kind == p.Measurement.SPO2         # the heart rate made way
    await run_for(band, controller, clock, 20)
    assert controller.vitals()["spo2_percent"] == 97
    assert controller.request_spo2() is False            # a fresh one: no need again
    await run_for(band, controller, clock, 60)           # the onboarding goes on
    if controller._kind == p.Measurement.SPO2:
        await run_for(band, controller, clock, 65)       # (the idle cycle's own SpO2 turn)
    controller.session_active = True                     # the session starts
    spo2_starts = written(band, p.OP_MEASURE, p.Measurement.SPO2, 1)
    await run_for(band, controller, clock, 300)
    assert written(band, p.OP_MEASURE, p.Measurement.SPO2, 1) == spo2_starts   # none in the session
    assert controller.vitals()["spo2_percent"] == 97     # the resting reading is kept


async def test_a_session_started_mid_spo2_lets_it_finish() -> None:
    band, controller, clock = band_and_controller()
    await controller.watch_once()
    controller.request_spo2()
    await run_for(band, controller, clock, 8)
    assert controller._kind == p.Measurement.SPO2
    controller.session_active = True
    await run_for(band, controller, clock, 30)
    assert not band.in_exercise and controller.vitals()["spo2_percent"] == 97
    await run_for(band, controller, clock, 50)
    assert band.in_exercise and controller.vitals()["spo2_percent"] == 97


def test_the_onboarding_asks_for_spo2_through_the_api(tmp_path: Path) -> None:
    band = fast_band()
    band.address = SimulatedBand.ADDRESS
    console = console_for(tmp_path, band)
    with TestClient(create_app(console)) as c:
        assert c.post("/api/band/spo2").json() == {"requested": True}
        assert console.band._spo2_requested_at is not None


async def test_a_session_measures_no_spo2_and_heart_rate_never_stops() -> None:
    band, controller, clock = await session_started()
    await run_for(band, controller, clock, 15)
    for _ in range(600):                                 # ten minutes
        await run_for(band, controller, clock, 1)
        assert controller.vitals()["heart_rate_age_s"] <= 1.5
    assert written(band, p.OP_MEASURE, p.Measurement.SPO2, 1) == 0


async def test_without_exercise_mode_a_session_measures_heart_rate_only() -> None:
    band, controller, clock = await session_started(exercise_supported=False)
    await run_for(band, controller, clock, EXERCISE_SILENT_S + 400)
    assert written(band, p.OP_MEASURE, p.Measurement.HEART_RATE, 1) >= 3
    assert written(band, p.OP_MEASURE, p.Measurement.SPO2, 1) == 0
