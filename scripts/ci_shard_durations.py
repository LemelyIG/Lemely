"""Regenerate tests/shard_durations.json from pytest junit XML files.

CI shards the suite by balancing these per-file durations (tests/conftest.py). Each CI
test job uploads a ``junit-<python>-<shard>.xml`` artifact; download them and run:

    gh run download <run-id> -p 'junit-3.14-*' -D /tmp/junit
    python scripts/ci_shard_durations.py /tmp/junit

Durations are the summed per-test times of each file (setup, call and teardown, as pytest
reports them). Only relative size matters, so they need not come from the current CI
runner. A file that is missing here is given the mean weight, so the file may be stale.
"""

from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "shard_durations.json"


def _file_of(classname: str) -> str | None:
    """Map a junit ``classname`` (``tests.pkg.test_x.TestY``) to its repo-relative file."""
    parts = classname.split(".")
    while parts:
        candidate = "/".join(parts) + ".py"
        if (ROOT / candidate).is_file():
            return candidate
        parts.pop()
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    totals: dict[str, float] = defaultdict(float)
    unmapped = 0
    for xml in sorted(Path(argv[1]).rglob("*.xml")):
        for case in ET.parse(xml).getroot().iter("testcase"):  # noqa: S314 - our own CI artifacts
            file = _file_of(case.get("classname", ""))
            if file is None:
                unmapped += 1
                continue
            totals[file] += float(case.get("time", 0))
    if not totals:
        print("no testcases found", file=sys.stderr)
        return 1
    rounded = {f: round(t, 2) for f, t in sorted(totals.items())}
    OUT.write_text(json.dumps(rounded, indent=1) + "\n")
    total = sum(rounded.values())
    heaviest = sorted(rounded.items(), key=lambda kv: -kv[1])[:5]
    print(f"{len(rounded)} files, {total / 60:.1f} min summed, {unmapped} unmapped testcases")
    for file, secs in heaviest:
        print(f"  {secs / 60:5.1f} min  {file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
