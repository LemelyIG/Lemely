# U6 progress (remove before merge)

- #303: already fixed on develop by PR #416 (merged 2026-12-07 into develop, so "Fixes #303" never closed it). Verified: sanitise_avatar_bytes names bytes from their header, opens with the one declared plugin, caps pixels from the header before decode; tests/test_web_avatar_upload.py passes.
- #292: _check_opened refuses doc.needs_pass as uncheckable; memory failures re-raised in both handlers and in the pdfium counters.
- #295: every handler in pdf_canonical.py re-raises MemoryError and sandbox._is_allocation_failure matches.
- Targeted tests: 755 passed (11 files). pre-commit --all-files green (mypy, pyright).
