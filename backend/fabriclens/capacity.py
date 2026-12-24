"""Capacity projection from measured traffic shares. Pure functions, no network access.

Assumptions, all shown to the reader with the result:
- Current demand and monthly growth are inputs, not measurements.
- Demand grows by a constant percentage each month.
- Each link keeps the average share of traffic measured for that routing option. With an
  equal split the share depends on how flows hash, so it varies from run to run.
- A link is congested above 80% average use, which leaves room for bursts.
"""

from __future__ import annotations

import json
import math

THRESHOLD = 0.80
HORIZON = 12


def udp_summary(text: str) -> dict[str, float]:
    end = json.loads(text)["end"]
    received = end.get("sum_received") or end["sum"]
    return {"mbit": round(received["bits_per_second"] / 1e6, 2),
            "loss_pct": round(received["lost_percent"], 2), "seconds": end["sum"]["seconds"]}


def months_until(demand: float, limit: float, growth_pct: float) -> float | None:
    """Months until demand exceeds limit. 0 if it already does, None if it never will."""
    if demand > limit:
        return 0.0
    if growth_pct <= 0:
        return None
    return math.log(limit / demand) / math.log(1 + growth_pct / 100)


def shares(measured: list[dict]) -> dict[str, float]:
    """Average share of offered traffic per link, ignoring loads that caused loss."""
    clean = [m for m in measured if m["loss_pct"] < 1]
    if not clean:
        raise ValueError("every load caused packet loss, so traffic shares are unknown")
    return {n: sum(m["links"][n] / m["offered_mbit"] for m in clean) / len(clean)
            for n in clean[0]["links"]}


def plan(links: list[dict], options: dict[str, dict], demand: float, growth_pct: float) -> dict:
    if not demand > 0 or not 0 <= growth_pct <= 100:
        raise ValueError("demand must be positive and growth between 0 and 100 percent")
    size = {x["name"]: x["mbit"] for x in links}
    future = demand * (1 + growth_pct / 100) ** HORIZON
    out = {}
    for name, option in options.items():
        # Links carrying only routing chatter are not on this option's path.
        used = {n: s for n, s in option["shares"].items() if s > 0.05}
        limit = {n: THRESHOLD * size[n] / s for n, s in used.items()}
        tightest = min(limit, key=limit.__getitem__)
        out[name] = {
            **option,
            "bottleneck": tightest,
            "max_demand_mbit": round(limit[tightest], 1),
            "months_left": months_until(demand, limit[tightest], growth_pct),
            "use_now": {n: demand * s / size[n] for n, s in used.items()},
            "use_at_horizon": {n: future * s / size[n] for n, s in used.items()},
        }
    # Surviving any single link failure means one path must carry everything.
    paths = _paths(links)
    weakest = min(paths, key=lambda p: min(size[n] for n in p))
    survivable = THRESHOLD * min(size[n] for n in weakest)
    return {
        "assumptions": {"demand_mbit": demand, "growth_pct_per_month": growth_pct,
                        "threshold_pct": THRESHOLD * 100, "horizon_months": HORIZON},
        "links": links, "options": out, "demand_at_horizon_mbit": round(future, 1),
        "failure": {"weakest_path": weakest, "max_demand_mbit": survivable,
                    "months_left": months_until(demand, survivable, growth_pct)},
        "recommendations": _recommend(out, size, future, weakest, demand),
    }


def _paths(links: list[dict]) -> list[list[str]]:
    """Link names of each r1-to-r4 path through one transit router."""
    transit: dict[str, list[str]] = {}
    for x in links:
        middle = next(r for r in x["ends"] if r not in ("r1", "r4"))
        transit.setdefault(middle, []).append(x["name"])
    return list(transit.values())


def _recommend(options: dict, size: dict, future: float, weakest: list[str],
               demand: float) -> list[str]:
    best = max(options, key=lambda n: options[n]["max_demand_mbit"])
    need = math.ceil(future / THRESHOLD / 10) * 10
    out = [(f"Use '{best}': it carries the most traffic before a link passes "
           f"{THRESHOLD:.0%}, {options[best]['max_demand_mbit']:.0f} Mbit/s, limited by "
           f"{options[best]['bottleneck']}.")]
    small = [n for n in weakest if size[n] < need]
    if small:
        when = "already" if demand > THRESHOLD * min(size[n] for n in weakest) else "within a year"
        out.append(f"Upgrade {' and '.join(small)} to at least {need} Mbit/s. If the other path "
                   f"fails, these links would {when} carry more than {THRESHOLD:.0%}.")
    if options[best]["max_demand_mbit"] < future:
        out.append(f"No routing option alone is enough for {future:.0f} Mbit/s in {HORIZON} "
                   "months, so rerouting delays the upgrade but does not replace it.")
    return out
