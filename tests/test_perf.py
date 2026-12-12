import os
import statistics
import subprocess
import sys
import time

from conftest import ROOT

BUDGET_MS = float(os.environ.get("BRAIN_LATENCY_BUDGET_MS", "150"))


def test_cold_start_turn_latency(loaded):
    cli, _ = loaded
    env = dict(os.environ, BRAIN_DIR=str(cli.root), PYTHONDONTWRITEBYTECODE="1")
    cmd = [sys.executable, "-m", "agent_brain", "turn", "Is the truck due for an oil change?", "--peek"]
    subprocess.run(cmd, cwd=ROOT, env=env, check=True, capture_output=True)
    times = []
    for _ in range(20):
        t0 = time.perf_counter()
        r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
        times.append((time.perf_counter() - t0) * 1000)
        assert r.returncode == 0 and "RECALL:" in r.stdout
    times.sort()
    p95 = times[int(0.95 * len(times)) - 1]
    assert p95 < BUDGET_MS, "cold-start p95 %.1f ms (median %.1f)" % (p95, statistics.median(times))


def test_suite_leaves_no_temp_files_in_package():
    leftovers = [p for p in (ROOT / "agent_brain").iterdir() if ".tmp." in p.name]
    assert not leftovers
