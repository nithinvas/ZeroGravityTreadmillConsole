from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from treadmill.protocol.sample_clock import SampleClock

NOMINAL_US = 1_000_000 / 976.5625  # 1024 us


def feed(clock: SampleClock, arrivals: list[int]) -> list[int]:
    stamps: list[int] = []
    for arrival in arrivals:
        stamps.extend(clock.stamp(4, arrival))
    return stamps


def test_first_packet_is_spread_by_the_nominal_period() -> None:
    stamps = SampleClock(NOMINAL_US).stamp(4, 1_000_000)

    assert stamps == [996_928, 997_952, 998_976, 1_000_000]


def test_tracks_976_samples_per_second() -> None:
    clock = SampleClock(NOMINAL_US)
    arrivals = [round(i * 4 * NOMINAL_US) for i in range(300)]
    stamps = feed(clock, arrivals)

    assert abs(clock.observed_period_us - NOMINAL_US) < 1.0
    gaps = [b - a for a, b in zip(stamps[-40:], stamps[-39:], strict=False)]
    assert all(abs(g - NOMINAL_US) <= 2 for g in gaps)


def test_learns_a_rate_far_from_nominal() -> None:
    # The firmware's OSR 16384 with an 8.192 MHz clock would give 250 Sa/s, not 976.5625.
    clock = SampleClock(NOMINAL_US)
    feed(clock, [i * 16_000 for i in range(100)])

    assert abs(clock.observed_period_us - 4_000) < 20


def test_never_runs_backwards_under_bursty_delivery() -> None:
    clock = SampleClock(NOMINAL_US)
    arrivals = [0, 4_096, 8_192, 8_300, 8_350, 20_000, 24_096, 24_100, 60_000, 64_096]
    stamps = feed(clock, arrivals)

    assert all(b >= a for a, b in zip(stamps, stamps[1:], strict=False))


def test_snaps_to_arrival_after_a_stall() -> None:
    clock = SampleClock(NOMINAL_US)
    feed(clock, [round(i * 4 * NOMINAL_US) for i in range(50)])
    after = clock.stamp(4, 5_000_000_000)

    assert after[-1] == 5_000_000_000


def test_relearns_after_a_real_rate_change() -> None:
    clock = SampleClock(NOMINAL_US)
    arrivals = [round(i * 4 * NOMINAL_US) for i in range(50)]
    last = arrivals[-1]
    arrivals += [last + k * 40_000 for k in range(1, 40)]  # 10x slower from here
    feed(clock, arrivals)

    assert abs(clock.observed_period_us - 10_000) < 500


@settings(max_examples=200)
@given(st.lists(st.integers(0, 50_000), min_size=2, max_size=60))
def test_monotonic_for_any_arrival_gaps(gaps: list[int]) -> None:
    clock = SampleClock(NOMINAL_US)
    t = 0
    arrivals = []
    for gap in gaps:
        t += gap
        arrivals.append(t)
    stamps = feed(clock, arrivals)

    assert all(b >= a for a, b in zip(stamps, stamps[1:], strict=False))


def test_transfers_that_arrive_together_are_one_observation() -> None:
    # The link layer hands over every payload from one read with one arrival
    # time. Counting each as its own zero-length period dragged the mean towards
    # zero -- 0.0 us on the link simulator, a sample period no timing survives,
    # and a "dropped samples" count with over a hundred digits.
    clock = SampleClock(NOMINAL_US)
    t = 0.0
    for _ in range(300):
        t += 3 * 3 * NOMINAL_US
        for _ in range(3):                      # three packets in one read
            clock.stamp(3, round(t))

    assert abs(clock.observed_period_us - NOMINAL_US) < 5.0


def test_samples_arriving_together_are_still_spread_in_time() -> None:
    clock = SampleClock(NOMINAL_US)
    stamps: list[int] = []
    t = 0.0
    for _ in range(100):
        t += 2 * 3 * NOMINAL_US
        stamps += clock.stamp(3, round(t))
        stamps += clock.stamp(3, round(t))
    gaps = [b - a for a, b in zip(stamps[-30:], stamps[-29:], strict=False)]

    assert all(b >= a for a, b in zip(stamps, stamps[1:], strict=False))
    assert sum(gaps) / len(gaps) > 0.8 * NOMINAL_US


def test_lumpy_reads_do_not_bias_the_period() -> None:
    # The link simulator wakes every ~0.75 ms and hands over whatever whole
    # three-sample packets the board has finished: sometimes none, one or two.
    import random

    rng = random.Random(7)
    clock = SampleClock(NOMINAL_US)
    now, made, sent = 0.0, 0, 0
    for _ in range(20_000):
        now += rng.uniform(500, 1_300)
        made = int(now / NOMINAL_US)
        while sent + 3 <= made:
            clock.stamp(3, round(now))
            sent += 3

    assert abs(clock.observed_period_us - NOMINAL_US) < 0.01 * NOMINAL_US


def test_the_period_holds_steady_under_real_usb_jitter() -> None:
    # On the rig, after the first fix, the period swung 858..1121 us against a
    # true ~1031: forgetting 5% per three-sample interval is a memory of about
    # sixty samples, and USB delivery jitter dominates that. It must read the
    # rate over seconds, not milliseconds.
    import random

    rng = random.Random(11)
    true_us = 1_031.0
    clock = SampleClock(NOMINAL_US)
    now, sent, worst = 0.0, 0, 0.0
    for i in range(30_000):
        now += rng.uniform(300, 2_500)
        made = int(now / true_us)
        jitter = rng.uniform(-600, 600)
        while sent + 3 <= made:
            clock.stamp(3, round(now + jitter))
            sent += 3
        if i > 6_000:
            worst = max(worst, abs(clock.observed_period_us - true_us) / true_us)

    assert worst < 0.01, f"wandered {100 * worst:.1f}% from the true period"


def test_delivery_pauses_do_not_bias_the_period_low() -> None:
    # After the second fix the rig read a steady 926-946 us against a true
    # ~1029. USB sometimes pauses for a few milliseconds and then delivers the
    # backlog in quick reads. Throwing away the pause as a "stall" while
    # counting the backlog's samples drops time and keeps samples.
    import random

    rng = random.Random(5)
    true_us = 1_029.0
    clock = SampleClock(NOMINAL_US)
    now, sent = 0.0, 0
    for _ in range(40_000):
        now += rng.uniform(8_000, 15_000) if rng.random() < 0.03 else rng.uniform(300, 1_500)
        made = int(now / true_us)
        while sent + 3 <= made:
            clock.stamp(3, round(now))
            sent += 3
            now += rng.uniform(5, 40)            # the backlog, read back to back

    assert abs(clock.observed_period_us - true_us) < 0.01 * true_us, clock.observed_period_us
