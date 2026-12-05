"""The two corpus buckets per environment: names, privacy, roles, retention, lifecycle, CORS.

``scripts/gcp-bootstrap.sh`` is executed here with bash against a fake ``gcloud`` that keeps
bucket state and records every call, and deploy.yml's check against a fake ``curl``, so these
tests judge what the two do. No test reaches Google.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from lemely.runtime.config import StorageSettings
from tests.test_deploy_evidence_bucket import (
    _BUCKET_EXPRESSION,
    _NUMBER,
    _NUMBER_VAR,
    _PRIVATE_AND_OURS,
    _PROJECT,
    _STAGING_FIRST,
    _deploy_env_vars,
    _deploy_steps,
    _environments,
    _evidence_check_step,
    _fake_gcloud_and_curl,
    _render,
    _run_step,
    _step_index,
    _with,
)

_ROOT = Path(__file__).resolve().parent.parent
_SCRIPTS = _ROOT / "scripts"
_YEAR_SECONDS = 31_557_600  # what GCS counts as one year (365.25 days)
_CORPUS_VAR = "LEMELY_STORAGE__CORPUS_BUCKET"
_UPLOADS_VAR = "LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET"
_ENVS = ("staging", "production")


def _corpus(env: str) -> str:
    return f"{_PROJECT}-corpus-{env}"


def _uploads(env: str) -> str:
    return f"{_PROJECT}-corpus-uploads-{env}"


_FAKE_GCLOUD = """\
#!{python} -I
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
state_path = os.environ["FAKE_STATE"]
state = json.load(open(state_path, encoding="utf-8"))
fmt = next((a.split("=", 1)[1] for a in args if a.startswith("--format=")), "")
if args[:2] == ["projects", "describe"]:
    print("{number}")
elif args[:3] == ["storage", "buckets", "describe"]:
    name = args[3].removeprefix("gs://")
    bucket = state["buckets"].get(name)
    if bucket is None:
        sys.exit("not found or no access")
    if fmt:
        if "--raw" not in args:
            sys.exit("these fields exist only with --raw")
        if state.get("describe_fails"):
            sys.exit("transient failure")
        policy = bucket.get("retentionPolicy", {{}})
        print({{
            "value(projectNumber)": bucket.get("projectNumber", ""),
            "value(retentionPolicy.retentionPeriod)": policy.get("retentionPeriod", ""),
            "value(retentionPolicy.isLocked)": policy.get("isLocked", ""),
        }}[fmt])
elif args[:3] == ["storage", "buckets", "get-iam-policy"]:
    bucket = state["buckets"].get(args[3].removeprefix("gs://"))
    if bucket is None or state.get("iam_fails"):
        sys.exit("cannot read the policy")
    if "--flatten=bindings[].members" not in args or fmt != "value(bindings.role,bindings.members)":
        sys.exit("unexpected get-iam-policy form")
    for role, member in bucket.get("bindings", []):
        print(role + "\t" + member)
elif args[:2] == ["projects", "get-iam-policy"]:
    if args[2] != "{project}" or state.get("project_iam_fails"):
        sys.exit("cannot read the project policy")
    if "--flatten=bindings[].members" not in args or fmt != "value(bindings.role,bindings.members)":
        sys.exit("unexpected get-iam-policy form")
    for role, member in state.get("project_bindings", []):
        print(role + "\t" + member)
elif args[:3] == ["iam", "roles", "describe"]:
    scope = next((a for a in args if a.startswith(("--project=", "--organization="))), "")
    kind, _, where = scope.removeprefix("--").partition("=")
    name = args[3] if not scope else kind + "s/" + where + "/roles/" + args[3]
    if fmt != "value(includedPermissions)" or name not in state.get("roles", {{}}):
        sys.exit("role not found or not readable")
    print(";".join(state["roles"][name]))
elif args[:3] == ["storage", "buckets", "create"]:
    name = args[3].removeprefix("gs://")
    if name in state["taken"] or name in state["buckets"]:
        sys.exit("HTTPError 409: name not available")
    state["buckets"][name] = {{"projectNumber": "{number}"}}
elif args[:3] == ["storage", "buckets", "update"]:
    name = args[3].removeprefix("gs://")
    for a in args:
        if a.startswith("--retention-period="):
            state["buckets"][name]["retentionPolicy"] = {{"retentionPeriod": a.split("=")[1][:-1]}}
else:
    print("x")
json.dump(state, open(state_path, "w", encoding="utf-8"))
"""


class _Gcp:
    """A project whose ``gcloud`` is fake: run the bootstrap in it and read what it did."""

    def __init__(self, tmp_path: Path) -> None:
        self._bin = tmp_path / "fakebin"
        self._bin.mkdir()
        gcloud = self._bin / "gcloud"
        gcloud.write_text(
            _FAKE_GCLOUD.format(python=sys.executable, number=_NUMBER, project=_PROJECT),
            encoding="utf-8",
        )
        gcloud.chmod(0o755)
        self._log = tmp_path / "log"
        self._state = tmp_path / "state.json"
        self.state: dict[str, Any] = {"buckets": {}, "taken": []}

    def run(self) -> subprocess.CompletedProcess[str]:
        self._log.write_text("", encoding="utf-8")
        self._state.write_text(json.dumps(self.state), encoding="utf-8")
        bash = shutil.which("bash")
        assert bash is not None
        process = subprocess.run(  # noqa: S603 - fixed argv: bash and this repo's script
            [bash, str(_SCRIPTS / "gcp-bootstrap.sh")],
            env={
                "PATH": f"{self._bin}{os.pathsep}{os.environ['PATH']}",
                "PROJECT_ID": _PROJECT,
                "FAKE_LOG": str(self._log),
                "FAKE_STATE": str(self._state),
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.state = json.loads(self._state.read_text(encoding="utf-8"))
        return process

    @property
    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self._log.read_text(encoding="utf-8").splitlines()]

    def on(self, bucket: str, verb: str) -> list[list[str]]:
        """``gcloud storage buckets <verb> gs://<bucket> ...`` calls, as their flags."""
        head = ["storage", "buckets", verb, f"gs://{bucket}"]
        return [c[4:] for c in self.calls if c[:4] == head]

    def flags(self, bucket: str, verb: str) -> set[str]:
        return {flag for call in self.on(bucket, verb) for flag in call}

    def grants(self, bucket: str) -> set[tuple[str, str]]:
        found = set()
        for call in self.on(bucket, "add-iam-policy-binding"):
            member = next(a for a in call if a.startswith("--member=")).split(":", 1)[1]
            role = next(a for a in call if a.startswith("--role=")).split("=", 1)[1]
            found.add((member.split("@")[0], role))
        return found


@pytest.fixture
def gcp(tmp_path: Path) -> _Gcp:
    return _Gcp(tmp_path)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def test_bootstrap_and_deploy_derive_the_same_names(gcp: _Gcp) -> None:
    process = gcp.run()
    assert process.returncode == 0, process.stderr
    env_vars = _deploy_env_vars()
    assert _environments() == list(_ENVS)
    others = {
        _render(env_vars[var], env, {})
        for env in _ENVS
        for var in (
            "LEMELY_STORAGE__BUCKET",
            "LEMELY_STORAGE__AVATAR_BUCKET",
            "LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET",
        )
    }
    defaults = StorageSettings()
    for var, name in ((_CORPUS_VAR, _corpus), (_UPLOADS_VAR, _uploads)):
        assert var in env_vars, f"deploy.yml does not set {var}"
        for env in _ENVS:
            rendered = _render(env_vars[var], env, {})
            assert rendered == name(env)
            assert rendered in gcp.state["buckets"]
            assert rendered not in others
            assert rendered not in {defaults.corpus_bucket, defaults.corpus_uploads_bucket}
            assert len(rendered.replace(_PROJECT, "p" * 30)) <= 63
    # Staging's corpus name comes from resolve-env first; production's override follows.
    unwrapped = [
        "${{ " + first["rest"] + " }}" if (first := _STAGING_FIRST.match(value)) else value
        for value in env_vars.values()
    ]
    overrides = [
        m["override"] for value in unwrapped if (m := _BUCKET_EXPRESSION.match(value)) is not None
    ]
    assert len(overrides) == len(set(overrides)) == 5
    assert "GCS_STAGING_CORPUS_BUCKET" not in overrides


# ---------------------------------------------------------------------------
# Bootstrap: private, ours, least role
# ---------------------------------------------------------------------------


def test_bootstrap_creates_both_private_and_enforces_it_on_every_run(gcp: _Gcp) -> None:
    private = {"--uniform-bucket-level-access", "--public-access-prevention"}
    gcp.run()
    for env in _ENVS:
        for bucket in (_corpus(env), _uploads(env)):
            (create,) = gcp.on(bucket, "create")
            assert private <= set(create)
            assert private <= gcp.flags(bucket, "update")
    process = gcp.run()
    assert process.returncode == 0, process.stderr
    for env in _ENVS:
        for bucket in (_corpus(env), _uploads(env)):
            assert gcp.on(bucket, "create") == []
            assert private <= gcp.flags(bucket, "update")


def test_bootstrap_gives_no_delete_role_on_the_corpus_bucket(gcp: _Gcp) -> None:
    gcp.run()
    for env in _ENVS:
        runtime = f"lemely-backend-{env}"
        assert gcp.grants(_corpus(env)) == {
            (runtime, "roles/storage.objectCreator"),
            (runtime, "roles/storage.objectViewer"),
            (runtime, "roles/storage.legacyBucketReader"),
            ("lemely-deployer", "roles/storage.legacyBucketReader"),
        }
        assert gcp.grants(_uploads(env)) == {
            (runtime, "roles/storage.objectAdmin"),
            (runtime, "roles/storage.legacyBucketReader"),
            ("lemely-deployer", "roles/storage.legacyBucketReader"),
        }
    project_roles = [c for c in gcp.calls if c[:2] == ["projects", "add-iam-policy-binding"]]
    assert project_roles
    assert not any("roles/storage" in a for c in project_roles for a in c)


_DELETE_ROLES = (
    "roles/storage.objectAdmin",
    "roles/storage.objectUser",
    "roles/storage.legacyBucketWriter",
    "roles/storage.legacyBucketOwner",
    "roles/storage.admin",
)
# Calls that read and change nothing: all the bootstrap may make before it stops.
_READ_ONLY = (
    ["config", "set", "project"],
    ["storage", "buckets", "describe"],
    ["storage", "buckets", "get-iam-policy"],
    ["projects", "describe"],
)


def _runtime_member(gcp: _Gcp, env: str) -> str:
    """The runtime account's IAM member, as the first (successful) run granted it."""
    (short,) = {m for m, role in gcp.grants(_corpus(env)) if role == "roles/storage.objectCreator"}
    return f"serviceAccount:{short}@{_PROJECT}.iam.gserviceaccount.com"


def _changed_nothing(gcp: _Gcp) -> bool:
    return all(any(c[: len(head)] == head for head in _READ_ONLY) for c in gcp.calls)


@pytest.mark.parametrize("env", _ENVS)
@pytest.mark.parametrize("role", _DELETE_ROLES)
def test_bootstrap_stops_before_any_change_when_the_runtime_can_delete_exam_files(
    gcp: _Gcp, env: str, role: str
) -> None:
    """The script only adds roles, so a stray one that can delete or overwrite verified
    exam files would survive every run. It stops first and names the binding."""
    assert gcp.run().returncode == 0
    member = _runtime_member(gcp, env)
    gcp.state["buckets"][_corpus(env)]["bindings"] = [
        ["roles/storage.objectCreator", member],
        [role, member],
    ]
    process = gcp.run()
    assert process.returncode != 0
    assert _changed_nothing(gcp), gcp.calls
    assert f"gs://{_corpus(env)}" in process.stderr
    assert role in process.stderr and member in process.stderr
    assert "remove-iam-policy-binding" in process.stderr


def test_bootstrap_runs_when_only_safe_roles_are_on_the_corpus_bucket(gcp: _Gcp) -> None:
    """No false alarm: the granted roles, a delete role held by someone else, and the
    uploads bucket's own objectAdmin do not stop the script."""
    assert gcp.run().returncode == 0
    for env in _ENVS:
        member = _runtime_member(gcp, env)
        gcp.state["buckets"][_corpus(env)]["bindings"] = [
            ["roles/storage.objectCreator", member],
            ["roles/storage.objectViewer", member],
            ["roles/storage.legacyBucketReader", member],
            ["roles/storage.objectAdmin", "user:owner@example.com"],
            ["roles/storage.admin", member + ".other"],
        ]
        gcp.state["buckets"][_uploads(env)]["bindings"] = [["roles/storage.objectAdmin", member]]
    process = gcp.run()
    assert process.returncode == 0, process.stderr
    assert any(c[:3] == ["storage", "buckets", "get-iam-policy"] for c in gcp.calls)


def test_an_unreadable_corpus_policy_stops_before_any_change(gcp: _Gcp) -> None:
    assert gcp.run().returncode == 0
    gcp.state["iam_fails"] = True
    process = gcp.run()
    assert process.returncode != 0
    assert _changed_nothing(gcp), gcp.calls
    assert "IAM policy" in process.stderr


# Project-level grants reach every bucket. Roles a project grant could carry that delete
# objects: the predefined ones are named, custom (and any other) roles are resolved.
_PROJECT_DELETE_ROLES = (
    "roles/storage.admin",
    "roles/storage.objectAdmin",
    "roles/storage.objectUser",
    "roles/editor",
    "roles/owner",
)
_CUSTOM_ROLES = {
    f"projects/{_PROJECT}/roles/cleaner": ["storage.objects.get", "storage.objects.delete"],
    "organizations/1234567/roles/janitor": ["storage.objects.delete"],
    f"projects/{_PROJECT}/roles/reader": ["storage.objects.get", "storage.objects.list"],
    "roles/cloudsql.client": ["cloudsql.instances.connect", "cloudsql.instances.get"],
    "roles/storage.objectViewer": ["storage.objects.get", "storage.objects.list"],
}


def _granted_nothing(gcp: _Gcp) -> bool:
    """No role was granted and nothing was created: the project check runs first."""
    return not any(
        verb in call for call in gcp.calls for verb in ("add-iam-policy-binding", "create")
    )


def _stopped_on_project_role(
    process: subprocess.CompletedProcess[str], gcp: _Gcp, member: str, role: str
) -> None:
    assert process.returncode != 0
    assert _granted_nothing(gcp), gcp.calls
    assert f"{member} holds {role} on project {_PROJECT}" in process.stderr
    removal = (
        f"gcloud projects remove-iam-policy-binding {_PROJECT} --member={member} "
        f"--role={role} --all"
    )
    assert removal in process.stderr
    assert "groups, folders or the organization" in process.stderr


@pytest.mark.parametrize("env", _ENVS)
@pytest.mark.parametrize("role", _PROJECT_DELETE_ROLES)
def test_a_project_role_that_can_delete_exam_files_stops_the_script(
    gcp: _Gcp, env: str, role: str
) -> None:
    """A project grant reaches the corpus bucket too; its own policy does not show it."""
    assert gcp.run().returncode == 0
    member = _runtime_member(gcp, env)
    gcp.state["project_bindings"] = [["roles/cloudsql.client", member], [role, member]]
    gcp.state["roles"] = _CUSTOM_ROLES
    _stopped_on_project_role(gcp.run(), gcp, member, role)


@pytest.mark.parametrize(
    "role", [f"projects/{_PROJECT}/roles/cleaner", "organizations/1234567/roles/janitor"]
)
def test_a_custom_project_role_with_delete_stops_the_script(gcp: _Gcp, role: str) -> None:
    assert gcp.run().returncode == 0
    member = _runtime_member(gcp, "production")
    gcp.state["project_bindings"] = [[role, member]]
    gcp.state["roles"] = _CUSTOM_ROLES
    process = gcp.run()
    _stopped_on_project_role(process, gcp, member, role)
    assert "storage.objects.delete" in process.stderr


def test_a_project_role_whose_permissions_cannot_be_read_stops_the_script(gcp: _Gcp) -> None:
    """Unknown is not harmless: a role that cannot be described is refused."""
    assert gcp.run().returncode == 0
    member = _runtime_member(gcp, "staging")
    gcp.state["project_bindings"] = [[f"projects/{_PROJECT}/roles/hidden", member]]
    gcp.state["roles"] = _CUSTOM_ROLES
    process = gcp.run()
    assert process.returncode != 0
    assert _granted_nothing(gcp), gcp.calls
    assert f"cannot read the permissions of projects/{_PROJECT}/roles/hidden" in process.stderr


def test_an_unreadable_project_policy_stops_the_script(gcp: _Gcp) -> None:
    assert gcp.run().returncode == 0
    gcp.state["project_iam_fails"] = True
    process = gcp.run()
    assert process.returncode != 0
    assert _granted_nothing(gcp), gcp.calls
    assert f"cannot read the IAM policy of project {_PROJECT}" in process.stderr


def test_harmless_project_roles_do_not_stop_the_script(gcp: _Gcp) -> None:
    """No false alarm: roles without delete, and delete roles held by someone else."""
    assert gcp.run().returncode == 0
    gcp.state["roles"] = _CUSTOM_ROLES
    gcp.state["project_bindings"] = [
        ["roles/editor", "user:owner@example.com"],
        ["roles/storage.admin", "group:ops@example.com"],
    ]
    for env in _ENVS:
        member = _runtime_member(gcp, env)
        gcp.state["project_bindings"] += [
            ["roles/cloudsql.client", member],
            ["roles/storage.objectViewer", member],
            [f"projects/{_PROJECT}/roles/reader", member],
            ["roles/storage.admin", member + ".other"],
        ]
    process = gcp.run()
    assert process.returncode == 0, process.stderr
    assert any(c[:2] == ["projects", "get-iam-policy"] for c in gcp.calls)
    described = {c[3] for c in gcp.calls if c[:3] == ["iam", "roles", "describe"]}
    assert described == {"roles/cloudsql.client", "roles/storage.objectViewer", "reader"}
    assert "groups, folders or the organization" in process.stdout


@pytest.mark.parametrize("env", _ENVS)
@pytest.mark.parametrize("name", [_corpus, _uploads])
@pytest.mark.parametrize("owner", ["987654321098", ""])
def test_bootstrap_stops_before_touching_another_projects_bucket(
    gcp: _Gcp, env: str, name: Any, owner: str
) -> None:
    bucket = name(env)
    gcp.state["buckets"][bucket] = {"projectNumber": owner}
    process = gcp.run()
    assert process.returncode != 0
    assert bucket in process.stderr
    assert "project" in process.stderr
    assert gcp.on(bucket, "update") == []
    assert gcp.grants(bucket) == set()


def test_bootstrap_stops_when_the_name_is_taken(gcp: _Gcp) -> None:
    bucket = _corpus("staging")
    gcp.state["taken"] = [bucket]
    process = gcp.run()
    assert process.returncode != 0
    assert bucket in process.stderr
    assert "another project" in process.stderr
    assert gcp.on(bucket, "update") == []
    assert gcp.grants(bucket) == set()


# ---------------------------------------------------------------------------
# Bootstrap: retention, lifecycle, CORS
# ---------------------------------------------------------------------------


def test_retention_is_one_year_on_the_corpus_bucket_only(gcp: _Gcp) -> None:
    gcp.run()
    for env in _ENVS:
        assert f"--retention-period={_YEAR_SECONDS}s" in gcp.flags(_corpus(env), "update")
    with_retention = {c[3] for c in gcp.calls if any("retention" in a for a in c if "--f" not in a)}
    assert with_retention == {f"gs://{_corpus(env)}" for env in _ENVS}


def test_retention_is_set_before_anyone_can_write(gcp: _Gcp) -> None:
    gcp.run()
    for env in _ENVS:
        target = f"gs://{_corpus(env)}"
        mine = [c for c in gcp.calls if target in c]
        retention = next(i for i, c in enumerate(mine) if any("--retention-period" in a for a in c))
        grant = next(i for i, c in enumerate(mine) if "add-iam-policy-binding" in c)
        assert retention < grant


@pytest.mark.parametrize(
    ("policy", "sets"),
    [
        (None, True),
        ({"retentionPeriod": "0"}, True),
        ({"retentionPeriod": str(_YEAR_SECONDS - 1)}, True),
        ({"retentionPeriod": str(_YEAR_SECONDS)}, False),
        ({"retentionPeriod": str(10 * _YEAR_SECONDS)}, False),
        ({"retentionPeriod": str(_YEAR_SECONDS), "isLocked": "True"}, False),
    ],
)
def test_rerun_never_shortens_retention(
    gcp: _Gcp, policy: dict[str, str] | None, sets: bool
) -> None:
    bucket = _corpus("staging")
    gcp.state["buckets"][bucket] = {"projectNumber": _NUMBER}
    if policy is not None:
        gcp.state["buckets"][bucket]["retentionPolicy"] = policy
    process = gcp.run()
    assert process.returncode == 0, process.stderr
    changed = f"--retention-period={_YEAR_SECONDS}s" in gcp.flags(bucket, "update")
    assert changed is sets
    period = int(gcp.state["buckets"][bucket]["retentionPolicy"]["retentionPeriod"])
    assert period >= max(_YEAR_SECONDS, int((policy or {}).get("retentionPeriod", 0)))


def test_a_locked_shorter_retention_stops_the_script(gcp: _Gcp) -> None:
    """Extending a locked policy cannot be undone, so that is the owner's decision."""
    bucket = _corpus("staging")
    policy = {"retentionPeriod": "86400", "isLocked": "True"}
    gcp.state["buckets"][bucket] = {"projectNumber": _NUMBER, "retentionPolicy": policy}
    process = gcp.run()
    assert process.returncode != 0
    assert "locked" in process.stderr
    assert gcp.state["buckets"][bucket]["retentionPolicy"] == policy


def test_an_unreadable_retention_policy_is_not_read_as_none(gcp: _Gcp) -> None:
    gcp.state["describe_fails"] = True
    process = gcp.run()
    assert process.returncode != 0
    assert not any("--retention-period" in a for c in gcp.calls for a in c)


def test_retention_is_never_locked_or_cleared() -> None:
    text = (_SCRIPTS / "gcp-bootstrap.sh").read_text(encoding="utf-8")
    # Comments and printed advice (an uploads bucket's fix is shown, never run) are not commands.
    commands = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(("#", "echo "))
    )
    assert "lock-retention" not in commands
    assert "clear-retention" not in commands
    assert len(re.findall(r"--retention-period", commands)) == 1


@pytest.mark.parametrize("env", _ENVS)
@pytest.mark.parametrize("locked", [False, True])
def test_an_uploads_bucket_with_retention_stops_the_script(
    gcp: _Gcp, env: str, locked: bool
) -> None:
    """Retention would block both discard and the two-day lifecycle rule. The script never
    shortens a policy, so it stops before the uploads bucket gets either, and says why."""
    assert gcp.run().returncode == 0
    policy = {"retentionPeriod": str(_YEAR_SECONDS), "isLocked": str(locked).lower()}
    gcp.state["buckets"][_uploads(env)]["retentionPolicy"] = policy
    process = gcp.run()
    assert process.returncode != 0
    assert f"gs://{_uploads(env)} has a retention policy of {_YEAR_SECONDS}s" in process.stderr
    assert not gcp.on(_uploads(env), "add-iam-policy-binding")
    assert not any(f.startswith("--lifecycle-file") for f in gcp.flags(_uploads(env), "update"))
    assert not any(f.startswith("--retention-period") for f in gcp.flags(_uploads(env), "update"))
    removal = f"gcloud storage buckets update gs://{_uploads(env)} --clear-retention-period"
    assert (removal in process.stderr) is not locked
    assert gcp.state["buckets"][_uploads(env)]["retentionPolicy"] == policy


def test_an_unreadable_uploads_retention_stops_the_script(gcp: _Gcp) -> None:
    assert gcp.run().returncode == 0
    gcp.state["buckets"][_uploads("staging")]["retentionPolicy"] = {"retentionPeriod": "soon"}
    process = gcp.run()
    assert process.returncode != 0
    assert f"cannot read the retention period of gs://{_uploads('staging')}" in process.stderr
    assert not gcp.on(_uploads("staging"), "add-iam-policy-binding")


def test_lifecycle_is_only_on_the_uploads_bucket(gcp: _Gcp) -> None:
    gcp.run()
    for env in _ENVS:
        files = [f for f in gcp.flags(_uploads(env), "update") if f.startswith("--lifecycle-file")]
        assert len(files) == 1
        assert files[0].endswith("gcs-corpus-uploads-lifecycle.json")
        corpus = gcp.flags(_corpus(env), "update")
        assert not any(f.startswith("--lifecycle-file") for f in corpus)
        assert "--clear-lifecycle" in corpus
    rule = json.loads((_SCRIPTS / "gcs-corpus-uploads-lifecycle.json").read_text(encoding="utf-8"))
    assert rule == {"rule": [{"action": {"type": "Delete"}, "condition": {"age": 2}}]}


def test_cors_is_only_on_the_staging_uploads_bucket(gcp: _Gcp) -> None:
    gcp.run()
    with_cors = {c[3] for c in gcp.calls if any(a.startswith("--cors-file") for a in c)}
    assert with_cors == {f"gs://{_uploads('staging')}"}
    for bucket in (_uploads("production"), _corpus("staging"), _corpus("production")):
        assert "--clear-cors" in gcp.flags(bucket, "update")
    (entry,) = json.loads((_SCRIPTS / "gcs-corpus-uploads-cors.json").read_text(encoding="utf-8"))
    assert entry["origin"] == ["https://admin.lemelyig.com"]
    assert entry["method"] == ["PUT", "POST"]
    # responseHeader is both Access-Control-Allow-Headers on the preflight (the PUT
    # sends Content-Type and, on a resumed or status-check PUT, Content-Range) and
    # Access-Control-Expose-Headers on the reply (Range: the 308 resume offset).
    assert entry["responseHeader"] == ["Content-Type", "Content-Range", "Range"]


# ---------------------------------------------------------------------------
# deploy.yml's check
# ---------------------------------------------------------------------------


def _check_step() -> tuple[int, dict[str, Any], str, str, str]:
    env_vars = _deploy_env_vars()
    wanted = (env_vars[_CORPUS_VAR], env_vars[_UPLOADS_VAR], env_vars[_NUMBER_VAR])
    found = [
        (index, step)
        for index, step in enumerate(_deploy_steps())
        if set(wanted) <= set(step.get("env", {}).values())
    ]
    assert len(found) == 1, "no single deploy-backend step checks both corpus buckets"
    index, step = found[0]
    names = [next(k for k, v in step["env"].items() if v == value) for value in wanted]
    return index, step, names[0], names[1], names[2]


def test_scheduler_reconcile_runs_before_both_bucket_checks() -> None:
    """A bucket that still needs the bootstrap re-run fails the deploy, but only after the
    schedule is reconciled: the reconcile does not depend on the buckets. Both bucket
    checks and the reconcile still wait for the serving-revision check."""
    steps = _deploy_steps()
    reconcile = [
        i
        for i, step in enumerate(steps)
        if "scripts/scheduler_reconcile.py" in step.get("run", "")
        # Identity setup and sweep-driver detection do not reconcile schedules.
        and "--identity-only" not in step.get("run", "")
        and "--sweep-driver" not in step.get("run", "")
    ]
    assert len(reconcile) == 1
    serving = _step_index("serving")
    evidence = _evidence_check_step()[0]
    corpus = _check_step()[0]
    assert serving < reconcile[0] < evidence
    assert reconcile[0] < corpus
    assert not steps[reconcile[0]].get("continue-on-error", False)


@pytest.mark.parametrize(
    ("resource", "curl_fails", "said"),
    [
        (_PRIVATE_AND_OURS, False, None),
        (_with(projectNumber="987654321098"), False, "987654321098"),
        (_with(projectNumber=None), False, _NUMBER),
        (_with(publicAccessPrevention="inherited"), False, "inherited"),
        (_with(publicAccessPrevention=None), False, "public access prevention"),
        (_with(uniformBucketLevelAccess={"enabled": False}), False, "uniform"),
        (_PRIVATE_AND_OURS, True, "gcp-bootstrap.sh"),
    ],
)
@pytest.mark.parametrize("environment", _ENVS)
@pytest.mark.parametrize("broken", ["both", "uploads"])
def test_deploy_checks_both_buckets_are_private_and_ours(
    tmp_path: Path,
    environment: str,
    broken: str,
    resource: dict[str, Any],
    curl_fails: bool,
    said: str | None,
) -> None:
    """The second bucket is judged as strictly as the first: one bad bucket fails the deploy."""
    index, step, corpus_env, uploads_env, number_env = _check_step()
    assert index > _step_index("deploy")
    assert "if" not in step
    assert not step.get("continue-on-error", False)
    assert "${{" not in step["run"]
    curl_args = tmp_path / "curl_args"
    bin_dir = _fake_gcloud_and_curl(tmp_path)
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_PRIVATE_AND_OURS), encoding="utf-8")
    if broken == "uploads":
        curl = bin_dir / "curl"
        body = curl.read_text(encoding="utf-8").removeprefix("#!/bin/sh\n")
        curl.write_text(
            "#!/bin/sh\n"
            f'case "$*" in */b/{_corpus(environment)}\\?*) '
            f'printf "%s\\n" "$@" >> "$FAKE_CURL_ARGS"; cat {good}; exit 0;; esac\n{body}',
            encoding="utf-8",
        )
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        corpus_env: _corpus(environment),
        uploads_env: _uploads(environment),
        number_env: _NUMBER,
        "FAKE_BUCKET_JSON": json.dumps(resource),
        "FAKE_CURL_ARGS": str(curl_args),
    }
    env.update(_other_buckets(step))
    if curl_fails:
        env["FAKE_CURL_FAIL"] = "1"

    process, _ = _run_step(step, env, tmp_path)

    out = process.stdout + process.stderr
    assert (process.returncode == 0) is (said is None), out
    if said is not None:
        assert said in out
        assert (_uploads(environment) if broken == "uploads" else _corpus(environment)) in out
    else:
        asked = curl_args.read_text(encoding="utf-8")
        for bucket in (_corpus(environment), _uploads(environment)):
            assert f"https://storage.googleapis.com/storage/v1/b/{bucket}?" in asked
        assert "Authorization: Bearer fake-token" in asked


def test_deploy_refuses_one_bucket_for_both(tmp_path: Path) -> None:
    _, step, corpus_env, uploads_env, number_env = _check_step()
    env = {
        "PATH": f"{_fake_gcloud_and_curl(tmp_path)}{os.pathsep}{os.environ['PATH']}",
        corpus_env: "same",
        uploads_env: "same",
        number_env: _NUMBER,
        "FAKE_BUCKET_JSON": json.dumps(_PRIVATE_AND_OURS),
        "FAKE_CURL_ARGS": str(tmp_path / "curl_args"),
    }
    process, _ = _run_step(step, env, tmp_path)
    assert process.returncode != 0
    assert "same" in process.stdout + process.stderr


_OTHER_VARS = (
    "LEMELY_STORAGE__BUCKET",
    "LEMELY_STORAGE__AVATAR_BUCKET",
    "LEMELY_STORAGE__TUTOR_EVIDENCE_BUCKET",
)


def _other_buckets(step: dict[str, Any]) -> dict[str, str]:
    """The scans, avatar and evidence names the check compares against, all distinct."""
    env_vars = _deploy_env_vars()
    by_value = {v: k for k, v in step["env"].items()}
    return {by_value[env_vars[var]]: f"other-{n}" for n, var in enumerate(_OTHER_VARS)}


@pytest.mark.parametrize("other", _OTHER_VARS)
@pytest.mark.parametrize("corpus_side", [True, False])
def test_deploy_refuses_a_corpus_bucket_another_store_uses(
    tmp_path: Path, other: str, corpus_side: bool
) -> None:
    """The backend refuses a corpus bucket named like the scans, avatar or evidence bucket
    (trimmed, case-folded); the deploy check must refuse it first, though the bucket is
    private and ours."""
    _, step, corpus_env, uploads_env, number_env = _check_step()
    env_vars = _deploy_env_vars()
    by_value = {v: k for k, v in step["env"].items()}
    assert all(env_vars[var] in by_value for var in _OTHER_VARS), "the step lacks a bucket name"
    taken = "shared-bucket"
    env = {
        "PATH": f"{_fake_gcloud_and_curl(tmp_path)}{os.pathsep}{os.environ['PATH']}",
        corpus_env: "corpus-a",
        uploads_env: "corpus-b",
        number_env: _NUMBER,
        "FAKE_BUCKET_JSON": json.dumps(_PRIVATE_AND_OURS),
        "FAKE_CURL_ARGS": str(tmp_path / "curl_args"),
    }
    env.update(_other_buckets(step))
    env[by_value[env_vars[other]]] = taken
    env[corpus_env if corpus_side else uploads_env] = taken.upper()
    process, _ = _run_step(step, env, tmp_path)
    assert process.returncode != 0
    assert taken.upper() in process.stdout + process.stderr
    assert not (tmp_path / "curl_args").exists()


def test_deploy_accepts_distinct_corpus_buckets(tmp_path: Path) -> None:
    _, step, corpus_env, uploads_env, number_env = _check_step()
    env = {
        "PATH": f"{_fake_gcloud_and_curl(tmp_path)}{os.pathsep}{os.environ['PATH']}",
        corpus_env: "corpus-a",
        uploads_env: "corpus-b",
        number_env: _NUMBER,
        "FAKE_BUCKET_JSON": json.dumps(_PRIVATE_AND_OURS),
        "FAKE_CURL_ARGS": str(tmp_path / "curl_args"),
    }
    env.update(_other_buckets(step))
    process, _ = _run_step(step, env, tmp_path)
    assert process.returncode == 0, process.stdout + process.stderr
