"""A PI controller for driving the chamber to an offload target.

Why PI and not the stepping loop it replaces: the chamber answers a change of
pump power about 1.6 seconds later -- 0.8 s for the air to arrive, about the
same again because the deck figure is a two-second rolling mean. The old loop
added a fixed step every half second for as long as the deck read short of
target, which is a pure integrator with no regard for that delay. With one pump
it overshot once and settled. With two pumps, every step does twice as much,
and on 14 November 2026 it oscillated between 15% and 55% offload around a 30%
target until it timed out, five times in a row.

A proportional term reacts to how far off it is; an integral term removes what
is left. The gains below come from a model fitted to that day's rig trace (see
handover/two-pump-control/), chosen for never overshooting across a -30% to
+40% spread in seal and fit and with the dead time half again longer than
measured -- not for speed. Overshoot here means more of a person's weight taken
than was asked for.

No derivative term. The deck signal is averaged and lags; differentiating it
adds noise and buys little against a delay this size.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Power per point of offload error. Two-pump fit: one point of power holds
#: about two points of offload, so this asks for roughly an eighth of the
#: correction straight away and leaves the rest to the integral.
DEFAULT_KC = 0.25
#: Seconds for the integral to repeat the proportional action. Slower than the
#: fastest gain that worked (2.0 s), which overshot by 3.5 points on a tight
#: seal with a little extra lag.
DEFAULT_TI_S = 3.0
#: The fastest the controller may add power, % per second. It may always take
#: power away as fast as it likes -- the leak is the only way down, and
#: hesitating to cut is the dangerous direction.
DEFAULT_RISE_PER_S = 4.0


@dataclass
class PI:
    kc: float = DEFAULT_KC
    ti_s: float = DEFAULT_TI_S
    rise_per_s: float = DEFAULT_RISE_PER_S
    out_max: float = 100.0
    #: What the controller is currently asking for, before rounding.
    output: float = 0.0
    integral: float = 0.0

    def reset(self, output: float) -> None:
        """Carry on from `output` without a jump: the integral absorbs it.

        Used when a new target is set, and after seat once the shorts are
        taut, where the right move is to drop to a known-safe power and let
        the integral build from there.
        """
        self.output = max(0.0, min(self.out_max, output))
        self.integral = self.output

    def update(self, target: float, measured: float, dt: float) -> int:
        """One step. Returns whole percent, which is all the triac takes."""
        if dt <= 0:
            return int(round(self.output))
        error = target - measured
        wanted = self.kc * error + self.integral
        out = max(0.0, min(self.out_max, wanted))
        out = min(out, self.output + self.rise_per_s * dt)

        # Conditional integration: hold the integral still while the output is
        # pinned in the direction the error is pushing it. Without this, a
        # stretch where the pumps cannot keep up -- or the rise limit is
        # biting -- stores power that comes out later as overshoot.
        pinned_high = out < wanted - 1e-9 and error > 0
        pinned_low = out <= 0.0 and error < 0
        if not (pinned_high or pinned_low) and self.ti_s > 0:
            self.integral += self.kc * error * dt / self.ti_s
            self.integral = max(0.0, min(self.out_max, self.integral))

        self.output = out
        return int(round(out))
