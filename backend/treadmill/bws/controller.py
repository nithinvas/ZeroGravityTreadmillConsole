"""Body-weight support: the pump, the pressure, and when to refuse.

What this owns, and why each piece is here rather than in the browser:

* **The tare.** The sensor reports *absolute* psi -- about 14.7 with the chamber
  open. Nothing above this layer should ever see that number, because a gauge
  pressure of zero and an absolute pressure of zero are a long way apart and
  confusing the two is how a loop runs away.
* **The true sample rate.** Readings arrive 20 times a second from a sensor that
  updates 4 times a second, so four in five are the same number again. Every
  consumer here is driven on a change in `device_ms`, never on packet arrival.
* **The cut-outs.** There is no watchdog on the board, no pressure ceiling in
  the firmware, and no valve anywhere. If this console stops commanding, the
  pump holds its last power for ever. So every exit path -- fault, abort, end of
  session, shutdown -- goes through `vent()`, and the faults below are the only
  protection that exists.

> The honest limit, stated here because it governs how this may be used: if the
> console *crashes*, the pump keeps running. Nothing in software can fix that.
> The fix is three lines of firmware (`link_deactivate` already fires after
> 100 ms of host silence; it should call `Triac_RequestPower(0)`). Until it
> ships, a person stays with the machine and the mains switch.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

from treadmill.bws.calibration import MIN_BASELINE_KG, CalibrationRun, CalPhase, Observation
from treadmill.bws.hold import HINT_FRACTION, PressureHold
from treadmill.bws.link import BwsLink, BwsUnavailable
from treadmill.bws.mapping import OffloadMapping, fit_mapping
from treadmill.logs import get_logger, log_event
from treadmill.processor import PressureSample
from treadmill.protocol import frames

log = get_logger("bws")

#: How often the loop runs. Faster than the sensor on purpose: the cut-outs
#: should notice a stale sensor promptly, and that is a timing check, not a
#: measurement.
TICK_S = 0.1

#: How often to re-send the current pump power while it is running.
#:
#: The board's triac now has a dead-man switch in its zero-cross interrupt: it
#: stops firing if nothing has been heard for about 300 ms. That is what finally
#: makes the pump stoppable when the board's main loop stalls -- but it only
#: works if something keeps speaking. The host has no reason to resend a power
#: it has not changed, so it has to say it anyway.
#:
#: Comfortably inside the board's window, and only while the pump is actually
#: running: a heartbeat for an idle pump would be asking for the pump to start.
HEARTBEAT_S = 0.2
#: Gauge pressure the console refuses to go past, whatever it was asked for.
#: The BMP280 reads to about 1.26 psi above ambient and then silently stops
#: rising, so this sits well short of that and well above a 100 kg patient at
#: 80% offload (~0.37 psi measured on the model).
CEILING_PSI = 0.85

#: Absolute reading this close to the sensor's top means the number has stopped
#: meaning anything. The firmware does not detect this; we must.
SATURATION_MARGIN_PSI = 0.05

#: Readings that cannot be real are thrown away, as if they never arrived.
#:
#: Seen on the rig on 27 November 2026 with the pump running: single readings of
#: 17.48 and 17.37 psi absolute -- above the 15.95 psi a BMP280 can physically
#: report -- with normal readings 50 ms either side. The bytes were corrupted
#: on the I2C wires by pump noise. Each one used to stop the pump as a
#: "saturated sensor" and end the hold.
#:
#: A reading is impossible if it is not a number, below PLAUSIBLE_MIN_PSI
#: absolute (the air at 3000 m), at or above the sensor's top, or further from
#: the last good reading than MAX_JUMP_PSI plus MAX_SLEW_PSI_PER_S times the
#: time between them -- far quicker than the pump or the leak can move a chamber.
PLAUSIBLE_MIN_PSI = 10.0
MAX_JUMP_PSI = 0.5
MAX_SLEW_PSI_PER_S = 1.0
#: How long impossible readings may keep coming before they are believed.
#: Corruption is a single reading; a real change persists. After this long a
#: run of readings at the sensor's top is a saturated sensor (the pump stops),
#: and a run at a new level is the new level (and the ceiling then judges it).
SUSPECT_PERSIST_S = 0.5
#: No new reading for this long with the pump running is a fault. Four sensor
#: periods: long enough to ride out a dropped packet, short enough that a wedged
#: I2C read does not leave the pump going for a second.
#: How long the pump may run without a new pressure reading.
#:
#: Was 1.0 s, which turned out to sit just under the board's own recovery time.
#: Measured on the rig on 10 November 2026, after the firmware learned to free a
#: stuck I2C bus: 17 dropouts, median 359 ms, worst 1350 ms. Thirteen passed
#: unnoticed; the four over a second each killed a calibration the board would
#: have recovered from a third of a second later.
#:
#: 2.5 s clears the worst of those with room to spare and still stops the pump
#: promptly on a sensor that is genuinely gone. The chamber empties in about
#: five seconds unaided, so the exposure this adds is small.
STALE_S = 2.5

#: Total time a run may spend waiting for the sensor before giving up on it.
#: Generous against a 1.35 s worst case -- several dropouts in one run should be
#: survivable -- but finite, because a sensor that never returns must not leave
#: a calibration waiting indefinitely with a patient standing in the harness.
PAUSE_BUDGET_S = 20.0

#: Whether a stop in the pressure readings switches the pump off.
#:
#: Off since 27 November 2026, at the rig team's request: the sensor drops out
#: for seconds at a time during sessions (0.3 s to 50 s logged on 26 November),
#: and every dropout over STALE_S was ending the session. With this off, a
#: silent sensor changes nothing the pump is doing: the power is held where it
#: was -- never raised on a reading nobody can see -- and control picks up
#: again when readings return. A calibration waits, pump held, rather than
#: failing.
#:
#: What that gives up, stated plainly: while the sensor is silent the 0.85 psi
#: ceiling is judging a frozen number, so nothing in software watches the
#: chamber. A sensor that never comes back leaves the pump at its last power
#: until someone stops it. Set True to restore the cut-out.
STOP_PUMP_WHEN_PRESSURE_STOPS = False
#: How long a tare takes, and how quiet it has to be.
TARE_WINDOW_S = 2.0
TARE_MAX_SPREAD_PSI = 0.02
#: A fresh tare needs the chamber at room pressure: the patient is weighed in
#: the same two seconds, and air still in the chamber would lift them a little
#: and read every offload after it a little high.
CHAMBER_EMPTY_PSI = 0.005
#: "Calibrate again" may reuse this patient's tare and weight if they are no
#: older than this, so it starts at once instead of waiting for the chamber to
#: empty. Room pressure moves with the weather, but not by much in ten minutes.
REUSE_TARE_S = 600.0
#: The chamber's leak rate on two pumps (handover/two-pump-control/), for
#: telling the operator how long emptying will take.
LEAK_PER_S = 0.587


class BwsState(str, Enum):
    UNAVAILABLE = "unavailable"   # no pump on this machine
    IDLE = "idle"                 # pump off, nothing asked of it
    TARING = "taring"
    CALIBRATING = "calibrating"
    HOLDING = "holding"
    MANUAL = "manual"             # a technician driving the triac directly
    FAULT = "fault"               # refuses to run until re-armed


class BwsError(RuntimeError):
    """A command was refused. The message is meant for the operator."""


class BwsController:
    """One pump, one pressure sensor, one patient at a time."""

    def __init__(
        self,
        link: BwsLink | None,
        deck_reader: Callable[[], tuple[float, bool] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        log_dir: Path | None = None,
    ) -> None:
        self.link = link
        #: Every run, successful or not, is written here as it finishes. A rig
        #: being brought up produces its most useful data on the runs that fail,
        #: and in-memory state does not survive the restart that often follows.
        self.log_dir = log_dir
        #: Returns (kilograms on the deck, is it steady) or None if the load
        #: cells are not calibrated. Injected so this is testable without a rig.
        self.deck_reader = deck_reader or (lambda: None)
        self._clock = clock

        self.state = BwsState.UNAVAILABLE if link is None else BwsState.IDLE
        self.fault = ""
        self.prompt = ""
        #: What was last commanded. Not a measurement -- nothing reports back.
        self.power = 0
        self.ambient_psi: float | None = None
        self._tared_at: float | None = None
        self.gauge_psi: float | None = None
        self.absolute_psi: float | None = None
        #: Triac commands handed to the link without it raising. Not proof the
        #: board acted -- nothing in the protocol offers that.
        self.commands_sent = 0
        self._last_beat_s: float | None = None
        self._paused_since_s: float | None = None
        #: The standing weight when hand-driving began. Manual mode has no
        #: calibration run, so without this the offload ceiling has nothing to
        #: measure against -- which is exactly where it was needed most.
        self._manual_reference_kg: float | None = None
        self._paused_total_s = 0.0
        self.stop_pump_when_pressure_stops = STOP_PUMP_WHEN_PRESSURE_STOPS
        #: When the readings went quiet with the pump in use; None while fresh.
        self._blind_since_s: float | None = None
        self.target_offload: float | None = None
        self.mapping: OffloadMapping | None = None
        self.run: CalibrationRun | None = None
        self.hold: PressureHold | None = None
        #: Every (t, gauge, power, deck_kg) this session, for the record.
        self.trace: list[tuple[float, float, int, float | None]] = []
        self.saturated = False

        self._last_device_ms: int | None = None
        self._fresh_at: float | None = None
        #: The last reading believed, and when; what a new one is judged against.
        self._good_psi: float | None = None
        self._good_at: float | None = None
        #: When the current run of impossible readings began; None if none.
        self._suspect_since: float | None = None
        #: Readings thrown away as impossible, since the console started.
        self.readings_ignored = 0
        self._tare_samples: list[float] = []
        self._tare_until = 0.0
        #: A calibration waiting for a fresh tare to finish, and its targets
        #: (an empty tuple meaning the defaults). None when nothing is waiting.
        self._calibrate_after_tare: tuple[float, ...] | None = None
        self._pressure_seen = False
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    # ---- state ------------------------------------------------------------

    @property
    def available(self) -> bool:
        return self.link is not None

    @property
    def tared(self) -> bool:
        return self.ambient_psi is not None

    @property
    def calibrated(self) -> bool:
        return self.mapping is not None and self.mapping.quality.ok

    def measured_offload(self, reading: tuple[float, bool] | None = None) -> float | None:
        """How much of the patient the chamber is currently carrying, in percent.

        Available during SEAT as well as the sweep: SEAT sets a provisional
        baseline from the standing weight before it starts inflating, which is
        exactly what the safety ceiling needs to judge against.
        """
        if reading is None:
            reading = self.deck_reader()
        if reading is None:
            return None
        if self.state is BwsState.MANUAL:
            # Never a leftover run's baseline: that belongs to whoever was on
            # the deck last, and an aborted run leaves one behind.
            base = self._manual_reference_kg
        else:
            base = self.run.baseline_kg if self.run is not None else None
        if not base:
            return None
        return round(100.0 * (1.0 - reading[0] / base), 1)

    def snapshot(self) -> dict[str, Any]:
        reading = self.deck_reader()
        offload_now = self.measured_offload(reading)
        return {
            "available": self.available,
            "state": self.state.value,
            "fault": self.fault,
            "prompt": self.prompt,
            # Commanded, not measured. The board never reports its triac back.
            "power_percent": self.power,
            "gauge_psi": None if self.gauge_psi is None else round(self.gauge_psi, 4),
            "absolute_psi": None if self.absolute_psi is None else round(self.absolute_psi, 3),
            "ambient_psi": None if self.ambient_psi is None else round(self.ambient_psi, 3),
            "pressure_fresh": self._pressure_fresh(),
            "pressure_silent_s": (None if self._blind_since_s is None else
                                  round(self._clock() - self._blind_since_s + STALE_S, 1)),
            "stops_pump_without_pressure": self.stop_pump_when_pressure_stops,
            "readings_ignored": self.readings_ignored,
            "saturated": self.saturated,
            "tared": self.tared,
            "calibrated": self.calibrated,
            "ceiling_psi": CEILING_PSI,
            "target_offload": self.target_offload,
            "settled": bool(self.hold and self.hold.settled),
            "deck_kg": None if reading is None else round(reading[0], 1),
            "deck_stable": None if reading is None else reading[1],
            "measured_offload": offload_now,
            "calibration": self.run.progress() if self.run is not None else None,
            "mapping": self.mapping.as_dict() if self.mapping is not None else None,
            # How far a command provably got. The board acknowledges nothing,
            # so "sent" means the link accepted it, not that the pump ran.
            "commands": {"sent": self.commands_sent} | self._send_stats(),
        }

    def _send_stats(self) -> dict[str, int]:
        """The link's own view of the outbound path, if it offers one."""
        stats = getattr(self.link, "send_stats", None)
        if stats is None:
            return {}
        try:
            return stats()
        except Exception:       # a counter must never break the snapshot
            return {}

    # ---- pressure in ------------------------------------------------------

    def on_pressure(self, sample: PressureSample) -> bool:
        """Called for every pressure packet. False if it was thrown away.

        A repeat of the last measurement is not new, but is not wrong either:
        it counts as accepted. An impossible reading is ignored entirely -- it
        does not count as fresh, so a run of them looks like silence -- unless
        impossible readings keep coming for SUSPECT_PERSIST_S.
        """
        if sample.device_ms == self._last_device_ms:
            return True     # the same measurement again; the sensor has not moved on
        self._last_device_ms = sample.device_ms
        now = self._clock()
        psi = sample.psi
        at_top = math.isfinite(psi) and psi >= frames.BMP280_MAX_PSI - SATURATION_MARGIN_PSI
        if self._impossible(psi, now):
            if self._suspect_since is None:
                self._suspect_since = now
                log_event(log, logging.WARNING, "bws.reading_ignored",
                          f"Ignored an impossible pressure reading of {psi:.3f} psi absolute"
                          + ("" if self._good_psi is None
                             else f" (the last good one was {self._good_psi:.3f})"),
                          psi=round(psi, 4) if math.isfinite(psi) else str(psi))
            self.readings_ignored += 1
            if now - self._suspect_since < SUSPECT_PERSIST_S or not math.isfinite(psi):
                return False
            if at_top:
                # Persistently at the top: the sensor really is saturated.
                self.saturated = True
                return False
            log_event(log, logging.WARNING, "bws.reading_level_accepted",
                      f"Pressure readings have stayed near {psi:.3f} psi for "
                      f"{SUSPECT_PERSIST_S:g} s; taking that as the real level")
        self._suspect_since = None
        self._good_psi = psi
        self._good_at = now
        self._fresh_at = now
        self._pressure_seen = True
        self.absolute_psi = psi
        self.saturated = at_top
        if self.ambient_psi is not None:
            self.gauge_psi = psi - self.ambient_psi
        if self.state is BwsState.TARING:
            self._tare_samples.append(psi)
        return True

    def _impossible(self, psi: float, now: float) -> bool:
        if not math.isfinite(psi) or psi < PLAUSIBLE_MIN_PSI:
            return True
        if psi >= frames.BMP280_MAX_PSI - SATURATION_MARGIN_PSI:
            return True
        if self._good_psi is None or self._good_at is None:
            return False
        allowed = MAX_JUMP_PSI + MAX_SLEW_PSI_PER_S * max(0.0, now - self._good_at)
        return abs(psi - self._good_psi) > allowed

    def _require_pressure(self) -> None:
        """Never start pumping without a live pressure reading.

        For holds and calibration, which steer on pressure. (Driving by hand
        does not use the sensor at all.) Missing readings no longer stop a pump
        that is already running (see STOP_PUMP_WHEN_PRESSURE_STOPS); starting
        one of these blind is different: on
        27 Nov 2026 the pump was driven at 27% with the sensor silent since
        before the console started -- no reading at all, so neither the
        ceiling nor the controller could see the chamber.
        """
        if not self._pressure_fresh():
            raise BwsError("No pressure readings are arriving from the board, so the "
                           "pump will not start. Unplug the board's USB-C, plug it back "
                           "in, and try again.")

    def _pressure_fresh(self) -> bool:
        return (self._fresh_at is not None
                and (self._clock() - self._fresh_at) <= STALE_S)

    def on_link_change(self, connected: bool) -> None:
        """The board came or went. A pump commanded into the dark is a fault."""
        if connected or not self.available:
            return
        self._last_device_ms = None
        self._fresh_at = None
        self._blind_since_s = None
        self._good_psi = None
        self._good_at = None
        self._suspect_since = None
        self.gauge_psi = None
        self.absolute_psi = None
        if self.power > 0 or self.state in (BwsState.CALIBRATING, BwsState.HOLDING,
                                            BwsState.MANUAL):
            self._enter_fault("The board disconnected while the pump was running. "
                              "Check the mains switch on the pump before carrying on.")
        self.power = 0

    # ---- the loop ---------------------------------------------------------

    def start(self) -> None:
        if self.available and self._task is None:
            self._task = asyncio.create_task(self._loop(), name="bws")

    async def aclose(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        # Last thing this object ever does: let the air out.
        if self.available:
            try:
                await self._command(0)
            except BwsUnavailable:
                pass

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                async with self._lock:
                    await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as error:                    # never let the loop die
                log_event(log, logging.ERROR, "bws.tick_failed",
                          f"The offload loop raised: {error}")
                try:
                    await self._command(0)
                except Exception:
                    pass
                self._enter_fault(f"The offload loop stopped: {error}")

    async def _tick(self) -> None:
        now = self._clock()
        reading = self.deck_reader()
        if self.gauge_psi is not None:
            self.trace.append((now, self.gauge_psi, self.power,
                               None if reading is None else reading[0]))
            del self.trace[:-20_000]

        if self.state in (BwsState.UNAVAILABLE, BwsState.FAULT):
            return
        if await self._cut_out_if_needed():
            return
        if self._paused_since_s is not None and self._pressure_fresh():
            # Readings are back. The run should not be charged for the wait, or
            # a couple of dropouts would time out a point that was going fine.
            waited = now - self._paused_since_s
            self._paused_total_s += waited
            self._paused_since_s = None
            if self.run is not None:
                self.run.absorb_pause(waited)
            self.prompt = self.run.prompt if self.run is not None else ""
        # After the cut-outs, never before: a heartbeat asserts the power we
        # currently hold, and the tick that decides to stop must not spend one
        # last beat re-asserting the power it is stopping.
        await self._heartbeat(now)
        if self.state is BwsState.IDLE:
            return
        if self._paused_since_s is not None and self.state is BwsState.CALIBRATING:
            return      # a calibration held still, pump as it was, until readings return

        if self.state is BwsState.TARING:
            self._tick_tare(now)
        elif self.state is BwsState.CALIBRATING:
            await self._tick_calibration(now, reading)
        elif self.state is BwsState.HOLDING:
            await self._tick_hold(now)

    async def _heartbeat(self, now: float) -> None:
        """Keeps the board's dead-man fed while the pump is running.

        Deliberately not routed through `_command`: this asserts the power the
        controller already decided on, so it must not look like a new decision,
        bump the command count, or revive a pump that something has since cut
        out. If the link is gone there is nothing to keep alive and the real
        cut-outs will deal with it, so a failure here is not worth a fault.
        """
        if self.power <= 0 or self.link is None:
            return
        if self._last_beat_s is not None and now - self._last_beat_s < HEARTBEAT_S:
            return
        self._last_beat_s = now
        try:
            await self.link.set_power(self.power)
        except BwsUnavailable:
            pass

    async def _cut_out_if_needed(self) -> bool:
        """The four things that stop the pump. Checked before anything drives it."""
        if self.state is BwsState.MANUAL:
            # Driving by hand is independent of the pressure sensor, at the rig
            # team's request (27 Nov 2026): the sensor's dropouts, corrupted
            # readings and false saturation kept stopping bring-up runs. No
            # pressure check applies -- not the ceiling either. What still
            # stops it: Pump off, and the board disconnecting.
            return False
        if self.saturated:
            await self._fail("The pressure sensor has reached the top of its range, "
                             "so its reading can no longer be trusted. The pump is off.")
            return True
        if self.gauge_psi is not None and self.gauge_psi > CEILING_PSI:
            await self._fail(
                f"Chamber pressure reached {self.gauge_psi:.2f} psi, past the "
                f"{CEILING_PSI:.2f} psi limit this console allows. The pump is off.")
            return True
        if not self.stop_pump_when_pressure_stops:
            self._ride_out_silence()
            return False
        # Note the pause itself counts as a reason to keep looking: stopping the
        # pump sets power to 0, so a test on power alone would find nothing
        # wrong on the very next tick and let the run march on blind.
        if (self.power > 0 or self._paused_since_s is not None) \
                and not self._pressure_fresh():
            # Stop the pump either way -- driving a chamber we cannot see is
            # never right. But a calibration should not be thrown away for a
            # dropout the board recovers from in about a second: hold the run
            # where it is, and let it carry on when readings come back. The
            # same patience the sweep already shows a patient who shifts.
            await self._command(0)
            if self.state is BwsState.CALIBRATING and self.run is not None:
                now = self._clock()
                if self._paused_since_s is None:
                    self._paused_since_s = now
                waited = self._paused_total_s + (now - self._paused_since_s)
                if waited <= PAUSE_BUDGET_S:
                    self.prompt = ("Waiting for the pressure sensor. Stay as you "
                                   "are -- the chamber is letting itself down.")
                    return True
            self._enter_fault("The pressure readings stopped arriving while the pump "
                              "was running, so the pump was switched off.")
            return True
        if self.state is BwsState.MANUAL:
            return False     # a technician is driving; no automatic behaviour
        return False

    def _ride_out_silence(self) -> None:
        """A silent sensor, with the cut-out switched off: keep going, say so.

        Nothing is commanded here. Holding needs nothing -- `_tick_hold` never
        adjusts on a stale reading, so the power stays where it was -- and
        manual never adjusts anyway. A calibration is paused (the tick stops
        short of stepping it) but its pump is not touched, and the heartbeat
        keeps running so the board's own dead-man does not stop it either.
        """
        now = self._clock()
        in_use = self.power > 0 or self.state in (BwsState.CALIBRATING, BwsState.HOLDING)
        silent = in_use and self._pressure_seen and not self._pressure_fresh()
        if silent and self._blind_since_s is None:
            self._blind_since_s = now
            log_event(log, logging.WARNING, "bws.pressure_silent",
                      f"No new pressure reading for {STALE_S:g} s; the pump is held at "
                      f"{self.power}% until readings return",
                      power_percent=self.power, state=self.state.value)
        elif not silent and self._blind_since_s is not None:
            lasted = now - self._blind_since_s + STALE_S
            self._blind_since_s = None
            if self._pressure_fresh():
                log_event(log, logging.INFO, "bws.pressure_back",
                          f"Pressure readings are back after about {lasted:.1f} s",
                          seconds=round(lasted, 1), power_percent=self.power)
            else:
                # The pump stopped while the sensor was still silent. Saying
                # "back" here once sent us looking for readings that never came.
                log_event(log, logging.WARNING, "bws.pressure_still_silent",
                          f"The pump stopped with the pressure readings still missing "
                          f"(silent for about {lasted:.1f} s)",
                          seconds=round(lasted, 1))
            if self.state is BwsState.HOLDING:
                self.prompt = ""
        if not silent:
            return
        if self.state is BwsState.CALIBRATING and self.run is not None:
            if self._paused_since_s is None:
                self._paused_since_s = now
            self.prompt = ("Waiting for the pressure sensor. The pump is held where it "
                           "was; calibration carries on when readings return.")
        elif self.state is BwsState.HOLDING:
            self.prompt = ("No pressure readings from the board. The pump is held where "
                           "it was until they return.")

    # ---- taring -----------------------------------------------------------

    async def tare(self) -> dict[str, Any]:
        """Records ambient pressure with the pump off. Everything else is gauge."""
        async with self._lock:
            self._require_available()
            if self.state in (BwsState.CALIBRATING, BwsState.HOLDING):
                raise BwsError("Stop what the pump is doing before taring.")
            await self._command(0)
            self.ambient_psi = None
            self.gauge_psi = None
            self._tare_samples = []
            self._tare_until = self._clock() + TARE_WINDOW_S
            self.state = BwsState.TARING
            self.fault = ""
            self.prompt = "Measuring the air pressure in the room. Do not touch the shorts."
            return self.snapshot()

    def _tick_tare(self, now: float) -> None:
        if now < self._tare_until:
            return
        samples = self._tare_samples
        if len(samples) < 4:
            self.state = BwsState.IDLE
            self.prompt = ""
            self._calibrate_after_tare = None
            self.fault = ("No pressure readings arrived, so the console cannot tell "
                          "what ambient pressure is. Check the board is connected.")
            return
        spread = max(samples) - min(samples)
        if spread > TARE_MAX_SPREAD_PSI:
            self.state = BwsState.IDLE
            self.prompt = ""
            self._calibrate_after_tare = None
            self.fault = (f"The pressure wandered by {spread:.3f} psi while taring. "
                          "Make sure the chamber is open and nobody is leaning on it, "
                          "then tare again.")
            return
        self.ambient_psi = sum(samples) / len(samples)
        self.gauge_psi = 0.0
        self._tared_at = self._clock()
        self.state = BwsState.IDLE
        self.prompt = ""
        log_event(log, logging.INFO, "bws.tared",
                  f"Ambient pressure is {self.ambient_psi:.3f} psi absolute",
                  ambient_psi=round(self.ambient_psi, 4))
        pending = self._calibrate_after_tare
        self._calibrate_after_tare = None
        if pending is not None:
            self._begin_run(pending or None)

    # ---- calibration ------------------------------------------------------

    async def start_calibration(self, points: tuple[float, ...] | None = None,
                                retare: bool = False, reuse: bool = False) -> dict[str, Any]:
        """Starts a calibration. With `retare`, takes a fresh tare first.

        The session wizard asks for the fresh tare: it is one button for the
        operator, and a tare from this morning is not a tare for this patient --
        absolute pressure moves with the weather, and every pressure in the
        mapping is measured from this zero.
        """
        async with self._lock:
            self._require_available()
            if self.state is BwsState.FAULT:
                raise BwsError(f"Clear the fault first: {self.fault}")
            if self.state is BwsState.TARING:
                raise BwsError("Already measuring the room pressure; one moment.")
            if not retare and not self.tared:
                raise BwsError("Tare the pressure sensor before calibrating.")
            self._require_pressure()
            reading = self.deck_reader()
            if reading is None:
                raise BwsError("The load cells are not calibrated, so the console "
                               "cannot measure how much weight is being taken off. "
                               "Calibrate the scale first.")
            # Refuse before the pump runs, not three phases in. Every offload
            # figure is measured against the weight on this deck, so starting
            # with nothing on it does not produce a bad calibration -- it
            # produces arithmetic on noise, and the numbers come out large and
            # negative because a kilogram of wobble is most of a kilogram of
            # baseline.
            if reading[0] < MIN_BASELINE_KG:
                raise BwsError(
                    f"The deck is only carrying {reading[0]:.1f} kg. Have the "
                    f"patient stand on it with both feet before calibrating.")
            previous = self.mapping
            recent_tare = (self._tared_at is not None
                           and self._clock() - self._tared_at <= REUSE_TARE_S)
            if retare and reuse and previous is not None and recent_tare and self.tared:
                # Calibrate again, same patient, minutes later: keep the zero and
                # the weight, and go straight to fitting the shorts. Nothing to
                # empty the chamber for.
                await self._command(0)
                self.hold = None
                self.target_offload = None
                self.mapping = None
                self._begin_run(points, baseline_kg=previous.baseline_kg)
                return self.snapshot()
            if retare and self.gauge_psi is not None and self.gauge_psi > CHAMBER_EMPTY_PSI:
                wait = math.log(self.gauge_psi / CHAMBER_EMPTY_PSI) / LEAK_PER_S
                raise BwsError(
                    f"The chamber still has air in it. It empties by itself in about "
                    f"{max(1, round(wait))} s; calibrate then.")
            await self._command(0)
            self.hold = None
            self.target_offload = None
            self.mapping = None
            if retare:
                self._calibrate_after_tare = tuple(points) if points else ()
                self.ambient_psi = None
                self.gauge_psi = None
                self._tare_samples = []
                self._tare_until = self._clock() + TARE_WINDOW_S
                self.run = None
                self.state = BwsState.TARING
                self.fault = ""
                self.prompt = ("Measuring the air pressure in the room before calibrating. "
                               "Stand still; the pump is off.")
                return self.snapshot()
            self._begin_run(points)
            return self.snapshot()

    def _begin_run(self, points: tuple[float, ...] | None,
                   baseline_kg: float | None = None) -> None:
        """The pump is already off and the sensor tared."""
        self.run = CalibrationRun(targets=points) if points else CalibrationRun()
        if baseline_kg is not None:
            self.run.start_seated(baseline_kg)
        self.state = BwsState.CALIBRATING
        self.fault = ""
        # A pause left over from an earlier run must not freeze this one.
        self._paused_since_s = None
        self._paused_total_s = 0.0
        # The tare's "do not touch the shorts" otherwise stayed on screen all
        # through seating, because a step only ever sets a prompt, never clears
        # one.
        self.prompt = ""

    async def _tick_calibration(self, now: float, reading: tuple[float, bool] | None) -> None:
        run = self.run
        assert run is not None
        if reading is None:
            await self._abort_run("The weight readings stopped, so calibration "
                                  "cannot continue.")
            return
        action = run.step(Observation(
            now_s=now,
            gauge_psi=self.gauge_psi or 0.0,
            deck_kg=reading[0],
            deck_stable=reading[1],
            pressure_fresh=self._pressure_fresh(),
        ))
        if action.prompt:
            self.prompt = action.prompt
        # None means leave it alone. Only an explicit number is a command.
        if action.power_percent is not None and action.power_percent != self.power:
            await self._command(action.power_percent)
        if not action.finished:
            return

        await self._command(0)
        self.state = BwsState.IDLE
        self.prompt = ""
        if run.phase is not CalPhase.DONE:
            self.fault = run.error or "Calibration did not finish."
            self._write_run(run, None)
            return

        mapping = None
        try:
            mapping = fit_mapping(run.points, run.baseline_kg, run.ambient_psi)
        except ValueError as error:
            self.fault = f"The readings could not be turned into a line: {error}"
        self._write_run(run, mapping)
        if mapping is None:
            return
        if not mapping.quality.ok:
            # Kept off `self.mapping`, so nothing downstream can hold an offload
            # from a line the readings do not support.
            self.fault = mapping.quality.problem
            log_event(log, logging.WARNING, "bws.calibration_rejected",
                      f"Calibration rejected: {mapping.quality.problem}")
            return
        self.mapping = mapping
        log_event(log, logging.INFO, "bws.calibrated",
                  f"Offload calibrated over {len(mapping.points)} points to "
                  f"{mapping.max_offload_percent:.0f}% in {run.progress()['elapsed_s']}s",
                  points=len(mapping.points), r_squared=mapping.quality.r_squared,
                  timings=run.timings)

    async def abort_calibration(self, why: str = "Stopped by the operator.") -> dict[str, Any]:
        async with self._lock:
            await self._abort_run(why)
            return self.snapshot()

    async def _abort_run(self, why: str) -> None:
        if self.run is not None:
            self.run.abort(why)
        await self._command(0)
        self.state = BwsState.IDLE if self.state is not BwsState.FAULT else BwsState.FAULT
        self.prompt = ""
        self.fault = why

    # ---- holding an offload -----------------------------------------------

    async def set_offload(self, percent: float) -> dict[str, Any]:
        async with self._lock:
            self._require_available()
            if self.state is BwsState.FAULT:
                raise BwsError(f"Clear the fault first: {self.fault}")
            if self.state is BwsState.CALIBRATING:
                raise BwsError("Calibration is still running.")
            if percent < 0:
                raise BwsError("Offload cannot be negative.")
            if percent == 0:
                await self._command(0)
                self.hold = None
                self.target_offload = 0.0
                self.state = BwsState.IDLE
                return self.snapshot()
            if self.mapping is None:
                raise BwsError("This session has not been calibrated, so the console "
                               "does not know what pressure holds a given offload.")
            # Raises above the measured range rather than extrapolating. Fitting
            # to 40% and asking for 80% overshoots by up to 7.6% of body weight
            # on the published data -- weight back on a leg that cannot take it.
            try:
                target_psi = self.mapping.pressure_for(percent)
            except ValueError as error:
                raise BwsError(str(error)) from error
            if self.hold is None:
                self._require_pressure()
            self.target_offload = float(percent)
            hint = self.mapping.power_hint_for(percent)
            if self.hold is None:
                start = int(round(HINT_FRACTION * hint))
                self.hold = PressureHold(target_psi=target_psi, power=start)
                await self._command(start)
            else:
                self.hold.retarget(target_psi)
            self.state = BwsState.HOLDING
            self.fault = ""
            self.prompt = ""
            return self.snapshot()

    async def _tick_hold(self, now: float) -> None:
        hold = self.hold
        if hold is None or self.gauge_psi is None:
            return
        if not self._pressure_fresh():
            return         # hold the power we have; never steer on a stale number
        power = hold.update(self.gauge_psi, now)
        if power is not None and power != self.power:
            await self._command(power)
        self.prompt = ("The chamber is above the pressure this offload needs and the "
                       "pump is already off. It is leaking down; this takes a moment."
                       if hold.stuck_high else "")

    # ---- off --------------------------------------------------------------

    async def vent(self) -> dict[str, Any]:
        """Pump off. The only way down is the leak, so this is not instant."""
        async with self._lock:
            if not self.available:
                return self.snapshot()
            await self._command(0)
            if self.run is not None and self.run.phase is CalPhase.HOLD:
                self.run.abort("Vented.")
            # A calibration still waiting for its tare must not start later,
            # out of nowhere, when some other tare finishes.
            self._calibrate_after_tare = None
            self.hold = None
            self.target_offload = 0.0
            if self.state is not BwsState.FAULT:
                self.state = BwsState.IDLE
            self.prompt = ""
            return self.snapshot()

    async def manual_power(self, percent: int) -> dict[str, Any]:
        """Technician bring-up: drive the triac directly.

        Independent of the pressure sensor: starts with or without readings,
        and nothing the sensor reports stops it (see _cut_out_if_needed).
        """
        async with self._lock:
            self._require_available()
            if self.state in (BwsState.CALIBRATING, BwsState.HOLDING):
                raise BwsError("Stop the automatic control before driving the pump "
                               "by hand.")
            if self.state is BwsState.FAULT and percent > 0:
                raise BwsError(f"Clear the fault first: {self.fault}")
            if percent > 0 and self.state is not BwsState.MANUAL:
                # Take the standing weight before any air goes in, so the
                # offload ceiling has something to judge against. An empty deck
                # gives no reference and no ceiling -- there is nobody to lift.
                reading = self.deck_reader()
                self._manual_reference_kg = (
                    reading[0] if reading is not None
                    and reading[0] >= MIN_BASELINE_KG else None)
            await self._command(int(percent))
            self.hold = None
            self.target_offload = None
            self.state = BwsState.MANUAL if percent > 0 else BwsState.IDLE
            if percent == 0:
                self._manual_reference_kg = None
            return self.snapshot()

    async def rearm(self) -> dict[str, Any]:
        """Clears a fault, with the pump off. Deliberately a separate action."""
        async with self._lock:
            if not self.available:
                return self.snapshot()
            await self._command(0)
            self.fault = ""
            self.prompt = ""
            self.saturated = False
            self.hold = None
            self.target_offload = None
            self.state = BwsState.IDLE
            return self.snapshot()

    async def begin_session(self) -> None:
        """The session opens with whatever the wizard set up still running.

        Calibration happens in the wizard's offload step, before the session
        starts, and the chosen offload is already being held when the operator
        presses Start -- so nothing here may touch the mapping or the hold.
        Clearing them is end_session's job, which is what stops one patient's
        calibration reaching the next.
        """
        async with self._lock:
            self.trace = []

    async def end_session(self) -> None:
        """Called after the belt has stopped. Never before -- it is carrying them."""
        async with self._lock:
            if self.available:
                await self._command(0)
            self.hold = None
            self.target_offload = None
            # A mapping belongs to one patient in one set of shorts.
            self.mapping = None
            self.run = None
            self._calibrate_after_tare = None
            if self.state is not BwsState.FAULT:
                self.state = BwsState.IDLE

    # ---- plumbing ---------------------------------------------------------

    async def _command(self, percent: int) -> None:
        percent = max(0, min(100, int(percent)))
        if self.link is None:
            raise BwsError("This machine has no pump fitted.")
        await self.link.set_power(percent)
        self.commands_sent += 1
        self.power = percent

    async def _fail(self, why: str) -> None:
        try:
            await self._command(0)
        except BwsUnavailable:
            pass
        self._enter_fault(why)

    def _enter_fault(self, why: str) -> None:
        if self.state is BwsState.FAULT:
            return
        self.state = BwsState.FAULT
        self.fault = why
        self.prompt = ""
        self.hold = None
        self.target_offload = None
        if self.run is not None and self.run.phase not in (CalPhase.DONE, CalPhase.FAILED):
            self.run.abort(why)
        log_event(log, logging.ERROR, "bws.fault", why)

    def _write_run(self, run: CalibrationRun, mapping: OffloadMapping | None) -> None:
        """Saves one run -- what happened, when, and the trace behind it."""
        if self.log_dir is None:
            return
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        path = self.log_dir / f"{stamp}-{run.phase}.json"
        body = {
            "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "phase": str(run.phase),
            "error": run.error,
            "ambient_psi": run.ambient_psi,
            "baseline_kg": run.baseline_kg,
            "targets": list(run.targets),
            "timings": run.timings,
            "points": [p.as_dict() for p in run.points],
            "mapping": mapping.as_dict() if mapping is not None else None,
            # The whole pressure/power/weight trace, which is what makes a run
            # reviewable afterwards and the procedure tunable.
            "trace": {
                "columns": ["t_s", "gauge_psi", "power_percent", "deck_kg"],
                "rows": [[round(t, 2), round(g, 4), w, None if k is None else round(k, 1)]
                         for t, g, w, k in self.trace],
            },
        }
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(body, indent=1), encoding="utf-8")
            log_event(log, logging.INFO, "bws.run_saved",
                      f"Calibration run saved to {path}", path=str(path))
        except OSError as error:
            # Never let a disk problem take the pump loop down with it.
            log_event(log, logging.WARNING, "bws.run_not_saved",
                      f"Could not save the calibration run: {error}")

    def _require_available(self) -> None:
        if not self.available:
            raise BwsError("This machine has no air pump fitted.")
