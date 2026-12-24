"""Real PyTorch distributed communication benchmark (Gloo on CPU by default).

Measures all_reduce latency per message size plus a small DDP training step, and
prints one JSON run on rank 0. One invocation is ONE sample for the regression test.

Each iteration's time is the maximum across ranks, because a synchronous training
step finishes only when its slowest rank does.

Launch with torchrun, or set RANK, WORLD_SIZE, MASTER_ADDR and MASTER_PORT.
"""

import argparse
import json
import os
import platform
import socket
import time
from datetime import UTC, datetime, timedelta

import torch
import torch.distributed as dist
from torch.nn.parallel import DistributedDataParallel


def timed(fn, iterations: int, warmup: int) -> list[float]:
    """Milliseconds per iteration, slowest rank."""
    times = torch.zeros(iterations, dtype=torch.float64)
    for i in range(-warmup, iterations):
        dist.barrier()
        start = time.perf_counter()
        fn()
        if i >= 0:
            times[i] = (time.perf_counter() - start) * 1000
    dist.all_reduce(times, op=dist.ReduceOp.MAX)
    return times.tolist()


def quantile(values: list[float], q: float) -> float:
    return torch.quantile(torch.tensor(values, dtype=torch.float64), q).item()


def bench_allreduce(size: int, iterations: int, warmup: int) -> dict:
    rank, world = dist.get_rank(), dist.get_world_size()
    buf = torch.empty(size // 4, dtype=torch.float32)

    def step():
        buf.fill_(float(rank + 1))
        dist.all_reduce(buf)

    times = timed(step, iterations, warmup)
    expected = world * (world + 1) / 2
    if not torch.all(buf == expected):
        raise RuntimeError("all_reduce returned a wrong result")
    return {"bytes": size, "p50_ms": quantile(times, 0.5), "p99_ms": quantile(times, 0.99)}


def bench_ddp(iterations: int, warmup: int) -> dict:
    torch.manual_seed(0)
    model = DistributedDataParallel(torch.nn.Sequential(
        torch.nn.Linear(512, 1024), torch.nn.ReLU(), torch.nn.Linear(1024, 512)))
    optimizer = torch.optim.SGD(model.parameters(), lr=1e-3)
    x, y = torch.randn(16, 512), torch.randn(16, 512)

    def step():
        optimizer.zero_grad()
        torch.nn.functional.mse_loss(model(x), y).backward()
        optimizer.step()

    times = timed(step, iterations, warmup)
    return {"p50_ms": quantile(times, 0.5), "p99_ms": quantile(times, 0.99),
            "gradient_bytes": sum(p.numel() * 4 for p in model.parameters())}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sizes", type=int, nargs="+", default=[4096, 262144, 4194304])
    ap.add_argument("--iterations", type=int, default=50)
    ap.add_argument("--warmup", type=int, default=5)
    ap.add_argument("--timeout-s", type=int, default=120)
    ap.add_argument("--threads", type=int, default=1)
    args = ap.parse_args()
    if args.iterations < 1 or any(s < 4 or s % 4 for s in args.sizes):
        ap.error("iterations must be positive and sizes must be positive multiples of 4 bytes")

    torch.set_num_threads(args.threads)
    dist.init_process_group("gloo", timeout=timedelta(seconds=args.timeout_s))
    try:
        collectives = [bench_allreduce(s, args.iterations, args.warmup) for s in args.sizes]
        ddp = bench_ddp(args.iterations, args.warmup)
        hosts: list = [None] * dist.get_world_size()
        dist.all_gather_object(
            hosts, {"host": socket.gethostname(), "node": os.environ.get("NODE_NAME")})
        if dist.get_rank() == 0:
            print(json.dumps({
                "timestamp": datetime.now(UTC).isoformat(),
                "config": {"backend": "gloo", "world_size": len(hosts), "sizes": args.sizes,
                           "iterations": args.iterations, "threads": args.threads},
                "environment": {"torch": torch.__version__, "platform": platform.platform(),
                                "ranks": hosts},
                "metrics": {"allreduce_p50_ms": collectives[-1]["p50_ms"],
                            "ddp_step_p50_ms": ddp["p50_ms"]},
                "allreduce": collectives,
                "ddp": ddp,
            }), flush=True)
    finally:
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
