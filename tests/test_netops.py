import pytest

from fabriclens import capacity, netops
from fabriclens.correlate import diff, rank
from fabriclens.regression import compare

LINKS = [{"name": f"{a}-{b}", "ends": [a, b], "mbit": m}
         for a, b, m in (("r1", "r2", 100), ("r2", "r4", 100), ("r1", "r3", 40), ("r3", "r4", 40))]
ONE = {"shares": {"r1-r2": 1.0, "r2-r4": 1.0, "r1-r3": 0.001, "r3-r4": 0.001}}
HALF = {"shares": dict.fromkeys(("r1-r2", "r2-r4", "r1-r3", "r3-r4"), 0.5)}


def test_months_until():
    assert capacity.months_until(50, 100, 100) == pytest.approx(1)
    assert capacity.months_until(120, 100, 5) == 0
    assert capacity.months_until(50, 100, 0) is None


def test_plan_finds_the_bottleneck():
    doc = capacity.plan(LINKS, {"one": ONE, "half": HALF}, demand=50, growth_pct=5)
    assert doc["options"]["one"]["max_demand_mbit"] == 80
    # Half of the traffic on a 40 Mbit/s link: the smaller link limits an equal split.
    assert doc["options"]["half"]["max_demand_mbit"] == 64
    assert doc["options"]["half"]["bottleneck"] in ("r1-r3", "r3-r4")
    assert "r1-r3" not in doc["options"]["one"]["use_now"]
    assert doc["failure"]["max_demand_mbit"] == 32 and doc["failure"]["months_left"] == 0
    assert "'one'" in doc["recommendations"][0] and "already" in doc["recommendations"][1]


def test_shares_ignore_congested_loads():
    def at(load, link, loss):
        return {"offered_mbit": load, "loss_pct": loss, "links": {"r1-r2": link}}

    assert capacity.shares([at(10, 5, 0), at(20, 12, 0), at(90, 40, 30)]) == {"r1-r2": 0.55}
    with pytest.raises(ValueError):
        capacity.shares([at(90, 40, 30)])


@pytest.mark.parametrize("demand,growth", [(0, 5), (float("nan"), 5), (50, -1), (50, 101)])
def test_plan_rejects_bad_assumptions(demand, growth):
    with pytest.raises(ValueError):
        capacity.plan(LINKS, {"one": ONE}, demand, growth)


def bgp(sent=0, received=0, notification=0):
    return {"sent": sent, "received": received, "notification": notification}


@pytest.mark.parametrize("a,b,seen,words", [
    ("DOWN", "UP", bgp(), "link between the routers is down"),
    ("UP", "UP", bgp(sent=5), "do not get through"),
    ("UP", "UP", bgp(5, 5, 1), "reject the session"),
    ("UP", "UP", bgp(5, 5), "not up yet")])
def test_explain_session(a, b, seen, words):
    assert words in netops.explain_session("r1", "r2", a, b, seen)["cause"]


def test_count_bgp():
    text = """12:00:00.0 IP (tos 0xc0, ttl 1)
    10.0.18.1.179 > 10.0.18.2.40000: Flags [P.], length 19: BGP
\tKeepalive Message (4), length: 19
12:00:00.1 IP (tos 0xc0, ttl 1)
    10.0.18.2.40000 > 10.0.18.1.179: Flags [P.], length 50: BGP
\tUpdate Message (2), length: 50"""
    counts = netops.count_bgp(text, {"10.0.18.1"})
    assert counts == {"sent": 1, "received": 1, "update": 1, "keepalive": 1, "notification": 0}


def test_routing_changes_are_ranked_as_suspects():
    changes = diff({"routing/r1/local_pref/r3": 100, "routing/r1/bfd": 0},
                   {"routing/r1/local_pref/r3": 300, "routing/r1/bfd": 1})
    ranked, unlinked = rank(changes, {"tcp_throughput_bps"})
    assert [h.change.path for h in ranked] == ["routing/r1/local_pref/r3"]
    assert [c.path for c in unlinked] == ["routing/r1/bfd"]


GOOD, BAD = [100, 101, 99, 100, 102], [40, 41, 39, 40, 42]


@pytest.mark.parametrize("confirmed,after,check,expected", [
    (["p"], GOOD, True, "approve"), ([], GOOD, True, "do_not_approve"),
    (["p"], BAD, True, "do_not_approve"), (["p"], GOOD, False, "do_not_approve")])
def test_approval_needs_every_requirement(confirmed, after, check, expected):
    report = {"conclusion": {"confirmed": confirmed},
              "changes": [{"path": "p", "before": 100, "after": 300}]}
    m = "tcp_throughput_bps"
    result = netops.approval(report, compare({m: GOOD}, {m: after}), [{"ok": check}])
    assert result["recommendation"] == expected
