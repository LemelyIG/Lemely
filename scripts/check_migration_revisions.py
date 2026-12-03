#!/usr/bin/env python3
"""D1-G1: fail when a migration revision that was ever merged has been deleted or rewritten.

Why this exists. ``deploy.yml`` runs only ``alembic upgrade head``. A plain revert that
removes a revision file leaves a database stamped with a revision the code no longer knows,
and every later deploy then fails at ``migrate``. Alembic itself cannot notice: it only sees
the tree in front of it.

What it checks. It walks the first-parent history of ``--rev`` (default ``HEAD``; on a pull
request that is the test merge into the target), starting at the first commit on that history
whose tree contains this script. It fails unless every file that history ever held under
``lemely/db/migrations/versions`` still exists, at the same path, with the same ``revision``
and ``down_revision`` as in ``--rev``.

Design choices, each of which the tests pin:

* It compares with no previous commit. A ``workflow_dispatch`` run has none, and a push
  that already failed would otherwise make the next push look clean.
* First-parent only. Renumbering a revision inside an unmerged pull request is not a
  deletion: the branch's own commits are not on the first-parent line of the merge.
* It fails closed. A shallow clone, a history with no commit that contains this script, a
  file whose revision cannot be read as a literal, and a git error all exit non-zero.
* It starts at the first commit that contains the guard, so history from before the guard
  existed is not judged. On the pull request that adds the guard the test merge is that
  first commit, so the check passes trivially; it bites from the next merge onward.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

VERSIONS_DIR = "lemely/db/migrations/versions"
GUARD_PATH = "scripts/check_migration_revisions.py"

# (revision, down_revision). down_revision is a str, a tuple of str for a merge, or None.
Identity = tuple[str, str | tuple[str, ...] | None]


class GuardError(Exception):
    """The history cannot be judged. Always a failure, never a pass."""


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise GuardError(
            f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc


def _literal(node: ast.expr, path: str, name: str) -> str | tuple[str, ...] | None:
    try:
        value = ast.literal_eval(node)
    except ValueError as exc:
        raise GuardError(f"{path}: {name} is not a literal") from exc
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (tuple, list)) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise GuardError(f"{path}: {name} must be a string, a tuple of strings or None")


def parse_identity(source: str, path: str) -> Identity:
    """Read ``revision`` and ``down_revision`` from a migration's module-level assignments."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise GuardError(f"{path}: not valid Python ({exc.msg})") from exc
    found: dict[str, str | tuple[str, ...] | None] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target, value = node.target.id, node.value
        elif (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            target, value = node.targets[0].id, node.value
        else:
            continue
        if target in ("revision", "down_revision") and value is not None:
            found[target] = _literal(value, path, target)
    revision = found.get("revision")
    if not isinstance(revision, str):
        raise GuardError(f"{path}: no string revision")
    if "down_revision" not in found:
        raise GuardError(f"{path}: no down_revision")
    return revision, found["down_revision"]


def _first_parent_commits(repo: Path, rev: str) -> list[str]:
    out = _git(repo, "rev-list", "--first-parent", "--reverse", rev).stdout
    return out.split()


def _contains(repo: Path, commits: list[str], path: str) -> list[bool]:
    """Whether each commit's tree holds ``path``, in one ``cat-file`` round trip."""
    stdin = "".join(f"{c}:{path}\n" for c in commits)
    proc = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "cat-file", "--batch-check"],  # noqa: S607
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise GuardError(f"git cat-file failed: {proc.stderr.strip()}")
    lines = proc.stdout.splitlines()
    if len(lines) != len(commits):
        raise GuardError("git cat-file answered a different number of lines than asked")
    return [not line.endswith(" missing") for line in lines]


def _listing(repo: Path, commit: str) -> dict[str, str]:
    """``{path: blob sha}`` for every file under the versions directory at ``commit``."""
    out = _git(repo, "ls-tree", "-r", commit, "--", VERSIONS_DIR).stdout
    files: dict[str, str] = {}
    for line in out.splitlines():
        meta, _, path = line.partition("\t")
        _mode, kind, sha = meta.split()
        if kind == "blob" and path.endswith(".py"):
            files[path] = sha
    return files


def check(repo: Path, rev: str = "HEAD") -> list[str]:
    """Return one message per violation; raise :class:`GuardError` if it cannot judge."""
    shallow = _git(repo, "rev-parse", "--is-shallow-repository").stdout.strip()
    if shallow != "false":
        raise GuardError("the checkout is shallow; fetch full history (fetch-depth: 0)")
    commits = _first_parent_commits(repo, rev)
    if not commits:
        raise GuardError(f"{rev} has no history")
    holds = _contains(repo, commits, GUARD_PATH)
    if not any(holds):
        raise GuardError(f"no commit on the first-parent history of {rev} contains {GUARD_PATH}")
    start = holds.index(True)
    history = commits[start:]

    identities: dict[str, Identity] = {}  # blob sha -> identity, parsed once

    def identity(path: str, sha: str, commit: str) -> Identity:
        if sha not in identities:
            source = _git(repo, "show", f"{commit}:{path}").stdout
            identities[sha] = parse_identity(source, path)
        return identities[sha]

    final_listing = _listing(repo, history[-1])
    final = {p: identity(p, s, history[-1]) for p, s in final_listing.items()}

    problems: list[str] = []
    seen_trees: set[str] = set()
    for commit in history:
        tree = _git(repo, "rev-parse", f"{commit}:{VERSIONS_DIR}", check=False)
        tree_sha = tree.stdout.strip() if tree.returncode == 0 else ""
        if tree_sha and tree_sha in seen_trees:
            continue
        seen_trees.add(tree_sha)
        for path, sha in _listing(repo, commit).items():
            then = identity(path, sha, commit)
            if path not in final:
                problems.append(f"{path} was merged (in {commit[:10]}) and is now missing")
            elif final[path] != then:
                problems.append(
                    f"{path} changed identity since {commit[:10]}: "
                    f"revision/down_revision {then} became {final[path]}"
                )
    return sorted(set(problems))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--rev", default="HEAD")
    args = parser.parse_args(argv)
    try:
        problems = check(args.repo, args.rev)
    except GuardError as exc:
        print(f"migration revision guard: FAILED CLOSED: {exc}", file=sys.stderr)
        return 2
    if problems:
        print(
            "migration revision guard: a merged revision was removed or rewritten:", file=sys.stderr
        )
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print(
            "A database already at that revision would fail every later deploy at `migrate`. "
            "Restore the file; to undo a migration, add a new forward revision.",
            file=sys.stderr,
        )
        return 1
    print("migration revision guard: every merged revision is intact.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
