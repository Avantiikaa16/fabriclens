"""Synthetic numbers with known ground truth, used only to test the statistics."""

import random

import pytest

from fabriclens.regression import Verdict, compare, rank_test

TCP = "tcp_throughput_bps"


def one(base, cand, metric=TCP):
    return compare({metric: base}, {metric: cand})[0]


def test_exact_p_value_known_case():
    # Complete separation, 5 vs 5: 2 / C(10,5).
    assert rank_test([1, 2, 3, 4, 5], [6, 7, 8, 9, 10]) == pytest.approx(2 / 252)
    assert rank_test([1, 1, 1], [1, 1, 1]) == 1.0


def test_clear_drop_is_regression_and_direction_matters():
    hi, lo = [100, 101, 99, 100, 102], [70, 71, 69, 70, 72]
    assert one(hi, lo).verdict is Verdict.REGRESSION
    assert one(lo, hi).verdict is Verdict.IMPROVEMENT
    assert one(lo, hi, "rtt_avg_ms").verdict is Verdict.REGRESSION


def test_significant_but_tiny_shift_is_not_a_regression():
    row = one([100, 100.1, 100.2, 99.9, 99.8], [98, 98.1, 98.2, 97.9, 97.8])
    assert row.p_value < 0.05 and row.verdict is Verdict.NO_REGRESSION


def test_noisy_data_is_inconclusive_not_ok():
    assert one([50, 100, 150, 80, 120], [40, 95, 160, 70, 90]).verdict is Verdict.INCONCLUSIVE


def test_too_few_or_missing_runs():
    assert one([100] * 4, [50] * 4).verdict is Verdict.INSUFFICIENT_DATA
    assert one([100, None, 100, 100, 100], [50] * 5).verdict is Verdict.INSUFFICIENT_DATA
    assert compare({TCP: [1.0] * 5}, {})[0].verdict is Verdict.INSUFFICIENT_DATA


def test_zero_baseline_loss_uses_absolute_threshold():
    row = one([0, 0, 0, 0, 0], [2, 2.1, 1.9, 2, 2.2], "udp_loss_pct")
    assert row.verdict is Verdict.REGRESSION and row.worsening == pytest.approx(2)


def test_holm_correction_raises_p_values():
    base = {m: [10, 11, 12, 13, 14] for m in (TCP, "rtt_avg_ms", "http_p50_ms")}
    cand = {m: [20, 21, 22, 23, 24] for m in base}
    assert compare(base, cand)[0].p_value == pytest.approx(3 * 2 / 252)


def test_false_alarm_rate_and_power():
    rng = random.Random(1)

    def runs(mean):
        return [rng.gauss(mean, 5) for _ in range(6)]

    trials = 150
    false_alarms = sum(one(runs(100), runs(100)).verdict is Verdict.REGRESSION
                       for _ in range(trials))
    detected = sum(one(runs(100), runs(70)).verdict is Verdict.REGRESSION for _ in range(trials))
    assert false_alarms / trials <= 0.05
    assert detected / trials >= 0.95
