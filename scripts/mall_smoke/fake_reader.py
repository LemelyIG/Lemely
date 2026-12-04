"""A fake Anthropic SDK client for the M-ALL smoke dry run: no network, no spend.

It answers the two reader schemas the extraction stage sends, from ``truth.jsonl``:

* the legacy reader (``answers: [{question_id, answer, confidence}]``), and
* the label reader (``items: [label, answer, label, answer, ...]`` in reading order).

The replies are priced by the real adapter and the real ledger, so a dry run exercises the
same plumbing and cost accounting a live run does. ``wrong_every`` and ``drop_every`` make the
fake reader err in a known, countable way, which is how the scorer is shown to see errors.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

#: Tokens one page image is billed as, and tokens an output character is billed as.
IMAGE_TOKENS = 1_500
OUTPUT_CHARS_PER_TOKEN = 3


@dataclass(frozen=True)
class Noise:
    """Known mistakes for the fake reader: every Nth marked question, counted from 1.

    ``wrong_every``: a single mark is read as the next option. ``drop_every``: the writing is
    not reported at all (a missed mark). A question is left alone unless its number is a
    multiple of the setting; 0 turns the setting off.
    """

    wrong_every: int = 0
    drop_every: int = 0

    def apply(self, number: int, status: str, letters: list[str]) -> list[str]:
        """The letters the fake reader reports for question ``number``."""
        if status == "blank" or not letters:
            return []
        if self.drop_every and number % self.drop_every == 0:
            return []
        if self.wrong_every and number % self.wrong_every == 0 and status != "double":
            return ["ABCD"[("ABCD".index(letters[0]) + 1) % 4]]
        return letters


#: A reader that errs never (``FakeReader``'s default; ``Noise`` is frozen, so it is shared safely).
_NO_NOISE = Noise()


class _Stream:
    def __init__(self, message: object) -> None:
        self._message = message

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self._message


class _Files:
    """``anthropic.Anthropic().files``: ids come from a counter; nothing is stored."""

    def __init__(self) -> None:
        self.uploaded = 0
        self.deleted = 0
        self._lock = threading.Lock()

    def upload(self, **_: object) -> SimpleNamespace:
        with self._lock:
            self.uploaded += 1
            return SimpleNamespace(id=f"file_fake_{self.uploaded}")

    def delete(self, _file_id: str) -> None:
        with self._lock:
            self.deleted += 1


class _Messages:
    def __init__(self, owner: FakeReader) -> None:
        self._owner = owner

    def create(self, **kwargs: object) -> object:
        return self._owner.answer(kwargs)

    def stream(self, **kwargs: object) -> _Stream:
        return _Stream(self._owner.answer(kwargs))


class FakeReader:
    """Stands in for ``anthropic.Anthropic``; reads the paper named by ``current_paper``."""

    def __init__(self, truth: dict[str, list[dict[str, Any]]], *, noise: Noise = _NO_NOISE) -> None:
        self._truth = truth
        self.noise = noise
        self.current_paper: str | None = None
        self.messages = _Messages(self)
        self.files = _Files()
        #: (model, schema kind, image count) for every request, in order.
        self.requests: list[tuple[str, str, int]] = []
        self._lock = threading.Lock()

    def _rows(self) -> list[dict[str, Any]]:
        if self.current_paper is None or self.current_paper not in self._truth:
            raise AssertionError(f"FakeReader has no truth for paper {self.current_paper!r}")
        return sorted(self._truth[self.current_paper], key=lambda r: int(r["question_id"]))

    def _reported(self, row: dict[str, Any]) -> list[str]:
        return self.noise.apply(int(row["question_id"]), row["status"], list(row["chosen"]))

    def _legacy(self) -> str:
        answers = []
        for row in self._rows():
            letters = self._reported(row)
            if letters:
                answers.append(
                    {
                        "question_id": row["question_id"],
                        "answer": ", ".join(letters),
                        "confidence": 0.9,
                    }
                )
        return json.dumps({"answers": answers})

    def _stream(self) -> str:
        items: list[dict[str, Any]] = []
        for row in self._rows():
            page = int(row["page"]) - 1  # the reader counts pages from 0; the truth from 1
            items.append(
                {"type": "label", "page": page, "text": str(row["question_id"]), "kind": "printed"}
            )
            letters = self._reported(row)
            if letters:
                # As the live label reader is asked to: a description, and the final choice.
                items.append(
                    {
                        "type": "answer",
                        "page": page,
                        "answer": f"Ringed option {' and '.join(letters)}.",
                        "mcq_choice": letters[0] if len(letters) == 1 else "multiple",
                        "confidence": 0.9,
                        "placed_by": "position",
                    }
                )
        return json.dumps({"items": items})

    def answer(self, kwargs: dict[str, Any]) -> object:
        schema = kwargs.get("output_config", {}).get("format", {}).get("schema", {})
        properties = set(schema.get("properties", {}))
        content = kwargs["messages"][0]["content"]
        images = sum(1 for b in content if isinstance(b, dict) and b.get("type") == "image")
        if properties == {"answers"}:
            kind, text = "legacy", self._legacy()
        elif properties == {"items"}:
            kind, text = "stream", self._stream()
        else:
            raise AssertionError(f"FakeReader got a request with schema keys {sorted(properties)}")
        with self._lock:
            self.requests.append((str(kwargs["model"]), kind, images))
        prompt_chars = sum(
            len(b.get("text", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        ) + sum(len(str(b.get("text", ""))) for b in kwargs.get("system", []))
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=text)],
            stop_reason="end_turn",
            usage=SimpleNamespace(
                input_tokens=images * IMAGE_TOKENS + prompt_chars // 4,
                cache_read_input_tokens=0,
                cache_creation_input_tokens=0,
                output_tokens=len(text) // OUTPUT_CHARS_PER_TOKEN,
                output_tokens_details=SimpleNamespace(thinking_tokens=0),
                cache_creation=None,
            ),
        )
