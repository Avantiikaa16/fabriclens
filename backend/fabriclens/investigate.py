"""Reproduce a suspected change in isolation, then verify that reverting it recovers.

Design is A-B-A: control -> suspect applied -> suspect reverted. A before/after
comparison alone cannot separate the change from drift on a noisy shared host; the
final A leg can. The suspect is always reverted, including on errors and Ctrl-C.

The three legs are interleaved in rounds. On the kind lab, throughput with no impairment
drifted by about 40% within a minute (docs/RESULTS.md). Running each leg as one long block
would report that drift as an effect of the change.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import Enum

from .regression import Comparison, Samples, Verdict, compare, share_of_shift

# An effect counts as gone when at most this share of the original slowdown can remain
# (upper 95% bound). Fixed before the runs that use it.
NEGLIGIBLE = 0.20
LEGS = ("control", "suspect_applied", "suspect_reverted")


class Outcome(str, Enum):
    CONFIRMED = "confirmed_and_recovered"
    NOT_REPRODUCED = "not_reproduced"
    PARTIAL = "partially_reproduced"
    NOT_RECOVERED = "reproduced_but_not_recovered"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class Investigation:
    outcome: Outcome
    explanation: str
    reproduction: list[Comparison]
    recovery: list[Comparison]
    samples: dict[str, Samples] = field(repr=False)
    shares: dict[str, dict[str, float | None]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "outcome": self.outcome.value,
            "explanation": self.explanation,
            "reproduction": [c.to_dict() for c in self.reproduction],
            "recovery": [c.to_dict() for c in self.recovery],
            "samples": self.samples,
            "shares": self.shares,
        }


def reproduce(
    symptoms: set[str],
    measure: Callable[[str], Samples],
    suspect: Callable[[], AbstractContextManager[object]],
    rounds: int = 5,
    reset: Callable[[], None] = lambda: None,
    incident_shift: dict[str, float] | None = None,
) -> Investigation:
    """Run A-B-A for the metrics that regressed in the original incident.

    `measure(leg)` returns the samples for one round of that leg. `suspect()` is a
    context manager that applies the change on enter and must revert it on exit.
    `reset()` sets the known-good value before each control, so that a control goes through
    the same disturbance (such as an agent restart) as the other two legs.
    `incident_shift` is how much each metric worsened in the incident being explained.
    """
    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    if not symptoms:
        raise ValueError("reproduce() needs at least one regressed metric")
    names = sorted(symptoms)
    samples: dict[str, Samples] = {leg: {} for leg in LEGS}

    def record(leg: str) -> None:
        for name, values in measure(leg).items():
            samples[leg].setdefault(name, []).extend(values)

    for _ in range(rounds):
        reset()
        record("control")
        with suspect():
            record("suspect_applied")
        record("suspect_reverted")

    control, applied, reverted = (samples[leg] for leg in LEGS)
    reproduction = compare(control, applied, metrics=names)
    recovery = compare(control, reverted, metrics=names)
    shares = {
        "applied": {n: share_of_shift(n, control, applied, (incident_shift or {}).get(n))
                    for n in names},
        "reverted": {c.metric: share_of_shift(c.metric, control, reverted, c.worsening)
                     for c in reproduction if c.verdict is Verdict.REGRESSION}}
    outcome, why = _conclude(reproduction, recovery, shares)
    return Investigation(outcome, why, reproduction, recovery, samples, shares)


def _negligible(share: float | None) -> bool:
    return share is not None and share <= NEGLIGIBLE


def _conclude(reproduction: list[Comparison], recovery: list[Comparison],
              shares: dict[str, dict[str, float | None]]) -> tuple[Outcome, str]:
    hit = {c.metric for c in reproduction if c.verdict is Verdict.REGRESSION}
    unsure = {c.metric for c in reproduction
              if c.verdict in (Verdict.INCONCLUSIVE, Verdict.INSUFFICIENT_DATA)
              and not _negligible(shares["applied"][c.metric])}
    wanted = {c.metric for c in reproduction}
    if not hit:
        if unsure:
            return Outcome.INCONCLUSIVE, f"Too noisy or too few runs to judge: {sorted(unsure)}."
        return Outcome.NOT_REPRODUCED, "Applying the change alone did not reproduce the regression."

    after = {c.metric: c.verdict for c in recovery}
    still_bad = sorted(m for m in hit if after[m] is Verdict.REGRESSION)
    if still_bad:
        return Outcome.NOT_RECOVERED, (
            f"Reverting did not restore {still_bad}; environment drift or another cause is likely.")
    unproven = sorted(
        m for m in hit if after[m] not in (Verdict.NO_REGRESSION, Verdict.IMPROVEMENT)
        and not _negligible(shares["reverted"][m]))
    if unproven:
        return Outcome.INCONCLUSIVE, f"Reproduced, but recovery is not proven for {unproven}."
    if hit != wanted:
        return Outcome.PARTIAL, (
            f"Reproduced and recovered {sorted(hit)}, but not {sorted(wanted - hit)}; "
            "the change is at most a contributing cause.")
    text = "The change alone reproduced every symptom and reverting it recovered."
    # Say so when recovery rests on the size of the effect and not on the strict limit.
    left = [shares["reverted"][m] for m in sorted(hit) if after[m] is Verdict.INCONCLUSIVE]
    if left:
        text += (f" Noise hides small differences, but at most {max(0, *left):.0%} of the "
                 "slowdown can remain.")
    return Outcome.CONFIRMED, text
