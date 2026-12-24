import pytest

from fabriclens import lab


class FakePod:
    """Tracks qdisc and watchdog state the way the real pod would."""

    def __init__(self, host_network="", fail_add=False, stuck=False):
        self.host_network, self.fail_add, self.stuck = host_network, fail_add, stuck
        self.netem = self.watchdog = False
        self.log = []

    def __call__(self, *args, timeout=30):
        text = " ".join(args)
        self.log.append(text)
        if args[0] == "get":
            return self.host_network
        if "qdisc show" in text:
            return "qdisc netem 1: root" if self.netem else "qdisc noqueue 0: root"
        if "setsid" in text:
            self.watchdog = True
        elif "qdisc add" in text:
            assert self.watchdog, "impairment applied before the watchdog was armed"
            self.netem = True
            if self.fail_add:
                raise lab.LabError("exec failed after the qdisc was added")
        elif "qdisc del" in text:
            self.netem, self.watchdog = self.stuck, False
        return ""


SPEC = lab.Impairment(delay_ms=10)


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt, SystemExit])
def test_cleanup_on_any_exit(error):
    pod = FakePod()
    with pytest.raises(error), lab.impaired(SPEC, 60, pod):
        assert pod.netem
        raise error
    assert not pod.netem and not pod.watchdog


def test_cleanup_when_apply_itself_fails():
    pod = FakePod(fail_add=True)
    with pytest.raises(lab.LabError), lab.impaired(SPEC, 60, pod):
        pass
    assert not pod.netem and not pod.watchdog


def test_failed_cleanup_is_reported():
    with pytest.raises(lab.LabError, match="still present"), lab.impaired(SPEC, 60, FakePod(stuck=True)):
        pass


def test_early_watchdog_invalidates_results():
    pod = FakePod()
    with pytest.raises(lab.LabError, match="invalid"), lab.impaired(SPEC, 60, pod):
        pod.netem = False


def test_refuses_host_network_and_overlap():
    pod = FakePod(host_network="true")
    with pytest.raises(lab.LabError, match="host network"), lab.impaired(SPEC, 60, pod):
        pass
    assert not any("tc" in line for line in pod.log)
    busy = FakePod()
    busy.netem = True
    with pytest.raises(lab.LabError, match="already active"), lab.impaired(SPEC, 60, busy):
        pass
    assert busy.netem, "someone else's impairment must be left alone"


@pytest.mark.parametrize("kw", [{}, {"loss_pct": 51}, {"delay_ms": -1}, {"jitter_ms": 5},
                                {"delay_ms": float("nan")}])
def test_invalid_impairments(kw):
    with pytest.raises(ValueError):
        lab.Impairment(**kw)


@pytest.mark.parametrize("seconds", [0, 601])
def test_duration_is_bounded(seconds):
    with pytest.raises(ValueError), lab.impaired(SPEC, seconds, FakePod()):
        pass


def test_failed_tool_leaves_metrics_absent():
    def broken(*args, timeout=30):
        raise lab.LabError("connection refused")

    result = lab.run_once("10.0.0.1", 1, broken)
    assert result["metrics"] == {} and set(result["errors"]) == {"tcp", "udp", "ping", "http"}
