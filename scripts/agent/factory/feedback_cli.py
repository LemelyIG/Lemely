"""`feedback` CLI: nightly classification, owner labelling sample and its precision score.

The classifier is dry-run by default (it only reports what is pending); `--live` calls the
model and writes the index. Labelling shows the owner their own redacted turns in the
terminal and stores ids and classes only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

from . import feedback as fb
from . import feedback_classify as cl

EGRESS = (
    "note: --live sends each pending turn's redacted text (first 1000 chars) to the local magpie "
    "gateway, which forwards it to the upstream model provider behind group plan-first-low"
)
TARGET_PRECISION = 0.90
SAMPLE_SIZE = 100


def labels_path(directory: Path) -> Path:
    return directory / "labels.jsonl"


def read_labels(directory: Path) -> dict[str, str]:
    """Owner labels by event id; a later line for the same id wins."""
    found: dict[str, str] = {}
    try:
        lines = labels_path(directory).read_text(encoding="utf-8").splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(row, dict)
            and row.get("label") in cl.CLASSES
            and isinstance(row.get("event_id"), str)
        ):
            found[row["event_id"]] = row["label"]
    return found


def read_sample(directory: Path) -> list[str]:
    try:
        ids = json.loads((directory / "sample.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


def make_sample(directory: Path, size: int = SAMPLE_SIZE, seed: int = 1) -> list[str]:
    """Pick `size` random event ids (kept if a sample already exists, so labelling can resume)."""
    existing = read_sample(directory)
    if existing:
        return existing
    ids = sorted(e["event_id"] for e in cl.read_events(directory) if e.get("text"))
    random.Random(seed).shuffle(ids)  # noqa: S311 - a reproducible sample, not a secret
    chosen = ids[:size]
    fb.private_dir(directory)
    path = directory / "sample.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(chosen, handle)
    return chosen


def label_sample(
    directory: Path,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> int:
    """Walk the owner through unlabelled sample turns; returns how many were labelled."""
    sample, done = read_sample(directory), read_labels(directory)
    by_id = {e["event_id"]: e for e in cl.read_events(directory)}
    menu = "  ".join(f"[{key}] {name}" for key, name in cl.LABEL_KEYS.items())
    count = 0
    for event_id in sample:
        if event_id in done or event_id not in by_id:
            continue
        turn = by_id[event_id]["text"]
        show(
            f"\n--- {len(done) + count + 1}/{len(sample)} ---\n{turn}\n\n{menu}  [s] skip  [x] stop"
        )
        while True:
            answer = ask("label> ").strip().lower()
            if answer in cl.LABEL_KEYS or answer in ("s", "x"):
                break
        if answer == "x":
            break
        if answer == "s":
            continue
        row = json.dumps(
            {"event_id": event_id, "label": cl.LABEL_KEYS[answer], "ts": int(time.time())}
        )
        fb.append_line(labels_path(directory), row)
        count += 1
    return count


def score(owner: Mapping[str, str], predicted: Mapping[str, str | None]) -> dict[str, Any]:
    """Agreement of classifier labels with owner labels on turns both have.

    `precision` is the share of classified turns whose class matches the owner's (micro
    average); `per_class` gives precision (right among predicted) and recall (found among
    owner-labelled) for each class.
    """
    pairs = [(owner[i], predicted[i]) for i in owner if predicted.get(i)]
    right = sum(1 for want, got in pairs if want == got)
    per_class: dict[str, dict[str, float | None]] = {}
    for name in cl.CLASSES:
        said = [want for want, got in pairs if got == name]
        truth = [got for want, got in pairs if want == name]
        per_class[name] = {
            "precision": (said.count(name) / len(said)) if said else None,
            "recall": (truth.count(name) / len(truth)) if truth else None,
        }
    precision = right / len(pairs) if pairs else 0.0
    return {
        "labelled": len(pairs),
        "precision": round(precision, 4),
        "per_class": per_class,
        "enough": len(pairs) >= SAMPLE_SIZE,
        "passes": len(pairs) >= SAMPLE_SIZE and precision >= TARGET_PRECISION,
    }


def classify_command(args: argparse.Namespace, classifier: cl.Classifier | None = None) -> int:
    directory = Path(fb.feedback_dir())
    events = list(cl.read_events(directory))
    if not args.live:
        print(f"dry-run: {len(events)} events in the ledger; pass --live to index and classify")
        print(EGRESS)
        return 0
    print(EGRESS)
    db = cl.open_db(args.db or cl.default_db())
    try:
        added = cl.sync_index(db, events)
        labelled = cl.classify_pending(
            db, directory, classifier or cl.MagpieClassifier(), limit=args.limit
        )
    finally:
        db.close()
    print(f"indexed {added} new events, classified {labelled}")
    return 0


def label_command(args: argparse.Namespace) -> int:
    directory = Path(fb.feedback_dir())
    if args.action == "sample":
        print(f"sample of {len(make_sample(directory, args.n, args.seed))} turns ready")
    elif args.action == "run":
        print(f"labelled {label_sample(directory)} turns")
    else:
        db = cl.open_db(args.db or cl.default_db())
        with contextlib.closing(db):
            predicted = dict(db.execute("SELECT event_id, turn_class FROM feedback_index"))
        owner = read_labels(directory)
        result = score(owner, predicted)
        print(json.dumps(result, indent=2))
        return 0 if result["passes"] else 1
    return 0


def stats_command(_: argparse.Namespace) -> int:
    directory = Path(fb.feedback_dir())
    counts: dict[str, int] = {}
    for event in cl.read_events(directory):
        counts[event.get("agent", "?")] = counts.get(event.get("agent", "?"), 0) + 1
    print(
        json.dumps(
            {
                "events": sum(counts.values()),
                "by_agent": counts,
                "owner_labels": len(read_labels(directory)),
            }
        )
    )
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="feedback", description=__doc__)
    sub = top.add_subparsers(dest="command", required=True)
    cap = sub.add_parser("capture", help="hook entry: read a native hook payload on stdin")
    cap.add_argument("agent", choices=fb.AGENTS)
    cls = sub.add_parser(
        "classify", help="nightly: index new turns and label them (dry-run unless --live)"
    )
    cls.add_argument(
        "--live",
        action="store_true",
        help="really index and classify; sends redacted turn text upstream via magpie",
    )
    cls.add_argument("--limit", type=int, default=200)
    cls.add_argument("--db")
    lab = sub.add_parser("label", help="build and score the owner-labelled sample")
    lab.add_argument("action", choices=("sample", "run", "score"))
    lab.add_argument("--n", type=int, default=SAMPLE_SIZE)
    lab.add_argument("--seed", type=int, default=1)
    lab.add_argument("--db")
    sub.add_parser("stats", help="counts only, no text")
    return top


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "capture":
        return fb.hook(args.agent)
    handlers = {"classify": classify_command, "label": label_command, "stats": stats_command}
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
