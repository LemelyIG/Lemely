"""Exercise the watchdog through its normal CLI with a deterministic clock."""

# Allowlisted local CLI fixtures executed without a shell.
# ruff: noqa: S603, S607

import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent/recovery"
# Run the real __main__ entry point, replacing only the wall clock in the child.
RUNNER = (
    "import runpy,sys,time; now=float(sys.argv.pop(1)); sys.argv.pop(0); "
    "time.time=lambda: now; runpy.run_path(sys.argv[0], run_name='__main__')"
)


@pytest.fixture
def watchdog(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    directory = tmp_path / ".superpowers/sdd/example"
    directory.mkdir(parents=True)
    (directory / "STATE.md").write_text("Example initiative\n")
    env = os.environ.copy()
    env.pop("LEMELY_AGENT_INITIATIVE", None)

    def invoke(now, *args):
        result = subprocess.run(
            [sys.executable, "-c", RUNNER, str(now), str(SCRIPT), "--initiative", "example", *args],
            cwd=tmp_path,
            env=env,
            text=True,
            capture_output=True,
            timeout=5,
            check=True,
        )
        assert result.stderr == ""
        return result.stdout

    return invoke, directory / "lanes.sqlite3"


def test_watchdog_cli_concurrent_lanes_and_terminal_exit(watchdog):
    invoke, database = watchdog
    with ThreadPoolExecutor(max_workers=3) as pool:
        outputs = list(
            pool.map(lambda name: invoke(100, "lane", name, "progress"), ("alpha", "beta", "gamma"))
        )
    assert outputs == ["", "", ""]
    assert invoke(999, "lane", "alpha", "idle", "quiet") == ""
    assert invoke(999, "watch") == ""
    assert invoke(1000, "watch") == (
        "nudge alpha attempt=1\nnudge beta attempt=1\nnudge gamma attempt=1\n"
    )
    assert invoke(1001, "watch") == ""
    assert invoke(1002, "lane", "beta", "progress") == ""
    assert invoke(1003, "lane", "gamma", "done", "Finished") == "gamma done\nFinished\n"
    assert invoke(1004, "lane", "gamma", "done", "Duplicate") == ""
    assert invoke(1899, "watch") == ""
    assert invoke(1900, "watch") == "replace alpha attempt=2\n"
    assert invoke(1902, "watch") == "nudge beta attempt=1\n"
    # The replacement gets its own stall clock from the replace event.
    assert invoke(2799, "watch") == ""
    assert invoke(2800, "watch") == "nudge alpha attempt=2\n"
    assert invoke(2802, "watch") == "replace beta attempt=2\n"
    assert invoke(3700, "watch") == "replace alpha attempt=3\n"
    with sqlite3.connect(database) as store:
        assert store.execute(
            "SELECT name, terminal, attempt FROM lane ORDER BY name"
        ).fetchall() == [
            ("alpha", None, 3),
            ("beta", None, 2),
            ("gamma", "done", 1),
        ]
    # Superseded attempts cannot close the lane.
    assert invoke(3701, "lane", "alpha", "blocked", "Stale") == ""
    assert invoke(3701, "lane", "beta", "done", "Stale", "--attempt", "1") == ""
    assert invoke(3701, "lane", "alpha", "blocked", "Blocked", "--attempt", "3") == (
        "alpha blocked\nBlocked\n"
    )
    assert invoke(3702, "lane", "beta", "done", "Done", "--attempt", "2") == "beta done\nDone\n"
    assert invoke(3703, "watch", "--wait") == ""
