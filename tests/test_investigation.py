from contextlib import contextmanager

import pytest

from fabriclens.correlate import diff, rank
from fabriclens.diagnostics import Observation, diagnose
from fabriclens.investigate import Outcome, reproduce

TCP = "tcp_throughput_bps"
GOOD, BAD = [100, 101, 99, 100, 102], [60, 61, 59, 60, 62]
NOISY = [20, 200, 100, 60, 150]


class FakeLab:
    def __init__(self, legs, fail_on=None):
        self.legs, self.fail_on, self.applied = legs, fail_on, False
        self.seen = []

    @contextmanager
    def suspect(self):
        self.applied = True
        try:
            yield
        finally:
            self.applied = False

    def measure(self, leg):
        self.seen.append((leg, self.applied))
        if leg == self.fail_on:
            raise KeyboardInterrupt
        i = len(self.seen) - 1  # each round returns one value per metric
        return {m: [v[i // 3]] for m, v in self.legs[i % 3].items()}


def run(*legs, symptoms=frozenset({TCP})):
    lab = FakeLab([leg if isinstance(leg, dict) else {TCP: leg} for leg in legs])
    result = reproduce(set(symptoms), lab.measure, lab.suspect, rounds=5)
    one_round = [("control", False), ("suspect_applied", True), ("suspect_reverted", False)]
    assert lab.seen == one_round * 5
    return result.outcome


def test_steady_drift_is_not_blamed_on_a_harmless_change():
    # Every leg slows by 40% over the experiment; the change itself does nothing.
    clock = iter(range(30))

    @contextmanager
    def harmless():
        yield

    result = reproduce({TCP}, lambda leg: {TCP: [100 - 40 * next(clock) / 29]}, harmless, rounds=10)
    assert result.outcome is not Outcome.CONFIRMED
    assert result.reproduction[0].verdict.value != "regression"


def test_outcomes():
    assert run(GOOD, BAD, GOOD) is Outcome.CONFIRMED
    assert run(GOOD, GOOD, GOOD) is Outcome.NOT_REPRODUCED
    assert run(GOOD, BAD, BAD) is Outcome.NOT_RECOVERED
    assert run(GOOD, BAD, NOISY) is Outcome.INCONCLUSIVE
    assert run(GOOD, NOISY, GOOD) is Outcome.INCONCLUSIVE


def test_explaining_only_some_symptoms_is_partial():
    good, bad = {TCP: GOOD, "rtt_avg_ms": GOOD}, {TCP: BAD, "rtt_avg_ms": GOOD}
    assert run(good, bad, good, symptoms={TCP, "rtt_avg_ms"}) is Outcome.PARTIAL


def test_suspect_is_reverted_when_interrupted():
    lab = FakeLab([{TCP: GOOD}], fail_on="suspect_applied")
    with pytest.raises(KeyboardInterrupt):
        reproduce({TCP}, lab.measure, lab.suspect)
    assert lab.applied is False


def test_ranking_prefers_matching_footprint_and_keeps_unlinked_changes():
    changes = diff(
        {"cilium/enable-wireguard": "false", "deployment/x/image": "a", "same": "1"},
        {"cilium/enable-wireguard": "true", "deployment/x/image": "b", "same": "1",
         "networkpolicy/ns/p/l7": "http"})
    assert len(changes) == 3
    ranked, unlinked = rank(changes, {TCP, "rtt_avg_ms", "allreduce_p50_ms"})
    assert ranked[0].change.path == "cilium/enable-wireguard"
    assert [c.path for c in unlinked] == ["deployment/x/image"]


def obs(**kw):
    return Observation(service="api", namespace="lab", port=80, **kw)


@pytest.mark.parametrize("observation,rule", [
    (obs(service_exists=False, dns_status="NXDOMAIN"), "service-missing"),
    (obs(service_exists=True, dns_status="SERVFAIL"), "dns-failure"),
    (obs(service_ports=(8080,)), "wrong-service-port"),
    (obs(service_ports=(8080,), tcp_connect="timeout", hubble_drop_reasons=("POLICY_DENIED",)),
     "wrong-service-port"),
    (obs(ready_endpoints=0, pods_matching_selector=0), "selector-mismatch"),
    (obs(ready_endpoints=0, pods_matching_selector=2), "backends-not-ready"),
    (obs(target_port=80, pod_listening_ports=(8080,)), "wrong-target-port"),
    (obs(tcp_connect="timeout", hubble_drop_reasons=("POLICY_DENIED",)), "policy-denied"),
    (obs(tcp_connect="timeout"), "unexplained-timeout"),
])
def test_each_rule(observation, rule):
    assert [i.rule for i in diagnose(observation)] == [rule]


def test_nothing_observed_yields_no_claims():
    assert diagnose(obs()) == []


def test_unobserved_inputs_become_limitations():
    incident = diagnose(obs(tcp_connect="timeout"))[0]
    assert "hubble_drop_reasons was not observed" in incident.limitations


RED = "allreduce_p50_ms"
WOBBLY = [4.4, 6.3, 2.9, 7.1, 3.3, 4.9, 8.4]


@pytest.mark.parametrize("reverted,expected", [
    ([7.2, 3.4, 5.9, 4.1, 6.2, 5.3, 5.1], Outcome.CONFIRMED),  # 1% of the slowdown may remain
    ([5, 6, 60, 80, 3, 90, 4], Outcome.INCONCLUSIVE)])
def test_recovery_from_a_large_effect_on_a_noisy_host(reverted, expected):
    lab = FakeLab([{RED: WOBBLY}, {RED: [170, 127, 225, 190, 253, 201, 193]}, {RED: reverted}])
    result = reproduce({RED}, lab.measure, lab.suspect, rounds=7)
    assert result.outcome is expected
    assert ("can remain" in result.explanation) == (expected is Outcome.CONFIRMED)


def test_noise_far_smaller_than_the_incident_clears_a_suspect():
    lab = FakeLab([{RED: WOBBLY}, {RED: WOBBLY[::-1]}, {RED: WOBBLY}])
    unsure = reproduce({RED}, lab.measure, lab.suspect, rounds=7)
    assert unsure.outcome is Outcome.INCONCLUSIVE
    lab.seen.clear()
    cleared = reproduce({RED}, lab.measure, lab.suspect, rounds=7, incident_shift={RED: 35.0})
    assert cleared.outcome is Outcome.NOT_REPRODUCED
