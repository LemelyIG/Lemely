"""The AI read is offline only: nothing under ``lemely/`` may import it (design §1, test 14).

The two modules that are the read itself may name each other; every other file under ``lemely/``
may not import ``lemely.io.ai_read`` or ``lemely.io.prompts.ai_read``, by any import form or by a
dotted-path string (``importlib.import_module``), and the parser chain does not mention it.
"""

from __future__ import annotations

import ast
from pathlib import Path

_LEMELY = Path(__file__).resolve().parents[1] / "lemely"
_OWNERS = frozenset({Path("io/ai_read.py"), Path("io/prompts/ai_read.py")})
_TARGETS = ("lemely.io.ai_read", "lemely.io.prompts.ai_read")


def _names_ai_read(tree: ast.AST) -> list[int]:
    """Lines that import the AI read module, or name it in a string."""
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(alias.name in _TARGETS for alias in node.names):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            module = ("." * node.level) + (node.module or "")
            imported = {f"{module}.{alias.name}".lstrip(".") for alias in node.names}
            relative = node.level > 0 and (
                module.endswith("ai_read") or any(n.endswith("ai_read") for n in imported)
            )
            if (
                module in _TARGETS
                or relative
                or any(name in _TARGETS for name in imported)
                or any(name.endswith(".ai_read") and name.startswith("lemely") for name in imported)
            ):
                lines.append(node.lineno)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and any(target in node.value for target in _TARGETS)
        ):
            lines.append(node.lineno)
    return lines


def scan(root: Path) -> list[str]:
    """``path:line`` of every file under ``root`` (a ``lemely`` tree) that names the AI read."""
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        relative = path.relative_to(root)
        if relative in _OWNERS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += [f"{relative}:{line}" for line in _names_ai_read(tree)]
    return found


def test_nothing_under_lemely_imports_the_ai_read() -> None:
    assert scan(_LEMELY) == []


def test_the_parser_chain_does_not_mention_the_ai_read() -> None:
    for name in ("parsers.py", "scheme_parse.py", "fin4_scheme_parser.py"):
        source = (_LEMELY / "io" / name).read_text(encoding="utf-8")
        assert "ai_read" not in source, name


def test_the_scan_goes_red_on_a_planted_import(tmp_path: Path) -> None:
    planted = (
        "from lemely.io import ai_read\n",
        "from lemely.io.ai_read import read_cell\n",
        "import lemely.io.ai_read\n",
        "from lemely.io.prompts import ai_read\n",
        "from .ai_read import read_cell\n",
        "import importlib\nimportlib.import_module('lemely.io.ai_read')\n",
    )
    for number, text in enumerate(planted):
        tree = tmp_path / str(number) / "lemely"
        (tree / "io").mkdir(parents=True)
        (tree / "io" / "parsers.py").write_text(text)
        assert scan(tree) != [], text


def test_the_scan_passes_a_tree_without_the_import(tmp_path: Path) -> None:
    (tmp_path / "io").mkdir()
    (tmp_path / "io" / "parsers.py").write_text("from lemely.io import gemini\n")
    (tmp_path / "io" / "ai_read.py").write_text("from lemely.io.prompts import ai_read\n")
    assert scan(tmp_path) == []
