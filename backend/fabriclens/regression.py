"""Decide whether a metric regressed between two sets of repeated runs.

A verdict needs BOTH statistical evidence (a permutation rank test, Holm-corrected
across metrics) and practical significance (median shift beyond a threshold).
"No regression" is also a claim that needs evidence: the bootstrap interval must
exclude a shift as large as the threshold. Anything else is INCONCLUSIVE.

The sample is one benchmark RUN, not one packet or iteration: iterations inside
a run are correlated, and treating them as independent would overstate confidence.
"""

from __future__ import annotations

import math
import random
from dataclasses import asdict, dataclass
from enum import Enum
from itertools import combinations
from statistics import median

ALPHA = 0.05
MIN_RUNS = 5
MAX_EXACT = 50_000
RESAMPLES = 5_000


class Verdict(str, Enum):
    REGRESSION = "regression"
    IMPROVEMENT = "improvement"
    NO_REGRESSION = "no_regression"
    INCONCLUSIVE = "inconclusive"
    INSUFFICIENT_DATA = "insufficient_data"


@dataclass(frozen=True)
class Metric:
    unit: str
    higher_is_better: bool
    threshold: float
    # Metrics whose healthy value is near 0 use an absolute threshold, because
    # a relative change from zero is undefined.
    absolute: bool = False


METRICS: dict[str, Metric] = {
    "tcp_throughput_bps": Metric("bit/s", True, 0.10),
    "tcp_retransmits": Metric("segments", False, 50, absolute=True),
    "udp_throughput_bps": Metric("bit/s", True, 0.10),
    "udp_jitter_ms": Metric("ms", False, 0.5, absolute=True),
    "udp_loss_pct": Metric("%", False, 0.5, absolute=True),
    "ping_loss_pct": Metric("%", False, 0.5, absolute=True),
    "rtt_avg_ms": Metric("ms", False, 0.20),
    "http_p50_ms": Metric("ms", False, 0.20),
    "http_p99_ms": Metric("ms", False, 0.30),
    "allreduce_p50_ms": Metric("ms", False, 0.15),
    "ddp_step_p50_ms": Metric("ms", False, 0.15),
}


@dataclass(frozen=True)
class Comparison:
    metric: str
    unit: str
    verdict: Verdict
    baseline_median: float | None
    candidate_median: float | None
    # Positive means worse, whatever the metric's direction.
    worsening: float | None
    worsening_ci95: tuple[float, float] | None
    threshold: float
    threshold_kind: str
    p_value: float | None
    n_baseline: int
    n_candidate: int
    note: str = ""

    def to_dict(self) -> dict:
        return {**asdict(self), "verdict": self.verdict.value}


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def rank_test(a: list[float], b: list[float], seed: int = 0) -> float:
    """Two-sided permutation p-value on rank sums (Mann-Whitney), tie-safe."""
    ranks = _ranks(a + b)
    n, k = len(ranks), len(a)
    centre = k * (n + 1) / 2
    observed = abs(sum(ranks[:k]) - centre) - 1e-9
    if math.comb(n, k) <= MAX_EXACT:
        sums = [sum(c) for c in combinations(ranks, k)]
        return sum(abs(s - centre) >= observed for s in sums) / len(sums)
    rng = random.Random(seed)
    hits = sum(abs(sum(rng.sample(ranks, k)) - centre) >= observed for _ in range(20_000))
    return (hits + 1) / 20_001


def _worsening(metric: Metric, base: float, cand: float) -> float:
    delta = base - cand if metric.higher_is_better else cand - base
    return delta if metric.absolute else delta / base


def _bootstrap_ci(metric: Metric, a: list[float], b: list[float]) -> tuple[float, float]:
    rng = random.Random(0)
    shifts = sorted(
        _worsening(metric, median(rng.choices(a, k=len(a))), median(rng.choices(b, k=len(b))))
        for _ in range(RESAMPLES)
    )
    return shifts[int(0.025 * RESAMPLES)], shifts[int(0.975 * RESAMPLES) - 1]


Samples = dict[str, list[float | None]]


def share_of_shift(name: str, base: Samples, other: Samples, shift: float | None) -> float | None:
    """Upper 95% bound on how much of a known `shift` is present between base and other.

    On a noisy host an effect of 40 times the baseline can be plainly gone while a 15% one
    still cannot be excluded. This asks the question that matters: how much of it is left?
    None means that it cannot be judged.
    """
    a = [v for v in base.get(name, []) if v is not None]
    b = [v for v in other.get(name, []) if v is not None]
    if not shift or shift <= 0 or min(len(a), len(b)) < MIN_RUNS or min(a) <= 0:
        return None
    return _bootstrap_ci(METRICS[name], a, b)[1] / shift


def compare(
    baseline: Samples,
    candidate: Samples,
    *,
    metrics: list[str] | None = None,
    min_runs: int = MIN_RUNS,
) -> list[Comparison]:
    """Compare every known metric present on either side (or just `metrics`)."""
    names = metrics or [m for m in METRICS if m in baseline or m in candidate]
    rows = []
    for name in names:
        spec = METRICS[name]
        a = [float(v) for v in baseline.get(name, []) if v is not None]
        b = [float(v) for v in candidate.get(name, []) if v is not None]
        usable = len(a) >= min_runs and len(b) >= min_runs
        if usable and not spec.absolute and min(a) <= 0:
            usable = False
        rows.append((name, spec, a, b, rank_test(a, b) if usable else None))

    # Holm step-down: testing many metrics must not inflate false alarms.
    tested = sorted((r[4], r[0]) for r in rows if r[4] is not None)
    adjusted: dict[str, float] = {}
    running = 0.0
    for i, (p, name) in enumerate(tested):
        running = max(running, min(1.0, p * (len(tested) - i)))
        adjusted[name] = running

    return [_judge(n, s, a, b, adjusted.get(n), min_runs) for n, s, a, b, _ in rows]


def _judge(
    name: str, spec: Metric, a: list[float], b: list[float], p: float | None, min_runs: int
) -> Comparison:
    med_a = median(a) if a else None
    med_b = median(b) if b else None
    worse = ci = None
    if p is None:
        verdict = Verdict.INSUFFICIENT_DATA
        note = f"need at least {min_runs} usable, positive-baseline runs per side"
    else:
        worse = _worsening(spec, med_a, med_b)
        ci = _bootstrap_ci(spec, a, b)
        note = ""
        if p < ALPHA and worse >= spec.threshold:
            verdict = Verdict.REGRESSION
        elif p < ALPHA and worse <= -spec.threshold:
            verdict = Verdict.IMPROVEMENT
        elif ci[1] < spec.threshold:
            verdict = Verdict.NO_REGRESSION
        else:
            verdict = Verdict.INCONCLUSIVE
            note = "a shift as large as the threshold cannot be ruled out; run more repetitions"
    return Comparison(
        metric=name, unit=spec.unit, verdict=verdict,
        baseline_median=med_a, candidate_median=med_b, worsening=worse, worsening_ci95=ci,
        threshold=spec.threshold, threshold_kind="absolute" if spec.absolute else "relative",
        p_value=p, n_baseline=len(a), n_candidate=len(b), note=note,
    )
