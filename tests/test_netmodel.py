import ipaddress

import pytest

from fabriclens.netlab import longest_gap
from fabriclens.netmodel import (
    Intent,
    check_policy,
    containerlab_topology,
    expected_exits,
    full_policy,
    parse_policy,
    render,
)

I = Intent.load()


def test_addresses_are_unique_and_link_ends_match():
    ports = [p for ps in I.ports.values() for p in ps]
    assert len({p.v4.ip for p in ports}) == len(ports) == len({p.v6.ip for p in ports})
    for p in ports:
        back = next(q for q in I.ports[p.peer] if q.peer == p.router)
        assert p.peer_v4 == back.v4.ip and p.v4.network == back.v4.network
        assert p.peer_v6 == back.v6.ip and p.v6.network == back.v6.network


def test_lab_addresses_are_private_and_nodes_have_no_management_network():
    assert all(ipaddress.ip_network(n).is_private for f in I.allowed() for n in f)
    nodes = containerlab_topology(I)["topology"]["nodes"]
    assert {n["network-mode"] for n in nodes.values()} == {"none"}


@pytest.mark.parametrize("change", [
    {}, {"r1/local_pref/r3": 300}, {"r2/prepend/r1": 3}, {"r4/withdraw/r2": 1},
    {"r1/multipath": 2}, {"r1/bfd": 1}])
def test_policy_survives_a_round_trip_through_router_config(change):
    policy = {**I.policy, **change}
    found = {}
    for r in I.routers:
        found |= parse_policy(r, render(I, r, policy))
    assert found == full_policy(I, policy)


def test_every_neighbor_is_filtered_in_and_out():
    for r, ports in I.ports.items():
        config = render(I, r, I.policy)
        for p in ports:
            for address in (p.peer_v4, p.peer_v6):
                assert f"neighbor {address} route-map IN-{p.peer}-" in config
                assert f"neighbor {address} route-map OUT-{p.peer} out" in config
    allowed = [x for f in I.allowed() for x in f]
    assert I.routers["r4"]["leak"] not in allowed


@pytest.mark.parametrize("bad", [
    {"r9/multipath": 2}, {"r1/local_pref": 5}, {"r1/local_pref/r4": 5}, {"r1/multipath": 99},
    {"r1/bfd": True}, {"r1/prepend/r2": "1\n router bgp 1"}, {"r1/shell/r2": 1}])
def test_bad_policy_is_rejected_before_config_is_made(bad):
    assert check_policy(I, bad)
    with pytest.raises(ValueError):
        render(I, "r1", bad)


def reply(*at_ms):
    """Replies as (sequence number, time in ms)."""
    return "\n".join(f"[{1000 + t / 1000:.6f}] 64 bytes from x: icmp_seq={n} ttl=61 time=8 ms"
                     for n, t in at_ms)


def test_longest_gap_uses_timestamps_not_counts():
    assert longest_gap(reply((1, 0), (2, 10), (3, 20)), 10, 3) == pytest.approx(0, abs=0.1)
    # Two probes lost, but ping was sending every 20 ms.
    assert longest_gap(reply((1, 0), (2, 20), (5, 80)), 10, 5) == pytest.approx(50, abs=0.1)
    assert longest_gap(reply((1, 0)), 10, 5) == 40  # never recovered: lower bound
    assert longest_gap("", 10, 5) == 50


@pytest.mark.parametrize("change,exits,count", [
    ({}, {"r2"}, 1),
    ({"r1/local_pref/r3": 300}, {"r3"}, 1),
    ({"r1/local_pref/r3": 200}, {"r2", "r3"}, 1),
    ({"r1/local_pref/r3": 200, "r1/multipath": 2}, {"r2", "r3"}, 2),
    ({"r1/local_pref/r3": 200, "r4/prepend/r2": 2}, {"r3"}, 1),
    ({"r4/prepend/r2": 5}, {"r2"}, 1),  # local preference beats path length
    ({"r4/withdraw/r2": 1}, {"r3"}, 1),
    ({"r4/withdraw/r2": 1, "r4/withdraw/r3": 1}, set(), 0)])
def test_expected_exits(change, exits, count):
    assert expected_exits(I, {**I.policy, **change}, "r1") == (exits, count)
