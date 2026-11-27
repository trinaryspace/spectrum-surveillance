import random

from sss.clock import ClockFit


def synth(clock, offset_ns, drift_ppm, seconds, seed=1, base_lat_us=200, jitter_mean_us=1500, t0_us=5_000_000):
    rng = random.Random(seed)
    k = 1 + drift_ppm * 1e-6
    for i in range(int(seconds * 10)):
        t_us = t0_us + i * 100_000
        true_ns = offset_ns + int(t_us * 1000 * k)
        lat_ns = int((base_lat_us + rng.expovariate(1 / jitter_mean_us)) * 1000)
        if rng.random() < 0.02:
            lat_ns += 50_000_000  # occasional OS stall
        clock.add(t_us, true_ns + lat_ns)

    def true(t_us):
        return offset_ns + int(t_us * 1000 * k) + base_lat_us * 1000
    return true


def test_recovers_offset_and_drift():
    c = ClockFit()
    true = synth(c, offset_ns=123_456_789_000_000, drift_ppm=42.0, seconds=45)
    assert abs(c.drift_ppm - 42.0) < 10.0
    last_t = 5_000_000 + 449 * 100_000
    for t_us in (last_t - 20_000_000, last_t, last_t + 1_000_000):
        assert abs(c.to_host_ns(t_us) - true(t_us)) < 500_000  # within 0.5 ms of the latency floor
    assert c.residual_us < 1000
    assert c.n_points <= 32  # sliding window of ~30 one-second buckets


def test_negative_drift():
    c = ClockFit()
    synth(c, offset_ns=10**15, drift_ppm=-30.0, seconds=40, seed=7)
    assert abs(c.drift_ppm + 30.0) < 10.0


def test_not_ready_then_offset_only():
    c = ClockFit()
    assert c.to_host_ns(1) is None
    c.add(1_000_000, 5_000_000_000)
    assert c.to_host_ns(1_000_000) == 5_000_000_000
    assert c.to_host_ns(2_000_000) == 6_000_000_000


def test_reboot_resets():
    c = ClockFit()
    synth(c, offset_ns=10**12, drift_ppm=0, seconds=10, t0_us=100_000_000)
    c.add(50_000, 10**12 + 200 * 10**9)  # clock went back: board rebooted
    assert c.resets == 1
    assert c.n_points == 1
