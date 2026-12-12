"""The scan columns of a record are write-once (missing pages photos identity; v17 §§2.3, 6.1).

The photos identity (:mod:`lemely.db.missing_pages_inputs`) names a record's scan by its storage key
and size, read from rows, and does not hash the bytes. That is sound only while a record's scan
columns (``storage_path``, ``byte_size``, ``page_crops``, ``page_count``) are assigned when the
row is created and never again, and while storage refuses to overwrite an existing key. This
module pins both. A feature that edits a scan in place must come with a byte-level fingerprint
first; the day this test goes red is the day to build one (owner decision H), not to extend the
allow-list.

The scan is syntactic: it finds attribute assignments, constructor and ``.values()``/``.update()``
keywords, dict keys, ``setattr`` and raw ``UPDATE uploads|teacher_papers`` SQL. ``.values()`` calls
that update ``MarkingGeneration`` (which has its own ``page_crops`` column) are not scan writes.
"""

from __future__ import annotations

import ast
import re
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COLUMNS = frozenset({"storage_path", "byte_size", "page_crops", "page_count"})
CONSTRUCTORS = frozenset({"Upload", "TeacherPaper"})
UPDATERS = frozenset({"values", "update"})
RAW_SQL = re.compile(
    r"update\s+(?:public\.)?(?:uploads|teacher_papers)\b.*?"
    r"\b(?:storage_path|byte_size|page_crops|page_count)\b\s*=",
    re.IGNORECASE | re.DOTALL,
)

Site = tuple[str, str, str, str]  # (file, function, kind, column)

#: The only places a record's scan columns are assigned: the two create paths.
ALLOWED: frozenset[Site] = frozenset(
    {
        ("lemely/db/teacher_paper_repo.py", "TeacherPaperRepository.create", "TeacherPaper(kw)", c)
        for c in ("storage_path", "byte_size", "page_crops")
    }
    | {
        ("lemely/db/upload_repo.py", s, k, c)
        for s in ("StudentUploadRepository.create_upload._new_row",)
        for k, c in (
            ("Upload(kw)", "storage_path"),
            ("Upload(kw)", "byte_size"),
            ("assign", "page_crops"),
            ("assign", "page_count"),
        )
    }
)


def _updates_generations(call: ast.Call) -> bool:
    """Is this ``.values()``/``.update()`` the tail of a chain on ``update(MarkingGeneration)``?"""
    node: ast.expr = call.func
    while isinstance(node, ast.Attribute | ast.Call):
        if isinstance(node, ast.Call):
            f = node.func
            name = (
                f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
            )
            if name == "update" and node.args:
                arg = node.args[0]
                target = arg.id if isinstance(arg, ast.Name) else getattr(arg, "attr", "")
                return target == "MarkingGeneration"
            node = node.func
        else:
            node = node.value
    return False


class _Scanner(ast.NodeVisitor):
    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.stack: list[str] = []
        self.sites: set[Site] = set()

    def _hit(self, kind: str, column: str) -> None:
        self.sites.add((self.rel, ".".join(self.stack) or "<module>", kind, column))

    def _enter(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _enter

    def _targets(self, targets: list[ast.expr]) -> None:
        for target in targets:
            if isinstance(target, ast.Attribute) and target.attr in COLUMNS:
                self._hit("assign", target.attr)

    def visit_Assign(self, node: ast.Assign) -> None:
        self._targets(node.targets)
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self._targets([node.target])
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._targets([node.target])
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name in CONSTRUCTORS or (name in UPDATERS and not _updates_generations(node)):
            for keyword in node.keywords:
                if keyword.arg in COLUMNS:
                    self._hit(f"{name}(kw)", keyword.arg)
            for arg in node.args:
                if isinstance(arg, ast.Dict):
                    for key in arg.keys:
                        if isinstance(key, ast.Constant) and key.value in COLUMNS:
                            self._hit(f"{name}(dict)", key.value)
        if name == "setattr" and len(node.args) >= 2:
            attr = node.args[1]
            if isinstance(attr, ast.Constant) and attr.value in COLUMNS:
                self._hit("setattr", attr.value)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and RAW_SQL.search(node.value):
            self._hit("raw-sql", "?")


def scan_sites(root: Path) -> set[Site]:
    """Every site under ``root/lemely`` that may write a scan column (models and migrations out)."""
    found: set[Site] = set()
    for path in sorted((root / "lemely").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith(("lemely/db/migrations/", "lemely/db/models/")):
            continue
        scanner = _Scanner(rel)
        scanner.visit(ast.parse(path.read_text()))
        found |= scanner.sites
    return found


def test_only_the_create_paths_write_a_records_scan_columns() -> None:
    found = scan_sites(ROOT)
    assert found - ALLOWED == set(), "a scan column is written outside the create paths"
    assert ALLOWED - found == set(), "the allow-list names a write that no longer exists"


PLANTS = {
    "attribute assignment": "def edit(upload):\n    upload.page_crops = []\n",
    "augmented assignment": "def edit(upload):\n    upload.page_count += 1\n",
    "update values": (
        "import sqlalchemy as sa\n"
        "def edit(session, Upload, key):\n"
        "    session.execute(sa.update(Upload).values(storage_path=key))\n"
    ),
    "update dict": (
        "def edit(session, update, TeacherPaper):\n"
        "    session.execute(update(TeacherPaper).values({'byte_size': 1}))\n"
    ),
    "setattr": "def edit(row):\n    setattr(row, 'page_crops', [])\n",
    "raw sql": (
        "import sqlalchemy as sa\n"
        "def edit(session):\n"
        "    session.execute(sa.text(\"UPDATE uploads SET page_crops = '[]'\"))\n"
    ),
    "a second constructor": (
        "from lemely.db.models.attempts import Upload\n"
        "def copy(old):\n    return Upload(storage_path=old.storage_path)\n"
    ),
}


@pytest.mark.parametrize("plant", PLANTS, ids=list(PLANTS))
def test_the_scan_sees_a_scan_column_written_anywhere_else(plant: str, tmp_path: Path) -> None:
    router = tmp_path / "lemely" / "web" / "routers" / "planted.py"
    router.parent.mkdir(parents=True)
    router.write_text(textwrap.dedent(PLANTS[plant]))
    sites = scan_sites(tmp_path)
    assert sites, f"the scan missed a planted {plant}"
    assert {s[0] for s in sites} == {"lemely/web/routers/planted.py"}


def test_a_generations_own_page_crops_are_not_a_scan_write(tmp_path: Path) -> None:
    code = (
        "import sqlalchemy as sa\n"
        "def clear(session, MarkingGeneration):\n"
        "    session.execute(sa.update(MarkingGeneration).where(1).values(page_crops=sa.null()))\n"
    )
    path = tmp_path / "lemely" / "db" / "other.py"
    path.parent.mkdir(parents=True)
    path.write_text(code)
    assert scan_sites(tmp_path) == set()


def test_the_cloud_store_creates_an_object_only_if_none_exists() -> None:
    """``GcsStorageBackend.upload`` passes ``if_generation_match=0``: an existing key errors."""
    tree = ast.parse((ROOT / "lemely/io/storage_gcs.py").read_text())
    classes = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    upload = next(
        n
        for n in ast.walk(classes["GcsStorageBackend"])
        if isinstance(n, ast.FunctionDef) and n.name == "upload"
    )
    guarded = [
        kw.value.value
        for call in ast.walk(upload)
        if isinstance(call, ast.Call)
        for kw in call.keywords
        if kw.arg == "if_generation_match" and isinstance(kw.value, ast.Constant)
    ]
    assert guarded == [0]
