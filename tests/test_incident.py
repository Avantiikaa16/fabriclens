import pytest

from fabriclens.incident import investigate

TCP, RED = "tcp_throughput_bps", "allreduce_p50_ms"
GUARD, CPU = "cilium/enable-wireguard", "pod/trainer/resources/limits/cpu"
BEFORE = {GUARD: "false", CPU: "8", "pod/server/image": "a"}
AFTER = {GUARD: "true", CPU: "4", "pod/server/image": "b"}


class FakeCluster:
    """Slow only when the culprit is set to its incident value."""

    def __init__(self, culprit, fail_when=None):
        self.state, self.culprit, self.fail_when = dict(AFTER), culprit, fail_when
        self.count = 0

    def setters(self, *paths):
        def make(path):
            return lambda value: self.state.__setitem__(path, value)
        return {p: make(p) for p in paths}

    def measure(self, label=""):
        self.count += 1
        if self.fail_when and self.fail_when in label:
            raise RuntimeError("benchmark crashed")
        slow = self.culprit and self.state[self.culprit] == AFTER[self.culprit]
        return {RED: [(100 if slow else 10) + self.count % 5 / 10]}


def go(fake, paths=(GUARD, CPU), degraded=100.0):
    healthy = {RED: [10 + i / 10 for i in range(7)]}
    bad = {RED: [degraded + i / 10 for i in range(7)]}
    return investigate(healthy, bad, BEFORE, AFTER, fake.setters(*paths), fake.measure, 7)


@pytest.mark.parametrize("culprit,decoy", [(GUARD, CPU), (CPU, GUARD)])
def test_finds_the_culprit_and_clears_the_decoy(culprit, decoy):
    fake = FakeCluster(culprit)
    report = go(fake)
    assert report["conclusion"]["confirmed"] == [culprit]
    assert report["conclusion"]["cleared"] == [decoy]
    assert report["changes_without_a_rule"] == ["pod/server/image"]
    assert (fake.state[GUARD], fake.state[CPU]) == ("false", "8")


def test_no_change_is_blamed_when_none_reproduces():
    conclusion = go(FakeCluster(None))["conclusion"]
    assert conclusion["confirmed"] == [] and set(conclusion["cleared"]) == {GUARD, CPU}


def test_suspects_that_cannot_be_reproduced_are_listed_as_untested():
    conclusion = go(FakeCluster(GUARD), paths=(CPU,))["conclusion"]
    assert conclusion["untested"] == [GUARD] and conclusion["confirmed"] == []


def test_nothing_is_reproduced_without_a_regression():
    fake = FakeCluster(None)
    report = go(fake, degraded=10.0)
    assert report["symptoms"] == [] and fake.count == 0


def test_change_is_reverted_when_the_benchmark_crashes():
    fake = FakeCluster(GUARD, fail_when="suspect_applied")
    with pytest.raises(RuntimeError):
        go(fake)
    assert fake.state[GUARD] == "false"


def test_changes_that_only_hurt_together_are_found():
    fake = FakeCluster(None)

    def measure(label=""):
        both = fake.state[GUARD] == "true" and fake.state[CPU] == "4"
        fake.count += 1
        return {RED: [(100 if both else 10) + fake.count % 5 / 10]}

    fake.measure = measure
    report = go(fake)
    assert report["conclusion"]["confirmed"] == []
    assert set(report["conclusion"]["confirmed_together"]) == {GUARD, CPU}
    assert (fake.state[GUARD], fake.state[CPU]) == ("false", "8")


def test_combination_is_not_run_when_one_change_explains_everything():
    assert "combination" not in go(FakeCluster(GUARD))


def test_each_control_goes_through_the_same_setter_as_the_other_legs():
    fake, calls = FakeCluster(GUARD), []
    setters = fake.setters(GUARD)
    healthy, bad = ({RED: [v + i / 10 for i in range(7)]} for v in (10, 100))

    def spy(value):
        calls.append(value)
        setters[GUARD](value)

    investigate(healthy, bad, BEFORE, AFTER, {GUARD: spy}, fake.measure, 5)
    assert calls == ["false"] + ["false", "true", "false"] * 5
