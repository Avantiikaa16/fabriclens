"""The full workflow: detect, correlate, reproduce each suspect alone, report.

The investigator is given measurements and snapshots only. It never sees which
changes were injected; the caller stores that separately for scoring.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

from .correlate import Change, diff, rank
from .investigate import Outcome, reproduce
from .regression import Samples, Verdict, compare

Setter = Callable[[str | None], None]


def investigate(
    healthy: Samples,
    degraded: Samples,
    before: dict[str, str],
    after: dict[str, str],
    setters: dict[str, Setter],
    measure: Callable[[str], Samples],
    rounds: int,
) -> dict:
    """Return a report. The lab is left with every reproducible change reverted."""
    detection = compare(healthy, degraded)
    symptoms = {c.metric for c in detection if c.verdict is Verdict.REGRESSION}
    changes = diff(before, after)
    ranked, unlinked = rank(changes, symptoms)
    report: dict = {
        "detection": [c.to_dict() for c in detection],
        "symptoms": sorted(symptoms),
        "changes": [vars(c) for c in changes],
        "suspects": [],
        "changes_without_a_rule": [c.path for c in unlinked],
    }
    # Start every reproduction from the known-good configuration.
    for change in changes:
        if change.path in setters:
            setters[change.path](change.before)

    shift = {c.metric: c.worsening for c in detection if c.metric in symptoms}

    def test(label: str, group: list[Change]) -> dict:
        def reset() -> None:
            for change in group:
                setters[change.path](change.before)

        return reproduce(symptoms, lambda leg: measure(f"{label}:{leg}"),
                         lambda: _applied(group, setters), rounds, reset, shift).to_dict()

    for hypothesis in ranked:
        change = hypothesis.change
        entry = {"hypothesis": hypothesis.to_dict(), "tested": change.path in setters}
        if entry["tested"]:
            entry["result"] = test(change.path, [change])
        report["suspects"].append(entry)

    # Changes can be harmless apart and harmful together, so do not stop at single ones.
    testable = [h.change for h in ranked if h.change.path in setters]
    confirmed = any(s["tested"] and s["result"]["outcome"] == Outcome.CONFIRMED.value
                    for s in report["suspects"])
    if len(testable) > 1 and not confirmed:
        report["combination"] = {"paths": [c.path for c in testable],
                                 "result": test("combination", testable)}
    report["conclusion"] = _conclude(symptoms, report["suspects"], report.get("combination"))
    return report


@contextmanager
def _applied(changes: Iterable[Change], setters: dict[str, Setter]) -> Iterator[None]:
    try:
        for change in changes:
            setters[change.path](change.after)
        yield
    finally:
        for change in changes:
            setters[change.path](change.before)


def _conclude(symptoms: set[str], suspects: list[dict], combination: dict | None) -> dict:
    def paths(*outcomes: Outcome) -> list[str]:
        wanted = {o.value for o in outcomes}
        return [s["hypothesis"]["change"]["path"] for s in suspects
                if s["tested"] and s["result"]["outcome"] in wanted]

    confirmed = paths(Outcome.CONFIRMED)
    together = (combination["paths"] if combination
                and combination["result"]["outcome"] == Outcome.CONFIRMED.value else [])
    if not symptoms:
        text = "No regression was proven, so there is nothing to investigate."
    elif confirmed:
        text = f"Confirmed cause: {', '.join(confirmed)}. Reverting it restored performance."
    elif together:
        text = (f"No single change explains every symptom, but these together do: "
                f"{', '.join(together)}. Reverting them restored performance.")
    else:
        text = "No suspect was both reproduced and proven to recover."
    return {
        "text": text,
        "confirmed": confirmed,
        "confirmed_together": together,
        "contributing": paths(Outcome.PARTIAL),
        "cleared": paths(Outcome.NOT_REPRODUCED),
        "unresolved": paths(Outcome.INCONCLUSIVE, Outcome.NOT_RECOVERED),
        "untested": [s["hypothesis"]["change"]["path"] for s in suspects if not s["tested"]],
    }
