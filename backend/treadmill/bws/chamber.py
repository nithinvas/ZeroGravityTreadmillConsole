"""A model of the chamber, the pump and the leak.

Pure and time-stepped, with no I/O and no clock of its own, so the simulator,
the controller tests and the hold loop all exercise the same physics.

Two things it models deliberately rather than conveniently, because both are
how the real rig will misbehave:

* **The triac is not a throttle.** Power arrives as a firing delay, so the
  conducted fraction of each mains half-cycle is a cosine, not a line. Half the
  commanded percent is nowhere near half the air. The model runs the firmware's
  own arithmetic through `frames.triac_delay_us` to get this right, which also
  reproduces the dead zone at the bottom -- and the wider dead zone on 60 Hz
  mains, where the firmware's 9000 us maximum delay falls outside the
  half-cycle entirely.
* **The sensor is slower than its packet rate.** The BMP280 is configured with
  a 250 ms standby but read every 50 ms, so the same value comes back about
  five times in a row. Anything that differentiates the stream naively will
  misbehave here first, which is the point.

There is no vent. The only way down is the leak, which is why `advance` has one
actuated term and one passive one.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from treadmill.protocol import frames


@dataclass
class ChamberParams:
    """Everything about a particular rig. Every number here wants measuring."""

    #: Gauge psi per second the pump adds with the triac fully conducting.
    full_flow_psi_per_s: float = 0.35
    #: Fraction of the current gauge pressure lost per second through the seal.
    #: The only downward actuator there is.
    leak_per_s: float = 0.55
    #: What the sensor reads with the chamber open.
    ambient_psi: float = frames.STANDARD_ATMOSPHERE_PSI
    #: Gauge psi that lifts the whole of the patient's weight. Offload scales
    #: linearly against this, which is an approximation worth revisiting once
    #: the rig gives real numbers.
    lift_psi_at_full_offload: float = 0.46
    #: 50 or 60. The firmware hard-codes a 50 Hz half-cycle in `DELAY_MAX_US`,
    #: so on 60 Hz the bottom of the range does nothing at all.
    mains_hz: int = 50
    sensor_max_psi: float = frames.BMP280_MAX_PSI
    #: Standard deviation of the reading, in psi. Sets the floor for any
    #: deadband the hold loop can use.
    noise_psi: float = 0.002
    #: How often the sensor actually takes a new measurement.
    sensor_period_s: float = 0.25
    #: Seconds between commanding power and the air arriving. Zero keeps the
    #: original model; the two-pump rig measured 0.8.
    pump_delay_s: float = 0.0
    #: "energy": inflow follows the conducted energy of each half-cycle, as
    #: originally modelled. "linear": inflow is proportional to percent above
    #: `stall_percent`, which is what the two-pump trace actually fitted best.
    flow_shape: str = "energy"
    stall_percent: float = 0.0
    #: Air the shorts swallow before any pressure builds -- slack fabric being
    #: pulled taut. Present on the first inflation of a session, gone once
    #: seated. In psi-seconds of inflow. Zero keeps the original model.
    slack_psi_s: float = 0.0

    @classmethod
    def two_pumps(cls, slack_psi_s: float = 0.0, gain_scale: float = 1.0) -> "ChamberParams":
        """The rig as of 14 November 2026: two pumps on one triac command.

        Fitted to that day's 10 Hz trace by simulating forward and matching the
        measured pressure (handover/two-pump-control/identify.py), using the two
        hold-phase stretches -- the seated chamber. RMS error 0.041 psi.

        `gain_scale` stands in for person-to-person differences in seal and
        fit, which move how much pressure a given power holds.
        """
        return cls(
            full_flow_psi_per_s=0.744 * gain_scale,
            leak_per_s=0.587,
            lift_psi_at_full_offload=0.640,
            pump_delay_s=0.8,
            flow_shape="linear",
            stall_percent=2.0,
            slack_psi_s=slack_psi_s,
        )


@dataclass
class ChamberModel:
    params: ChamberParams = field(default_factory=ChamberParams)
    seed: int = 1

    power_percent: int = 0
    gauge_psi: float = 0.0
    #: What the sensor last committed to, held until its next conversion.
    _reading_psi: float = 0.0
    _until_next_reading_s: float = 0.0
    #: Multiplies the leak, for simulating a seal that has come loose.
    leak_fault: float = 1.0
    _stuck: bool = False
    #: Commands still on their way to the pumps: (time due, percent).
    _in_flight: list = field(default_factory=list)
    _clock_s: float = 0.0
    _effective_percent: int = 0
    _slack_left: float = 0.0

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)
        self._reading_psi = self.params.ambient_psi
        self._slack_left = self.params.slack_psi_s

    # ---- the pump ---------------------------------------------------------

    def conducted_fraction(self, percent: int) -> float:
        """How much of each mains half-cycle the triac actually conducts.

        Zero is a genuine full off: the firmware clears `g_triac_enabled` and
        the zero-cross handler stops firing. Full on is unreachable -- the
        2000 us floor always loses the first stretch of every half-cycle.
        """
        if percent <= 0:
            return 0.0
        half_cycle_us = 1_000_000 / (2 * self.params.mains_hz)
        delay_us = frames.triac_delay_us(percent)
        if delay_us >= half_cycle_us:
            return 0.0  # fires after the half-cycle has ended: nothing happens
        # Energy in the conducted tail of a sine, normalised to a whole
        # half-cycle: the reason percent is not power.
        a = math.pi * delay_us / half_cycle_us
        return (math.pi - a + math.sin(2 * a) / 2) / math.pi

    def flow_fraction(self, percent: int) -> float:
        """Inflow at `percent`, as a fraction of `full_flow_psi_per_s`."""
        if self.params.flow_shape == "linear":
            if percent <= 0:
                return 0.0
            return max(0.0, percent - self.params.stall_percent) / 100.0
        return self.conducted_fraction(percent)

    def set_power(self, percent: int) -> None:
        self.power_percent = max(0, min(100, int(percent)))
        if self.params.pump_delay_s <= 0:
            self._effective_percent = self.power_percent
        else:
            self._in_flight.append((self._clock_s + self.params.pump_delay_s,
                                    self.power_percent))

    # ---- time -------------------------------------------------------------

    def advance(self, dt: float) -> None:
        """Steps the chamber forward. One actuated term, one passive."""
        if dt <= 0:
            return
        self._clock_s += dt
        while self._in_flight and self._in_flight[0][0] <= self._clock_s:
            self._effective_percent = self._in_flight.pop(0)[1]
        inflow = self.params.full_flow_psi_per_s * self.flow_fraction(self._effective_percent)
        if self._slack_left > 0 and inflow > 0:
            # Slack fabric takes the air first; nothing pressurises until taut.
            taken = min(self._slack_left, inflow * dt)
            self._slack_left -= taken
            inflow -= taken / dt
        leak = self.params.leak_per_s * self.leak_fault * self.gauge_psi
        self.gauge_psi = max(0.0, self.gauge_psi + (inflow - leak) * dt)

        self._until_next_reading_s -= dt
        if self._until_next_reading_s <= 0 and not self._stuck:
            self._until_next_reading_s += self.params.sensor_period_s
            absolute = self.params.ambient_psi + self.gauge_psi
            absolute += self._rng.gauss(0.0, self.params.noise_psi)
            # The chip clips and says nothing about it.
            self._reading_psi = min(absolute, self.params.sensor_max_psi)

    # ---- what the outside sees --------------------------------------------

    def sensor_psi(self) -> float:
        """Absolute psi, as the board would report it: clipped, noisy, stale."""
        return self._reading_psi

    def offload_fraction(self) -> float:
        """0..1 of the patient's weight currently carried by the chamber."""
        if self.params.lift_psi_at_full_offload <= 0:
            return 0.0
        return min(1.0, self.gauge_psi / self.params.lift_psi_at_full_offload)

    # ---- faults, for the tests and the simulator --------------------------

    def set_leak_fault(self, multiplier: float) -> None:
        self.leak_fault = max(0.0, multiplier)

    def stick_sensor(self, stuck: bool = True) -> None:
        """Freeze the reading, as a wedged I2C bus would."""
        self._stuck = stuck
