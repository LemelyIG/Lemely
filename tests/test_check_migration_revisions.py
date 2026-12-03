"""D1-G1: the migration revision-deletion guard (``scripts/check_migration_revisions.py``).

Every red here builds a real throwaway git repository, because the guard's whole job is to
read history: a mocked ``git`` could not tell a deleted revision from a renumbered one. The
four triggers the design names (a pull request's test merge, a direct push, a dispatch, and a
second push after a failed one) each get a repository state, and so do the fail-closed
paths (shallow checkout, no guard in history, unreadable revision).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.check_migration_revisions import (
    GUARD_PATH,
    VERSIONS_DIR,
    GuardError,
    check,
    main,
    parse_identity,
)

REAL_GUARD = Path(__file__).resolve().parents[1] / GUARD_PATH

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


def _migration(revision: str, down: str | tuple[str, ...] | None) -> str:
    return f'revision: str = "{revision}"\ndown_revision: str | None = {down!r}\n'


def _run_git(*args: str) -> str:
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        env=GIT_ENV,
    )
    return proc.stdout.strip()


class Repo:
    """A throwaway repository with just enough helpers to script a history."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "develop")

    def git(self, *args: str) -> str:
        return _run_git("-C", str(self.path), "-c", "commit.gpgsign=false", *args)

    def write(self, rel: str, text: str) -> None:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def migrate(self, name: str, revision: str, down: str | tuple[str, ...] | None) -> None:
        self.write(f"{VERSIONS_DIR}/{name}.py", _migration(revision, down))

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def add_guard(self) -> None:
        self.write(GUARD_PATH, REAL_GUARD.read_text())
        self.commit("add the guard")

    def remove(self, rel: str) -> None:
        (self.path / rel).unlink()

    def versions(self, name: str) -> str:
        return f"{VERSIONS_DIR}/{name}.py"


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    """develop: 0001 -> guard added -> 0002. The shape every red starts from."""
    r = Repo(tmp_path / "repo")
    r.migrate("0001_a", "0001_a", None)
    r.commit("first migration")
    r.add_guard()
    r.migrate("0002_b", "0002_b", "0001_a")
    r.commit("second migration")
    return r


# --- the green path ---------------------------------------------------------


def test_intact_history_passes(repo: Repo) -> None:
    assert check(repo.path) == []
    assert main(["--repo", str(repo.path)]) == 0


def test_adding_a_revision_is_not_a_deletion(repo: Repo) -> None:
    repo.migrate("0003_c", "0003_c", "0002_b")
    repo.commit("third migration")
    assert check(repo.path) == []


def test_a_merge_revision_with_a_tuple_down_revision_is_read(repo: Repo) -> None:
    repo.migrate("0003_c", "0003_c", "0002_b")
    repo.migrate("0003_d", "0003_d", "0002_b")
    repo.migrate("0004_merge", "0004_merge", ("0003_c", "0003_d"))
    repo.commit("fork and merge")
    assert check(repo.path) == []


def test_history_before_the_guard_is_not_judged(tmp_path: Path) -> None:
    r = Repo(tmp_path / "old")
    r.migrate("0000_old", "0000_old", None)
    r.commit("an old revision")
    r.remove(r.versions("0000_old"))
    r.migrate("0001_a", "0001_a", None)
    r.commit("replace it, before any guard existed")
    r.add_guard()
    assert check(r.path) == []


def test_the_pull_request_that_adds_the_guard_passes(tmp_path: Path) -> None:
    """Its test merge is the first commit that holds the guard, so there is nothing to compare."""
    r = Repo(tmp_path / "first")
    r.migrate("0001_a", "0001_a", None)
    r.commit("first migration")
    r.git("checkout", "-q", "-b", "pr")
    r.add_guard()
    r.git("checkout", "-q", "develop")
    r.migrate("0002_b", "0002_b", "0001_a")
    r.commit("develop moves on")
    r.git("checkout", "-q", "--detach", "HEAD")
    r.git("merge", "-q", "--no-ff", "-m", "test merge", "pr")
    assert check(r.path) == []


# --- reds: each of the four triggers on a tree with a deleted revision file --


def test_direct_push_that_deletes_a_revision_fails(repo: Repo) -> None:
    repo.remove(repo.versions("0002_b"))
    repo.commit("revert the feature, files and all")
    problems = check(repo.path)
    assert any("0002_b.py" in p and "missing" in p for p in problems)
    assert main(["--repo", str(repo.path)]) == 1


def test_pull_request_test_merge_that_deletes_a_revision_fails(repo: Repo) -> None:
    repo.git("checkout", "-q", "-b", "pr")
    repo.remove(repo.versions("0002_b"))
    repo.commit("the pull request deletes a merged revision")
    repo.git("checkout", "-q", "develop")
    repo.write("README.md", "unrelated\n")
    repo.commit("develop moves on")
    repo.git("checkout", "-q", "--detach", "HEAD")
    repo.git("merge", "-q", "--no-ff", "-m", "test merge", "pr")
    assert any("0002_b.py" in p for p in check(repo.path))


def test_dispatch_on_a_clone_with_no_previous_commit_fails(repo: Repo, tmp_path: Path) -> None:
    """A dispatch has no ``before`` commit. The guard must not need one."""
    repo.remove(repo.versions("0002_b"))
    sha = repo.commit("delete")
    clone = tmp_path / "dispatch"
    _run_git("clone", "-q", "--no-local", str(repo.path), str(clone))
    _run_git("-C", str(clone), "checkout", "-q", "--detach", sha)
    assert any("0002_b.py" in p for p in check(clone))


def test_second_push_after_a_failed_one_still_fails(repo: Repo) -> None:
    repo.remove(repo.versions("0002_b"))
    repo.commit("first push deletes it, and fails")
    assert check(repo.path)
    repo.write("README.md", "an unrelated fix pushed next\n")
    repo.commit("second push, which touches nothing under versions/")
    assert any("0002_b.py" in p for p in check(repo.path))


# --- reds: a revision that is still there but no longer the same -------------


def test_changed_down_revision_fails(repo: Repo) -> None:
    repo.migrate("0002_b", "0002_b", None)
    repo.commit("rechain a merged revision")
    assert any("0002_b.py" in p and "changed" in p for p in check(repo.path))


def test_changed_revision_id_fails(repo: Repo) -> None:
    repo.migrate("0002_b", "0002_b_renamed", "0001_a")
    repo.commit("rename a merged revision's id")
    assert any("0002_b.py" in p for p in check(repo.path))


def test_moving_a_revision_file_fails(repo: Repo) -> None:
    repo.git("mv", repo.versions("0002_b"), repo.versions("0002_b_moved"))
    repo.commit("same revision id, new filename")
    assert any("0002_b.py" in p and "missing" in p for p in check(repo.path))


def test_deleting_a_revision_that_was_re_added_still_fails_on_the_old_state(repo: Repo) -> None:
    repo.remove(repo.versions("0002_b"))
    repo.commit("delete")
    repo.migrate("0002_b", "0002_b", None)
    repo.commit("bring it back, differently")
    assert any("0002_b.py" in p and "changed" in p for p in check(repo.path))


# --- first-parent: renumbering inside an unmerged pull request ---------------


def test_renumbering_inside_an_unmerged_pull_request_is_not_a_deletion(repo: Repo) -> None:
    repo.git("checkout", "-q", "-b", "pr")
    repo.migrate("0003_c", "0003_c", "0002_b")
    repo.commit("pull request adds 0003")
    repo.remove(repo.versions("0003_c"))
    repo.migrate("0003_renumbered", "0003_renumbered", "0002_b")
    repo.commit("and renumbers it before merge")
    repo.git("checkout", "-q", "develop")
    repo.git("merge", "-q", "--no-ff", "-m", "merge the pull request", "pr")
    assert check(repo.path) == []


def test_a_squash_merge_is_one_first_parent_commit(repo: Repo) -> None:
    repo.git("checkout", "-q", "-b", "pr")
    repo.migrate("0003_c", "0003_c", "0002_b")
    repo.commit("add")
    repo.migrate("0003_c", "0003_c2", "0002_b")
    repo.commit("rewrite its id")
    repo.git("checkout", "-q", "develop")
    repo.git("merge", "-q", "--squash", "pr")
    repo.commit("squashed pull request")
    assert check(repo.path) == []


# --- fail closed --------------------------------------------------------------


def test_shallow_checkout_fails_closed(repo: Repo, tmp_path: Path) -> None:
    clone = tmp_path / "shallow"
    _run_git("clone", "-q", "--no-local", "--depth", "1", str(repo.path), str(clone))
    with pytest.raises(GuardError, match="shallow"):
        check(clone)
    assert main(["--repo", str(clone)]) == 2


def test_history_with_no_guard_fails_closed(tmp_path: Path) -> None:
    r = Repo(tmp_path / "noguard")
    r.migrate("0001_a", "0001_a", None)
    r.commit("a migration and no guard")
    with pytest.raises(GuardError, match="contains"):
        check(r.path)
    assert main(["--repo", str(r.path)]) == 2


def test_an_unreadable_revision_fails_closed(repo: Repo) -> None:
    repo.write(f"{VERSIONS_DIR}/0003_dynamic.py", "revision = make_id()\ndown_revision = None\n")
    repo.commit("a migration the guard cannot read")
    with pytest.raises(GuardError, match="literal"):
        check(repo.path)


def test_a_migration_with_no_revision_fails_closed(repo: Repo) -> None:
    repo.write(f"{VERSIONS_DIR}/0003_empty.py", "x = 1\n")
    repo.commit("not a migration")
    with pytest.raises(GuardError, match="revision"):
        check(repo.path)


def test_an_unknown_rev_fails_closed(repo: Repo) -> None:
    with pytest.raises(GuardError):
        check(repo.path, "no-such-branch")


# --- the parser -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('revision = "a"\ndown_revision = None\n', ("a", None)),
        ('revision: str = "a"\ndown_revision: str | None = "b"\n', ("a", "b")),
        ('revision = "m"\ndown_revision = ("a", "b")\n', ("m", ("a", "b"))),
        ('revision = "m"\ndown_revision = ["a", "b"]\n', ("m", ("a", "b"))),
    ],
)
def test_parse_identity(source: str, expected: tuple[str, str | tuple[str, ...] | None]) -> None:
    assert parse_identity(source, "x.py") == expected


def test_the_real_script_is_where_the_guard_path_says() -> None:
    assert REAL_GUARD.is_file()
    assert shutil.which("git") is not None
