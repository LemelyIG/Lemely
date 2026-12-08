"""Entry point: ``python -I scripts/synthcap/run.py plan|render ...``.

``-I`` keeps the working directory and PYTHON* variables off the import path, because the
generator reads fetched PDFs. This launcher adds exactly one path, the repository root that
contains this file, so the package imports as ``scripts.synthcap`` and nothing else is trusted.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    from scripts.synthcap.build import main

    raise SystemExit(main())
