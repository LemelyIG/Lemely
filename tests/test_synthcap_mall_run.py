"""B10 harness: no network in fake mode, Haiku-and-magpie only, no key or Gemini path, step stops.

Free: no network, no model call, no database. The live-mode tests drive ``run_smoke.main`` with
the fake reader standing in for the magpie gateway (it answers from the truth file), so the
durable ledger, the guard and the stops all run for real; nothing is sent anywhere.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import pymupdf
import pytest
from pydantic import BaseModel

from lemely.runtime.errors import CostCeilingError
from scripts.synthcap.mall import guard as guard_module
from scripts.synthcap.mall import run_smoke, score
from scripts.synthcap.mall.fake_reader import FakeReader
from scripts.synthcap.mall.guard import (
    GATEWAY_DUMMY_KEY,
    GATEWAY_URL,
    GATEWAY_WIRE_MODEL,
    GuardedAnthropic,
    SpendGuard,
    build_gateway_client,
)
from scripts.synthcap.mall.spend_ledger import ALLOWED_MODEL, LEDGER_PATH, DurableLedger
from tests.test_anthropic_adapter import _FakeAnthropic, _message

STEM = "0625_s23_22"
REPO = Path(__file__).resolve().parents[1]


def _row(chosen: list[str], key: str, q: int, status: str = "single") -> dict[str, Any]:
    return {
        "paper_id": STEM,
        "question_id": str(q),
        "key": key,
        "chosen": chosen,
        "status": status,
        "style": "circle_letter",
        "pen": "pencil",
        "profile": "typical",
        "channel": "native",
        "rotation_deg": 0.0,
        "blur_px": 0.0,
        "noise_sigma": 0.0,
        "page": 2 + q // 30,
    }


def _paper(tmp_path: Path) -> tuple[Path, list[dict[str, Any]]]:
    """A three-page PDF and truth rows for every question of the real scheme."""
    scheme = run_smoke.load_scheme(STEM)
    keys = {q.id: q.mcq_answer.value for q in scheme.all_questions_flat() if q.mcq_answer}
    assert len(keys) == 40
    data = tmp_path / "data"
    data.mkdir()
    doc = pymupdf.open()
    for n in range(3):
        doc.new_page(width=595, height=842).insert_text((72, 100), f"page {n + 1}")
    doc.save(str(data / f"{STEM}.pdf"))
    rows = []
    for number in range(1, 41):
        key = keys[str(number)]
        blank, double = number % 10 == 0, number == 5
        shifted = "ABCD"[("ABCD".index(key) + 1) % 4]
        chosen = [] if blank else ["A", "B"] if double else [key if number % 3 else shifted]
        status = "blank" if blank else "double" if double else "single"
        rows.append(_row(chosen, key, number, status))
    (data / "truth.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )
    return data, rows


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text("utf-8").splitlines() if x]


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


# --------------------------------------------------------------------------------------
# Fake mode: no network, no ledger
# --------------------------------------------------------------------------------------


class _NetworkTripwire:
    """Every way into the network raises; ``calls`` says whether anything even tried."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        for name in ("create_connection", "getaddrinfo", "gethostbyname"):
            monkeypatch.setattr(socket, name, self._trip(name))
        for name in ("connect", "connect_ex", "sendto"):
            monkeypatch.setattr(socket.socket, name, self._trip(f"socket.{name}"))

    def _trip(self, name: str) -> Any:
        def trip(*_: object, **__: object) -> None:
            self.calls.append(name)
            raise AssertionError(f"network call attempted: {name}")

        return trip


def test_the_network_tripwire_fires(monkeypatch: pytest.MonkeyPatch) -> None:
    tripwire = _NetworkTripwire(monkeypatch)
    with pytest.raises(AssertionError, match="network call"):
        socket.create_connection(("127.0.0.1", 9))
    with pytest.raises(AssertionError, match="network call"):
        socket.socket().connect(("127.0.0.1", 9))
    assert tripwire.calls == ["create_connection", "socket.connect"]


def test_fake_mode_makes_no_network_call_and_leaves_every_ledger_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, rows = _paper(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    monkeypatch.setattr(run_smoke, "LIVE_LEDGER", ledger)
    real_before = _sha(LEDGER_PATH)
    tripwire = _NetworkTripwire(monkeypatch)
    out = tmp_path / "out"
    argv = ["run", "--mode", "fake", "--data", str(data), "--out", str(out), "--only", STEM]
    assert run_smoke.main([*argv, "--noise-wrong", "7", "--noise-drop", "11"]) == 0
    assert tripwire.calls == []  # not one socket, DNS or connect call
    assert not ledger.exists()  # a fake run opens no durable ledger at all
    assert _sha(LEDGER_PATH) == real_before  # the real ledger is byte-for-byte as it was
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    assert meta["gateway_url"] is None and meta["program_ledger"] is None
    assert meta["guard_attempts"] == 3 and meta["guard_refusals"] == []
    assert set(meta["models"].values()) == {ALLOWED_MODEL}
    results = _jsonl(out / "results.jsonl")
    assert len(results) == 2 * len(rows)  # both paths scored every question


def test_the_label_path_scores_a_noise_free_reader_all_correct(tmp_path: Path) -> None:
    data, rows = _paper(tmp_path)
    out = tmp_path / "out"
    argv = ["run", "--mode", "fake", "--data", str(data), "--out", str(out), "--only", STEM]
    assert run_smoke.main(argv) == 0
    label = [r for r in _jsonl(out / "results.jsonl") if r["path"] == "label"]
    assert len(label) == len(rows) and {r["outcome"] for r in label} == {"correct"}


def test_the_fake_mode_flag_for_a_live_stop_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _ = _paper(tmp_path)
    argv = ["run", "--mode", "fake", "--data", str(data), "--out", str(tmp_path / "out")]
    assert run_smoke.main([*argv, "--confirm-step", "S1"]) == 2
    assert "fake run has none" in capsys.readouterr().err


# --------------------------------------------------------------------------------------
# Live mode refuses to start outside the approved envelope
# --------------------------------------------------------------------------------------


@pytest.fixture
def live_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway ledger standing in for the real one, and this checkout accepted as lemely's."""
    ledger = tmp_path / "ledger.jsonl"
    monkeypatch.setattr(run_smoke, "LIVE_LEDGER", ledger)
    monkeypatch.setattr(run_smoke, "lemely_is_this_checkout", lambda: None)
    return ledger


@pytest.mark.parametrize(
    "extra",
    [
        [],  # no spend confirmation
        ["--confirm-live-spend", "14.99"],
        ["--confirm-live-spend", "40"],  # the M-ALL cap is not this run's
        ["--confirm-live-spend", "15", "--gateway-url", "http://127.0.0.1:9999"],
        ["--confirm-live-spend", "15", "--gateway-url", "https://api.anthropic.com"],
        ["--confirm-live-spend", "15", "--model", "claude-sonnet-5-5"],
        ["--confirm-live-spend", "15", "--model", "gemini-3.8-flash"],
        ["--confirm-live-spend", "15", "--program-cap-usd", "15.01"],
        ["--confirm-live-spend", "15", "--program-ledger", "other-ledger.jsonl"],
        ["--confirm-live-spend", "15", "--confirm-step", "S1"],  # nothing halted yet
    ],
)
def test_a_live_run_refuses_to_start_outside_the_approved_envelope(
    extra: list[str], tmp_path: Path, live_env: Path
) -> None:
    data, _ = _paper(tmp_path)
    out = tmp_path / "out"
    argv = ["run", "--mode", "live", "--data", str(data), "--out", str(out), *extra]
    assert run_smoke.main(argv) == 2
    assert not (out / "runs.jsonl").exists()  # no paper was read, nothing was sent
    if live_env.exists():  # at most the ledger's own first line was written
        assert [e["kind"] for e in _jsonl(live_env)] == ["init"]


def test_a_live_run_never_reuses_an_output_dir(
    tmp_path: Path, live_env: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "runs.jsonl").write_text("")
    argv = ["run", "--mode", "live", "--confirm-live-spend", "15", "--data", str(tmp_path)]
    assert run_smoke.main([*argv, "--out", str(out)]) == 2
    assert "is not empty" in capsys.readouterr().err
    assert not live_env.exists()


def test_a_live_run_refuses_lemely_from_another_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_smoke.lemely_is_this_checkout() is None  # the tests run on this checkout
    monkeypatch.setattr(run_smoke, "REPO", tmp_path)  # pretend the checkout is elsewhere
    assert "not from" in str(run_smoke.lemely_is_this_checkout())


# --------------------------------------------------------------------------------------
# Live mode halts at each stop (fake reader behind the gateway checks; nothing is sent)
# --------------------------------------------------------------------------------------


class _Gateway:
    """The magpie gateway as the guard sees it (right URL, no retries), answered by the fake."""

    base_url = GATEWAY_URL
    max_retries = 0

    def __init__(self, reader: FakeReader) -> None:
        self.messages = reader.messages
        self.files = reader.files


def _run_live(data: Path, out: Path, *extra: str, resume: bool = False) -> int:
    argv = ["run", "--mode", "live", "--confirm-live-spend", "15", "--data", str(data)]
    argv += ["--out", str(out), "--only", STEM, *extra]
    if resume:
        argv += ["--resume", "--retry-failed"]
    return run_smoke.main(argv)


def test_a_live_run_halts_at_each_stop_and_needs_a_fresh_flag_to_go_on(
    tmp_path: Path,
    live_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data, rows = _paper(tmp_path)
    reader = FakeReader(score.load_truth(data / "truth.jsonl"))
    reader.current_paper = STEM
    monkeypatch.setattr(guard_module, "build_gateway_client", lambda *_a, **_k: _Gateway(reader))
    out = tmp_path / "out"
    # Half a dollar already settled on the ledger, as if an earlier part of the programme ran.
    ledger = DurableLedger(live_env, 15.0)
    ledger.init()
    ledger.settle(ledger.reserve(ALLOWED_MODEL, 0.5, tag="earlier"), 0.5)
    stop_one, stop_two = 0.5, 0.5 + 1e-7

    # S1 is already reached by settled spend: the run halts before anything is sent.
    monkeypatch.setattr(run_smoke, "LIVE_STOPS", (("S1", stop_one), ("S2", stop_two), ("S3", 8.0)))
    assert _run_live(data, out) == 0
    err = capsys.readouterr().err
    assert "HALTED at S1" in err and "--confirm-step S1" in err
    meta = json.loads((out / "meta.json").read_text("utf-8"))
    assert meta["stopped"] == "halted at step stop S1" and meta["guard_attempts"] == 0
    assert reader.requests == []  # nothing reached the gateway
    hold = meta["guard_refusals"][0]["estimate_usd"] * guard_module.UPSTREAM_ATTEMPT_FACTOR
    runs = _jsonl(out / "runs.jsonl")
    assert runs[0]["error"].startswith("CostCeilingError") and "not_run" in runs[1]
    assert ledger.status()["halted"] == ["S1"] and ledger.status()["requests"] == 1

    # Started again with no flag: refused, the same halt. Another stop's flag does not help.
    assert _run_live(data, out, resume=True) == 2
    assert "halted at S1" in capsys.readouterr().err
    assert _run_live(data, out, "--confirm-step", "S2", resume=True) == 2
    assert "S2 cannot be confirmed before S1" in capsys.readouterr().err
    assert ledger.status()["confirmed"] == [] and reader.requests == []

    # S1 confirmed: S2 is a hair above S1, so the run sends the request in front of it, whose
    # charge takes settled spend past S2, and halts at S2 before it sends another.
    assert _run_live(data, out, "--confirm-step", "S1", resume=True) == 0
    assert "HALTED at S2" in capsys.readouterr().err
    assert ledger.status()["halted"] == ["S1", "S2"] and ledger.status()["confirmed"] == ["S1"]
    sent_at_halt = len(reader.requests)
    assert sent_at_halt >= 1
    over = ledger.status()["settled_usd"] - stop_two
    assert 0 < over < hold  # overshoot: the requests in flight when it crossed, never a hold more

    # S1's flag again lifts nothing; S2 is confirmed with its own flag and the run completes.
    assert _run_live(data, out, "--confirm-step", "S1", resume=True) == 2
    assert len(reader.requests) == sent_at_halt
    assert _run_live(data, out, "--confirm-step", "S2", resume=True) == 0
    final = json.loads((out / "meta.json").read_text("utf-8"))
    assert final["stopped"] is None
    assert [r["confirm_step"] for r in final["resumes"]] == ["S1", "S2"]  # each part that ran
    assert ledger.status()["confirmed"] == ["S1", "S2"] and ledger.status()["held_requests"] == 0
    assert len(reader.requests) > sent_at_halt
    assert 0.5 < ledger.committed_usd() < 0.5 + hold  # only the priced replies join the half dollar
    # Every request that reached the gateway named Haiku, in the provider-pinned wire form.
    assert reader.requests and {model for model, _, _ in reader.requests} == {GATEWAY_WIRE_MODEL}
    latest = run_smoke.latest_attempt_rows(_jsonl(out / "results.jsonl"))
    assert len(latest) == 2 * len(rows)  # every question of both paths, once
    assert {r["outcome"] for r in latest if r["path"] == "legacy"} == {"correct"}


# --------------------------------------------------------------------------------------
# Haiku via the loopback gateway only; no key; no Gemini
# --------------------------------------------------------------------------------------


def _guarded(tmp_path: Path, inner: Any, *, offline: bool = True) -> GuardedAnthropic:
    from lemely.io.cost_ledger import CostLedger

    ledger = DurableLedger(tmp_path / "l.jsonl")
    ledger.init()
    guard = SpendGuard(
        ledger=CostLedger(tmp_path / "copy.json"),
        ceiling_usd=1_000.0,
        start_usd=0.0,
        durable=ledger,
    )
    return GuardedAnthropic(inner, guard, offline=offline)


@pytest.mark.parametrize(
    "model", ["claude-sonnet-5-5", "gemini-3.8-flash", "claude/claude-haiku-5-5", ""]
)
def test_a_request_for_any_model_but_haiku_is_refused_and_sends_nothing(
    tmp_path: Path, model: str
) -> None:
    fake = _FakeAnthropic(_message("{}"))
    client = _guarded(tmp_path, fake)
    kw = {"max_tokens": 10, "messages": [{"role": "user", "content": "hi"}], "model": model}
    with pytest.raises(CostCeilingError, match="model not allowed"):
        client.messages.create(**kw)
    with pytest.raises(CostCeilingError, match="model not allowed"):
        client.messages.stream(**kw)
    assert fake.messages.calls == []
    assert [e["kind"] for e in _jsonl(tmp_path / "l.jsonl")] == ["init"]  # nothing was reserved


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.anthropic.com",
        "http://127.0.0.1:3426",
        "http://localhost:3425",
        "http://10.0.0.1:3425",
    ],
)
def test_a_client_pointed_anywhere_but_the_loopback_gateway_is_refused(
    tmp_path: Path, base_url: str
) -> None:
    inner = SimpleNamespace(base_url=base_url, max_retries=0, messages=None, files=None)
    with pytest.raises(ValueError, match=r"only http://127\.0\.0\.1:3425"):
        _guarded(tmp_path, inner, offline=False)


def test_the_gateway_client_ignores_every_key_and_url_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.setenv(name, "sk-must-never-be-used")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://evil.example")
    monkeypatch.setenv("HTTPS_PROXY", "http://evil.example:3128")
    client = build_gateway_client()
    assert str(client.base_url).rstrip("/") == GATEWAY_URL
    assert client.api_key == GATEWAY_DUMMY_KEY and client.max_retries == 0
    assert isinstance(client, anthropic.Anthropic)


def test_every_model_the_run_can_name_is_haiku(tmp_path: Path) -> None:
    """Walks the built settings, so a model field added later fails here until it is pinned."""
    settings = run_smoke.build_settings(tmp_path, 15.0, live=True)
    found: dict[str, str] = {}

    def walk(obj: BaseModel, path: str) -> None:
        for name in type(obj).model_fields:
            value = getattr(obj, name)
            where = f"{path}.{name}" if path else name
            if isinstance(value, BaseModel):
                walk(value, where)
            elif isinstance(value, str) and (name == "model" or name.endswith("_model")):
                found[where] = value

    walk(settings, "")
    assert len(found) >= 15  # gemini.* (12) and binding.* (3) really were reached
    assert {k: v for k, v in found.items() if v != ALLOWED_MODEL} == {}
    assert settings.gemini.claude_files_api is False  # no Files API: the guard refuses it


def test_the_gemini_client_slot_raises_on_any_use() -> None:
    with pytest.raises(AssertionError, match="Gemini client"):
        run_smoke._NoGemini().models  # noqa: B018


def test_scrub_ambient_credentials_drops_keys_tokens_and_base_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secrets = {
        "ANTHROPIC_API_KEY": "a",
        "GEMINI_API_KEY": "b",
        "OPENAI_API_KEY": "c",
        "ANTHROPIC_AUTH_TOKEN": "d",
        "ANTHROPIC_BASE_URL": "e",
        "GOOGLE_APPLICATION_CREDENTIALS": "f",
    }
    # A private environment: the test's real one (the lane's database URL, any key) is not touched.
    monkeypatch.setattr(os, "environ", {**secrets, "LEMELY_KEEP_ME": "x"})
    dropped = run_smoke.scrub_ambient_credentials()
    assert set(secrets) <= set(dropped)
    assert dict(os.environ) == {"LEMELY_KEEP_ME": "x"}


# --------------------------------------------------------------------------------------
# Source scan: no key read, no Gemini path, in anything synthcap ships
# --------------------------------------------------------------------------------------

FORBIDDEN_IMPORT_ROOTS = {"google", "genai", "openai", "vertexai", "mistralai", "cohere"}
FORBIDDEN_STRINGS = re.compile(
    r"ANTHROPIC_API_KEY|ANTHROPIC_AUTH_TOKEN|ANTHROPIC_BASE_URL|GEMINI_API_KEY|GOOGLE_API_KEY"
    r"|GOOGLE_APPLICATION_CREDENTIALS|CLAUDE_CODE_OAUTH_TOKEN|gemini-\d"
)
#: The names production gives its provider router and extractor (the router sends Claude calls
#: too); this is every identifier with "gemini" in it that the harness may use, and why.
GEMINI_IDENTIFIERS = {
    "GeminiClient",  # production's provider router, subclassed by SmokeGuardClient
    "GeminiAnswerExtractor",  # the extraction stage the harness measures
    "HAIKU_ONLY_GEMINI_FIELDS",  # every Gemini model setting, overwritten with Haiku
    "_NoGemini",  # the Gemini SDK client slot: raises on any use
    "gemini",  # the settings group name, and ``lemely.io.gemini``
    "gemini_spend",  # the ledger COPY's file name inside --out
}
ALLOWED_GEMINI_IMPORTS = {
    "lemely.io.gemini": {"GeminiClient", "process_call_records", "record_calls"},
    "lemely.io.answer_extraction": {"GeminiAnswerExtractor"},
}
ENV_ALLOWED_IN = {("run_smoke.py", "scrub_ambient_credentials")}


def scan_source(text: str, filename: str = "x.py", *, harness: bool = True) -> list[str]:
    """Findings in one module: a key or Gemini path it could read or reach (empty is clean)."""
    tree = ast.parse(text)
    docstrings: set[int] = set()
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    findings: list[str] = []

    def where(node: ast.AST) -> str:
        return f"{filename}:{getattr(node, 'lineno', 0)}"

    def inside(node: ast.AST) -> str | None:
        cur = parents.get(id(node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return cur.name
            cur = parents.get(id(cur))
        return None

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                    findings.append(f"{where(node)} imports {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.split(".")[0] in FORBIDDEN_IMPORT_ROOTS:
                findings.append(f"{where(node)} imports from {module}")
            if "gemini" in module.lower():
                names = {a.name for a in node.names}
                if not names <= ALLOWED_GEMINI_IMPORTS.get(module, set()):
                    findings.append(f"{where(node)} imports {sorted(names)} from {module}")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and FORBIDDEN_STRINGS.search(node.value)
        ):
            findings.append(f"{where(node)} names a key or a Gemini model: {node.value[:40]!r}")
        elif harness and isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}:
            if (Path(filename).name, inside(node)) not in ENV_ALLOWED_IN:
                findings.append(f"{where(node)} reads the environment ({node.attr})")
        elif harness and isinstance(node, ast.Name) and node.id in {"environ", "getenv"}:
            findings.append(f"{where(node)} reads the environment ({node.id})")
        name = (
            node.id
            if isinstance(node, ast.Name)
            else node.attr
            if isinstance(node, ast.Attribute)
            else node.name
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))
            else node.arg
            if isinstance(node, ast.arg)
            else None
        )
        if name and "gemini" in name.lower() and name not in GEMINI_IDENTIFIERS:
            findings.append(f"{where(node)} uses the Gemini-named identifier {name}")
    return findings


def _harness_files() -> list[Path]:
    root = REPO / "scripts" / "synthcap"
    return sorted([*(root / "mall").glob("*.py"), root / "to_mall.py"])


def _all_shipped_files() -> list[Path]:
    return sorted(
        p for p in (REPO / "scripts" / "synthcap").rglob("*.py") if "__pycache__" not in p.parts
    )


def test_no_code_path_reads_a_key_or_reaches_a_gemini_module() -> None:
    files = _harness_files()
    assert len(files) >= 8  # the scan really covered the harness
    findings = []
    for path in files:
        findings += scan_source(path.read_text(encoding="utf-8"), str(path.relative_to(REPO)))
    assert findings == []


def test_nothing_synthcap_ships_names_a_key_or_imports_a_gemini_sdk() -> None:
    findings = []
    for path in _all_shipped_files():
        findings += scan_source(
            path.read_text(encoding="utf-8"), str(path.relative_to(REPO)), harness=False
        )
    assert findings == []


@pytest.mark.parametrize(
    "snippet",
    [
        "import os\nkey = os.environ['ANTHROPIC_API_KEY']\n",
        "import os\nkey = os.getenv('GEMINI_API_KEY')\n",
        "from os import environ\nkey = environ['HOME']\n",
        "from google import genai\n",
        "import google.generativeai as g\n",
        "from lemely.io.llm.gemini_provider import GeminiProvider\n",
        "from lemely.io.gemini import GeminiClient, GeminiOther\n",
        "model = 'gemini-3.8-flash'\n",
        "client = GeminiProvider()\n",
        "def f():\n    return {'k': 'ANTHROPIC_API_KEY'}\n",
    ],
)
def test_the_source_scan_goes_red_on_a_planted_key_read_or_gemini_path(snippet: str) -> None:
    assert scan_source(snippet, "planted.py") != []


def test_the_source_scan_lets_the_documented_uses_through() -> None:
    clean = (
        '"""Mentions ANTHROPIC_API_KEY and Gemini only in prose."""\n'
        "from lemely.io.gemini import GeminiClient, record_calls\n"
        "class Guard(GeminiClient):\n"
        '    """No GEMINI_API_KEY here."""\n'
    )
    assert scan_source(clean, "ok.py") == []
