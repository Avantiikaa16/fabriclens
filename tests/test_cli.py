import json

import pytest

from fabriclens.cli import main

GOOD, BAD = [100, 101, 99, 100, 102], [60, 61, 59, 60, 62]


def write(path, values, config=None):
    runs = [{"metrics": {"tcp_throughput_bps": v}} for v in values]
    path.write_text(json.dumps({"config": config or {}, "runs": runs}))
    return str(path)


@pytest.mark.parametrize("cand,code", [(GOOD, 0), (BAD, 1), ([20, 200, 100, 60, 150], 2),
                                       (GOOD[:3], 2), ([], 3)])
def test_exit_codes(tmp_path, cand, code):
    args = ["gate", write(tmp_path / "a", GOOD), write(tmp_path / "b", cand)]
    assert main(args) == code


def test_different_configs_are_refused(tmp_path):
    a, b = write(tmp_path / "a", GOOD, {"mtu": 1500}), write(tmp_path / "b", GOOD, {"mtu": 9000})
    assert main(["gate", a, b]) == 3


def test_malformed_file(tmp_path):
    (tmp_path / "x").write_text("[]")
    assert main(["gate", str(tmp_path / "x"), str(tmp_path / "x")]) == 3
