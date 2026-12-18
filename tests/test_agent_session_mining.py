# Synthetic fixtures only; no real transcripts.

import json
import sqlite3
import sys
from datetime import UTC, datetime
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/agent/session-mining"
NOW = datetime.now(UTC)
TS = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
MS = int(NOW.timestamp() * 1000)
RULE = "Never merge without asking me first."


@pytest.fixture
def mining():
    loader = SourceFileLoader("session_mining", str(SCRIPT))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in rows) + "\nnot json\n")


def claude_rows(prompt: str, err: str) -> list[dict]:
    return [
        {"type": "user", "timestamp": TS, "message": {"content": prompt}},
        {
            "type": "assistant",
            "timestamp": TS,
            "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash"}]},
        },
        {
            "type": "user",
            "timestamp": TS,
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": err}
                ]
            },
        },
        {
            "type": "user",
            "timestamp": TS,
            "message": {"content": "<system-reminder>x</system-reminder>"},
        },
    ]


@pytest.fixture
def home(tmp_path):
    proj = tmp_path / ".claude/projects/-home-sico-Code-Lemely"
    other = tmp_path / ".claude/projects/-home-sico-Code-Other"
    write_jsonl(proj / "a.jsonl", claude_rows(RULE, "exit 2 at /tmp/x1/file 123"))
    write_jsonl(proj / "b.jsonl", claude_rows(RULE, "exit 2 at /tmp/y9/file 456"))
    write_jsonl(other / "c.jsonl", claude_rows(RULE, "other"))
    write_jsonl(proj / "a/subagents/s.jsonl", claude_rows("brief text here please", "boom"))

    meta = {"timestamp": TS, "type": "session_meta", "payload": {"cwd": "/home/sico/Code/Lemely"}}
    msg = {
        "timestamp": TS,
        "type": "event_msg",
        "payload": {"type": "user_message", "message": RULE},
    }
    call = {
        "timestamp": TS,
        "type": "response_item",
        "payload": {"type": "function_call", "call_id": "c", "name": "shell"},
    }
    res = {
        "timestamp": TS,
        "type": "response_item",
        "payload": {
            "type": "function_call_output",
            "call_id": "c",
            "output": "Process exited with code 1",
        },
    }
    write_jsonl(tmp_path / ".codex/sessions/2026/12/01/r.jsonl", [meta, msg, call, res])
    elsewhere = {
        "timestamp": TS,
        "type": "session_meta",
        "payload": {"cwd": "/home/sico/Code/EasyMill"},
    }
    write_jsonl(tmp_path / ".codex/sessions/2026/12/01/o.jsonl", [elsewhere, msg])
    # Codex worktree checkouts live outside Code/Lemely
    wt = {
        "timestamp": TS,
        "type": "session_meta",
        "payload": {"cwd": "/home/sico/.codex/worktrees/3bae/Lemely"},
    }
    write_jsonl(tmp_path / ".codex/sessions/2026/12/01/w.jsonl", [wt, msg])

    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.executescript(
        "create table project(id text, worktree text);"
        "create table session(id text, project_id text, parent_id text, directory text,"
        " time_created int, time_updated int);"
        "create table message(id text, session_id text, data text);"
        "create table part(id text, message_id text, session_id text, time_created int, data text);"
    )
    con.execute("insert into project values('p','/home/sico/Code/Lemely')")
    con.execute("insert into project values('q','/home/sico/Code/Other')")
    con.execute(
        "insert into session values('s1','p',null,'/home/sico/.local/share/opencode/wt/x',?,?)",
        (MS, MS),
    )
    con.execute("insert into session values('s2','q',null,'/home/sico/Code/Other',?,?)", (MS, MS))
    con.execute("insert into message values('m1','s1',?)", (json.dumps({"role": "user"}),))
    parts = [
        ("p1", "m1", {"type": "text", "text": RULE}),
        (
            "p2",
            "m1",
            {"type": "tool", "tool": "bash", "state": {"status": "error", "error": "denied"}},
        ),
    ]
    for pid, mid, data in parts:
        con.execute("insert into part values(?,?,'s1',?,?)", (pid, mid, MS, json.dumps(data)))
    # current OpenCode schema; the Lemely session sits in a worktree outside Code/Lemely
    con.executescript(
        "create table session_v2(id text, project_id text, parent_id text, directory text,"
        " time_created int, time_updated int);"
        "create table session_message(id text, session_id text, type text, seq int,"
        " time_created int, data text);"
    )
    wt_dir = "/home/sico/.local/share/opencode/worktree/p/wt"
    con.execute("insert into session_v2 values('v1','p',null,?,?,?)", (wt_dir, MS, MS))
    con.execute(
        "insert into session_v2 values('v2','q',null,'/home/sico/Code/Other',?,?)", (MS, MS)
    )
    err = {"state": {"status": "error", "error": {"message": "BLOCKED: secrets"}}, "name": "shell"}
    msgs = [
        ("u1", "v1", "user", 1, {"text": RULE}),
        ("a1", "v1", "assistant", 2, {"content": [err]}),
        ("u2", "v2", "user", 1, {"text": RULE}),
    ]
    for mid, sid, typ, seq, data in msgs:
        con.execute(
            "insert into session_message values(?,?,?,?,?,?)",
            (mid, sid, typ, seq, MS, json.dumps(data)),
        )
    con.commit()
    con.close()

    logs = tmp_path / ".gemini/antigravity/brain/abc/.system_generated/logs"
    write_jsonl(
        logs / "transcript.jsonl",
        [
            {
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": TS,
                "content": f"<USER_REQUEST>\n{RULE}\n</USER_REQUEST>",
            },
            {
                "source": "MODEL",
                "type": "VIEW_FILE",
                "created_at": TS,
                "content": "file:///home/sico/Code/Lemely/x",
            },
            {
                "source": "MODEL",
                "type": "GENERIC",
                "status": "ERROR",
                "created_at": TS,
                "error": "permission check failed",
            },
        ],
    )
    return tmp_path


def run(mining, home, *extra):
    out = home / "out/report.md"
    assert mining.main(["--home", str(home), "--out", str(out), *extra]) == 0
    return out.read_text()


def test_report_counts_clusters_and_filters(mining, home):
    report = run(mining, home)
    rows = {
        line.split("|")[1].strip(): line
        for line in report.splitlines()
        if line.startswith("| ") and "---" not in line
    }
    assert "| 2 | 1 |" in rows["claude"]  # two main sessions, one subagent; other project excluded
    assert "| 2 | 0 |" in rows["codex"]  # EasyMill filtered; worktree cwd kept
    assert "| 2 | 0 |" in rows["opencode"]  # legacy + v2 worktree session; other project filtered
    assert "`shell: blocked secrets`" in report
    assert "| 1 | 0 |" in rows["antigravity"]
    assert "2x (2 sessions) `Bash: exit N at PATH N`" in report  # paths/numbers normalised
    assert "## Promotion candidates" in report
    promo = report.split("## Promotion candidates")[1]
    assert RULE in promo and "7x" in promo  # claude x2, codex x2, opencode x2, antigravity
    assert "brief text here please" not in promo  # subagent prompts ignored
    assert "system-reminder" not in report


def test_below_min_count_not_promoted(mining, home):
    report = run(mining, home, "--tools", "codex", "--min-count", "3")
    assert RULE not in report.split("## Promotion candidates")[1]


def test_missing_stores_tolerated_and_since(mining, tmp_path):
    out = tmp_path / "r.md"
    assert mining.main(["--home", str(tmp_path), "--out", str(out), "--since", "2020-01-01"]) == 0
    assert "none in window" in out.read_text()


def test_sqlite_is_opened_read_only(mining, home):
    db = home / ".local/share/opencode/opencode.db"
    before = db.read_bytes()
    mining.collect_opencode(home, datetime(2020, 1, 1, tzinfo=UTC))
    assert db.read_bytes() == before
    with pytest.raises(sqlite3.OperationalError):
        mining._ro_connect(db).execute("create table t(x)")
