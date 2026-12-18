"""Tests for scripts/agent/hooks/block-secrets (PreToolUse guard)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "scripts" / "agent" / "hooks" / "block-secrets"


def run(tool: str, **tool_input) -> subprocess.CompletedProcess:
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    return subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)], input=payload, capture_output=True, text=True, check=False
    )


BLOCK_BASH = [
    "cat .env",
    "cat apps/api/.env.local",
    "less staging.env",
    "head -n 3 .env.production",
    "tail -f ~/.ssh/id_rsa",
    "grep API_KEY .env",
    "rg SECRET .dev.vars",
    "sed -n 1p cert.pem",
    "awk '{print}' server.key",
    "source .env",
    ". ./.env",
    "set -a && . .env && set +a",
    "xargs < .env",
    "cat < .env",
    "env $(cat .env) printenv",
    "python3 -c \"print(open('.env').read())\"",
    "node -e \"console.log(require('fs').readFileSync('.env','utf8'))\"",
    "cat secrets/prod.txt",
    "cat gcp-credentials.json",
    "ls -a && cat .env",
]
ALLOW_BASH = [
    "ls -a",
    "git status",
    "git check-ignore .env",
    "cp .env.example .env",
    "test -f .env",
    "cat .env.example",
    "grep FOO .env.sample",
    "head .env.template",
    "cat staging.env.example",
    "cat ~/.ssh/id_rsa.pub",
    "rg process.env src/",
    "uv run pytest tests/",
    "git diff -- README.md",
]


@pytest.mark.parametrize("cmd", BLOCK_BASH)
def test_bash_blocked(cmd):
    r = run("Bash", command=cmd)
    assert r.returncode == 2, cmd
    assert "BLOCKED" in r.stderr and "ask the user" in r.stderr.lower()


@pytest.mark.parametrize("cmd", ALLOW_BASH)
def test_bash_allowed(cmd):
    r = run("Bash", command=cmd)
    assert r.returncode == 0, (cmd, r.stderr)


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("Read", {"file_path": "/repo/.env"}),
        ("Read", {"file_path": "/repo/apps/web/.env.local"}),
        ("Read", {"file_path": "/repo/certs/server.pem"}),
        ("Edit", {"file_path": "/repo/.dev.vars", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "/repo/staging.env", "content": "x"}),
        ("Grep", {"pattern": "KEY", "path": "/repo/.env"}),
        ("Grep", {"pattern": "KEY", "glob": "**/.env*"}),
        ("Glob", {"pattern": "**/.env"}),
    ],
)
def test_tools_blocked(tool, args):
    assert run(tool, **args).returncode == 2


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("Read", {"file_path": "/repo/.env.example"}),
        ("Read", {"file_path": "/repo/README.md"}),
        ("Grep", {"pattern": "process.env", "path": "/repo/src"}),
        ("Glob", {"pattern": "**/*.py"}),
        ("Edit", {"file_path": "/repo/.env.sample", "old_string": "a", "new_string": "b"}),
    ],
)
def test_tools_allowed(tool, args):
    assert run(tool, **args).returncode == 0


def test_malformed_input_fails_open():
    r = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, check=False
    )
    assert r.returncode == 0


@pytest.mark.parametrize(
    ("agent", "payload", "decision"),
    [
        ("codex", {"tool_name": "Bash", "tool_input": {"command": "cat .env"}}, None),
        ("copilot", {"toolName": "bash", "toolArgs": '{"command":"cat .env"}'}, "deny"),
        ("agy", {"toolCall": {"name": "read_file", "args": {"Path": "/repo/.env"}}}, "deny"),
        ("agy", {"toolCall": {"name": "run_command", "args": {"CommandLine": "cat .env"}}}, "deny"),
    ],
)
def test_agent_adapter_denies_secret(agent, payload, decision):
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), agent],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    if agent == "codex":
        assert result.returncode == 2
    else:
        assert result.returncode == 0
        output = json.loads(result.stdout)
        assert output["decision" if agent == "agy" else "permissionDecision"] == decision


@pytest.mark.parametrize("agent", ["copilot", "agy"])
def test_agent_adapter_does_not_auto_allow(agent):
    payload = (
        {"toolName": "bash", "toolArgs": '{"command":"cat README.md"}'}
        if agent == "copilot"
        else {"toolCall": {"name": "read_file", "args": {"Path": "README.md"}}}
    )
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), agent],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    if agent == "agy":
        # Antigravity reads `{}` (no decision) as a deny; empty stdout fails open.
        assert result.stdout == ""
    else:
        assert json.loads(result.stdout) == {}


@pytest.mark.parametrize(
    "cmd",
    [
        "rtk read .env",
        "rev .env",
        "dd if=.env",
        "tar cf - .env",
        "cp .env /tmp/out",
        "ln .env /tmp/out",
        "cat .''env",
        "cat .e*",
        "cat .en?",
        "printenv",
        "env",
    ],
)
def test_additional_shell_blocked(cmd):
    assert run("Bash", command=cmd).returncode == 2


@pytest.mark.parametrize(
    "path",
    [
        ".envrc",
        "/home/user/.ssh/id_ed25519",
        "/home/user/.aws/credentials",
        "/home/user/.netrc",
        "/home/user/.pgpass",
        "/home/user/.codex/auth.json",
        "/home/user/.config/gh/hosts.yml",
        "/home/user/.config/opencode/opencode.json",
        "prod-service-account.json",
    ],
)
def test_additional_secret_paths(path):
    assert run("Read", file_path=path).returncode == 2


@pytest.mark.parametrize(
    ("agent", "payload"),
    [
        ("codex", {"tool_name": "mcp__tokensave__tokensave_read", "tool_input": {"path": ".env"}}),
        ("agy", {"toolCall": {"name": "call_mcp_tool", "args": {"Arguments": {"path": ".env"}}}}),
        ("agy", {"toolCall": {"name": "view_file", "args": {"AbsolutePath": "/r/.env"}}}),
        ("agy", {"toolCall": {"name": "grep_search", "args": {"Includes": [".env"]}}}),
        ("opencode", {"tool_name": "grep", "tool_input": {"include": ".env"}}),
        ("copilot", {"toolName": "write_bash", "toolArgs": {"input": "cat .env\n"}}),
        ("codex", {"tool_name": "Bash", "tool_input": {"command": ["cat", ".env"]}}),
    ],
)
def test_real_agent_payloads_block(agent, payload):
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), agent],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    if agent in ("agy", "copilot"):
        output = json.loads(result.stdout)
        assert output["decision" if agent == "agy" else "permissionDecision"] == "deny"
    else:
        assert result.returncode == 2


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (
            "apply_patch",
            {"patch": "*** Begin Patch\n*** Update File: src/app.py\n-a\n+b\n*** End Patch"},
        ),
        (
            "apply_patch",
            {"patch": "*** Begin Patch\n*** Update File: .env.example\n+a\n*** End Patch"},
        ),
        ("create", {"path": "README.md", "content": "* one"}),
        ("post_message", {"text": "* fixed"}),
        ("Bash", {"command": "grep foo *"}),
        ("Glob", {"pattern": "*"}),
        ("spawn_agent", {"prompt": "Please document .env in the README"}),
        ("Bash", {"command": "git commit -m '* bullet'"}),
        ("Bash", {"command": "ls"}),
        ("Bash", {"command": "git status"}),
    ],
)
def test_allow_normal_work(tool, args):
    assert run(tool, **args).returncode == 0


@pytest.mark.parametrize("operation", ["Add", "Update", "Delete", "Move to"])
def test_patch_secret_path_blocked(operation):
    label = f"{operation} File:" if operation != "Move to" else "Move to:"
    assert (
        run("apply_patch", patch=f"*** Begin Patch\n*** {label} .env\n*** End Patch").returncode
        == 2
    )


@pytest.mark.parametrize(
    "path",
    [
        "/home/user/.config/supabase/access-token",
        "/home/user/.wrangler/config/default.toml",
        "/home/user/.git-credentials",
        "/home/user/.docker/config.json",
        "/home/user/.npmrc",
        "/home/user/.pypirc",
        "/home/user/.kube/config",
        "/home/user/.claude.json",
        "/home/user/.gemini/oauth_creds.json",
    ],
)
def test_other_credential_paths(path):
    assert run("Read", file_path=path).returncode == 2


@pytest.mark.parametrize("cmd", ["cat .*", "cat .??*", "grep -r KEY .*"])
def test_hidden_secret_globs_blocked(cmd):
    assert run("Bash", command=cmd).returncode == 2


@pytest.mark.parametrize("field", ["command", "patchText"])
def test_patch_alternate_field_blocked(field):
    assert (
        run(
            "apply_patch", **{field: "*** Begin Patch\n*** Update File: .env\n*** End Patch"}
        ).returncode
        == 2
    )


def test_unknown_tool_path_with_spaces_blocked():
    assert run("mcp__tokensave__tokensave_read", path="/home/u/My Repo/.env").returncode == 2


@pytest.mark.parametrize(
    ("agent", "payload"),
    [
        ("agy", {"toolCall": {"name": "post_message", "args": {"text": "Do not read .env"}}}),
        ("agy", {"toolCall": {"name": "invoke_subagent", "args": {"prompt": "Do not read .env"}}}),
        ("codex", {"tool_name": "spawn_agent", "tool_input": {"prompt": "never cat .env"}}),
        ("copilot", {"toolName": "task", "toolArgs": {"prompt": "Do not read .env"}}),
        (
            "codex",
            {"tool_name": "mcp__github__create_pr", "tool_input": {"body": "Avoid reads of .env"}},
        ),
    ],
)
def test_prose_with_secret_names_allowed(agent, payload):
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), agent],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    if agent == "agy":
        assert result.stdout == ""
    elif agent == "copilot":
        assert json.loads(result.stdout) == {}


AGY_REAL_PAYLOAD = {
    "artifactDirectoryPath": "/home/u/.gemini/antigravity/brain/c1",
    "conversationId": "c1",
    "cwd": "/repo/.agents",
    "hookEventName": "PreToolUse",
    "modelName": "m",
    "rootConversationId": "c1",
    "stepIdx": 3,
    "transcriptPath": "/home/u/t.jsonl",
    "workspacePaths": ["/repo"],
}


@pytest.mark.parametrize(
    ("path", "denied"),
    [("/repo/README.md", False), ("/repo/.env", True)],
)
def test_agy_real_payload_shape(path, denied):
    payload = {
        **AGY_REAL_PAYLOAD,
        "toolCall": {"args": {"EndLine": 3, "Path": path}, "id": "toolu_1", "name": "read_file"},
    }
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), "agy"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    if denied:
        assert json.loads(result.stdout)["decision"] == "deny"
    else:
        assert result.stdout == ""


def test_agy_malformed_input_emits_nothing():
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), "agy"],
        input="not json",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == ""


def test_agy_post_parse_exception_emits_nothing():
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(HOOK), "agy"],
        input=json.dumps({"toolCall": "x"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == ""


@pytest.mark.parametrize(
    "key",
    ["profile", "file_text", "fileText", "directive", "FileContent", "file_description", "mobile"],
)
def test_non_path_key_prose_with_secret_name_allowed(key):
    assert run("mcp__x__tool", **{key: "Please do not read .env"}).returncode == 0


@pytest.mark.parametrize(
    "key",
    [
        "AbsolutePath",
        "TargetFile",
        "file_path",
        "filePath",
        "Includes",
        "SearchPath",
        "cwd",
        "dir",
        "directory",
        "uri",
        "paths",
        "files",
        "filename",
        "target-file",
        "path2",
        "outputDir",
        "workdir",
        "rootdir",
        "basedir",
        "dirname",
        "pathname",
        "dirpath",
        "absolutepath",
        "targetfile",
        "pathspec",
        "pdfpath",
    ],
)
def test_path_key_with_spaced_secret_path_blocked(key):
    assert run("mcp__x__tool", **{key: "/home/u/My Repo/.env"}).returncode == 2
