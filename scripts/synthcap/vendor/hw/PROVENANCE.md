# Provenance of `vendor/hw/`

Vendored (copied, not imported) handwriting renderer for the synthcap generator.

- Origin path: `scripts/synth_written/hw/` on branch `origin/eval/synthetic-written`
- Origin commit: `a0e0a0f8`
- Copied: 2026-12-08, with `git show a0e0a0f8:scripts/synth_written/hw/<file>`
- Licence of the code: this repository's. The font files are not here: `fonts.cache_dir()` points
  at the per-user cache (`~/.cache/lemely-synth/fonts/`, or `$LEMELY_SYNTH_FONT_CACHE`) and each
  font is pinned by sha256 in `fonts.lock.json`. Nothing is downloaded by this package at import
  or render time.

## sha256 of each original file (at `a0e0a0f8`, before any change)

| file | sha256 |
| --- | --- |
| `fonts.py` | 287031e9d875976f93c83b5cbd95126c1249afb50142e7e8d0ed8fc9c4153985 |
| `ink.py` | c8e14c016021697ec2c40555e2297df0d1fde68e3fc47c8f97843a5f8cd74632 |
| `pen.py` | dae72cb69af6a1ef19e408f49bd6fe9952cd85ceb857a1d73a3b2bed4e5bcf25 |
| `persona.py` | 70d0458260bfa66e65662d25f560f0910fad306779885859b03a55c57761261e |
| `render.py` | 4ea2792759ca063f463e130a4983b795657ac6ca394743b329151d22506e1eb8 |
| `strokes.py` | bde0160bde1a61f9cf4d983b65175ad0caacaf2fdfb9aaded27d6d812f107df8 |
| `symbols.py` | 4bcb188a5bd73b1a98de7230237fb1f5bb54e41e6231188877dc9f96e8bc9f42 |
| `fonts.lock.json` | 6475ebb1031a4e69aa898ada8c4ec78c046372e7af57226bab1176133c9b33a7 |

`tests/test_synthcap_theory_ink.py::test_provenance_lists_the_true_sha256_of_every_original`
reverses the import rewrite below on each vendored file and checks it hashes to the value in
this table, so any other edit makes that test fail.

## Every change made

1. Imports rewritten from absolute to package-relative (the only edit to any `.py` file):
   - `persona.py`: `from scripts.synth_written.hw import fonts` -> `from . import fonts`
   - `render.py`: `from scripts.synth_written.hw import ink` -> `from . import ink`;
     `from scripts.synth_written.hw.strokes import ...` -> `from .strokes import ...`;
     `from scripts.synth_written.hw.persona import WriterPersona` (under `TYPE_CHECKING`) ->
     `from .persona import WriterPersona`
   - `strokes.py`: `from scripts.synth_written.hw import fonts, symbols` -> `from . import fonts, symbols`;
     the `TYPE_CHECKING` import of `WriterPersona` likewise
   - `pen.py`: `from scripts.synth_written.hw import ink, render` -> `from . import ink, render`;
     the `TYPE_CHECKING` import of `WriterPersona` likewise
   - `fonts.py`, `ink.py`, `symbols.py`, `fonts.lock.json`: byte-identical to the originals.
2. Added `__init__.py` (one docstring line). The origin directory had none (a namespace package).
3. Added this file.

Left as they were, on purpose: the usage text in the `fonts.py` docstring and its `argparse`
`prog` still name `scripts/synth_written/hw/fonts.py` (the origin path), and `fonts.py` keeps its
`fetch`/`verify` command line. That command line is not used by synthcap and must not be run
without approval; the fonts are already in the cache.
