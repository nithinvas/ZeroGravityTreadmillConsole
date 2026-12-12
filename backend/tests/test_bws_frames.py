"""The pump and pressure packets, and the numbering they depend on."""

from __future__ import annotations

import struct

import pytest

from treadmill.protocol import frames


def test_the_packet_numbers_are_written_out_as_literals() -> None:
    """The firmware's enum has `// SERVO_STOP` commented out in the middle of
    it. Uncomment that and the pump becomes 7 and pressure 8 -- and the first
    symptom would be pump commands arriving as *stepper* commands, which wedge
    the board. Nothing but a literal catches that.
    """
    assert [(t.name, t.value) for t in frames.PacketType] == [
        ("ECHO_REQUEST", 0),
        ("ECHO_RESPONSE", 1),
        ("ADC_DATA_OUT", 2),
        ("ADC_SET_SAMPLE_RATE", 3),
        ("STEPPER_HOME", 4),
        ("STEPPER_MOVE_TO_HEIGHT", 5),
        ("TRIAC_SET_POWER", 6),
        ("PRESSURE_DATA_OUT", 7),
    ]


def test_the_board_now_boots_at_the_firmware_teams_250() -> None:
    # September's drop wrote CLOCK_OSR_2048, October's CLOCK_OSR_4096; the
    # 27 November one runs the load cells at "250": OSR 16384, index 0.
    assert frames.FIRMWARE_DEFAULT_RATE_INDEX == 0
    assert frames.SAMPLE_RATES_HZ[0] == pytest.approx(244.140625)


def test_the_console_asks_the_board_for_976_hz() -> None:
    # The console sends ADC_SET_SAMPLE_RATE on every connect, so this decides the
    # rate the ADC runs at, whatever the board booted with. Asking for 244 held
    # the rig at a quarter rate from 27 November to 10 December 2026.
    from treadmill.protocol.constants import DEFAULT_NOMINAL_RATE_HZ
    assert frames.nearest_rate_index(DEFAULT_NOMINAL_RATE_HZ) == 2
    assert frames.SAMPLE_RATES_HZ[2] == pytest.approx(976.5625)
    assert frames.nearest_rate_index(250.0) == 0


# ---- pressure -----------------------------------------------------------


def test_a_pressure_packet_decodes_against_an_independent_struct() -> None:
    # Built here rather than with the encoder, so a wrong layout cannot hide
    # by being wrong in both directions.
    raw = struct.pack("<BIf", 7, 1_234_567, 14.75)
    assert len(raw) == 9
    packet = frames.decode_pressure_packet(raw)
    assert packet.device_ms == 1_234_567
    assert packet.psi == pytest.approx(14.75)


def test_a_pressure_packet_round_trips() -> None:
    packet = frames.PressurePacket(device_ms=42, psi=14.75)
    assert frames.decode_pressure_packet(frames.encode_pressure_packet(packet)) == packet


@pytest.mark.parametrize("raw", [
    struct.pack("<BIf", 7, 1, 14.7)[:-1],          # a byte short
    struct.pack("<BIf", 7, 1, 14.7) + b"\x00",     # a byte long
    struct.pack("<BIf", 2, 1, 14.7),               # an ADC packet's type byte
])
def test_a_malformed_pressure_packet_is_refused(raw: bytes) -> None:
    with pytest.raises(ValueError):
        frames.decode_pressure_packet(raw)


def test_the_sensor_has_barely_any_room_above_atmosphere() -> None:
    # A BMP280 stops at 1100 hPa and the firmware does not flag the clip, so
    # the whole 0-50% range has to fit in this. Worth knowing the number.
    headroom = frames.BMP280_MAX_PSI - frames.STANDARD_ATMOSPHERE_PSI
    assert 1.2 < headroom < 1.3


# ---- the pump -----------------------------------------------------------


def test_the_pump_command_is_two_bytes() -> None:
    assert frames.set_triac_power(40) == bytes([6, 40])
    assert frames.set_triac_power(0) == bytes([6, 0])


@pytest.mark.parametrize("percent", [-1, 101, 255])
def test_an_impossible_power_is_refused_rather_than_clamped(percent: int) -> None:
    # The firmware drops anything above 100 silently -- no clamp, no error, no
    # acknowledgement a command landed. Refusing here is the only way a mistake
    # is ever visible.
    with pytest.raises(ValueError):
        frames.set_triac_power(percent)


def test_zero_is_a_genuine_full_off_and_full_on_is_unreachable() -> None:
    # The safety story rests on the first half of this.
    assert frames.triac_delay_us(0) == frames.TRIAC_DELAY_MAX_US
    assert frames.triac_delay_us(100) == frames.TRIAC_DELAY_MIN_US
    assert frames.TRIAC_DELAY_MIN_US > 0  # some of every half-cycle is always lost


def test_the_percent_is_a_delay_not_a_power() -> None:
    # 9000 - 70*pct, straight from Triac_ApplyPower. Linear in delay, which is
    # emphatically not linear in energy.
    assert frames.triac_delay_us(50) == 5500
    assert frames.triac_delay_us(25) == 7250
