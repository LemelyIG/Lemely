"""The label binder's model call, and what is done with its reply.

The reader is asked for one list, in reading order, of the question labels it sees and
the blocks of student writing (``LabelBinder.read``). It is never asked for a question
id, and nothing here gives one out: ``lemely.core.label_sequence.bind_stream`` decides
which question each block belongs to, and ``to_bound_read`` only turns what it decided
into the records the rest of the pipeline uses.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Literal, TypedDict, cast

import structlog
from pydantic import ConfigDict, ValidationError, create_model

from lemely.core.binding import SeenLabel, SeenWriting, StreamItem, UnboundWriting
from lemely.core.label_sequence import (
    CONTENT_DOUBTS,
    INFERENCE_DOUBTS,
    BoundLeaf,
    BoundStream,
    UnalignedReason,
)
from lemely.core.loose_schemas import MCQAnswer
from lemely.core.schemas import ExtractedAnswer, SourceBox
from lemely.io.extraction_coerce import (
    _coerce_answer_text,
    _coerce_box,
    _coerce_confidence,
    _coerce_page,
)
from lemely.io.prompts.label_binding import (
    LABEL_BINDING_SYSTEM_PROMPT,
    VERSION,
    build_label_binding_user_prompt,
    with_claude_boxes,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic.json_schema import JsonSchemaValue

    from lemely.core.binding import BindingStatus
    from lemely.core.loose_schemas import MarkScheme
    from lemely.io.binding.chunked_read import ChunkedLabelReader
    from lemely.io.gemini import GeminiClient, ImageUploads
    from lemely.io.rasterise import RasterisedPage

_KINDS = ("printed", "handwritten")
_PLACEMENTS = ("position", "arrow", "uncertain")
_JOIN_ANSWERS = "; "
_JOIN_WORKINGS = "\n"

#: The explicit non-letter values of ``mcq_choice``: no option left chosen, and two or more.
MCQ_BLANK = "blank"
MCQ_MULTIPLE = "multiple"
_MCQ_LETTERS = tuple(option.value for option in MCQAnswer)
#: What a ``mcq_choice`` that was there but not text is kept as. It is no option, so it is refused.
_MCQ_UNREADABLE = "unreadable"


def _nullable(schema: JsonSchemaValue) -> JsonSchemaValue:
    return {"anyOf": [schema, {"type": "null"}]}


# One item of the reply, as the model is told to write it. This is the strict half of the
# split ``lemely.io.answer_extraction`` uses for ``_RawExtractedAnswer``: the schema that
# is sent states every type, and the reply is read leniently (``_parse_item`` takes each
# item as a plain mapping), so one deviant value in one item costs that item and not the
# reply. The item is a mapping and not a pydantic class because nothing validates it as a
# whole. The descriptions are literals, so ``-OO`` cannot strip them.
_ITEM_SCHEMA: JsonSchemaValue = {
    "type": "object",
    "description": (
        "One thing on the script. A label item fills text and kind. An answer item fills "
        "answer, working_out, confidence and placed_by, and on a multiple-choice question "
        "mcq_choice."
    ),
    "properties": {
        "type": {"type": "string", "enum": ["label", "answer"]},
        "page": {"type": "integer"},
        "box": {"type": "array", "items": {"type": "integer"}},
        "text": _nullable({"type": "string"}),
        "kind": _nullable({"type": "string", "enum": list(_KINDS)}),
        "answer": _nullable({"type": "string"}),
        "working_out": _nullable({"type": "string"}),
        "confidence": _nullable({"type": "number", "minimum": 0.0, "maximum": 1.0}),
        "placed_by": _nullable({"type": "string", "enum": list(_PLACEMENTS)}),
        "mcq_choice": _nullable(
            {"type": "string", "enum": [*_MCQ_LETTERS, MCQ_BLANK, MCQ_MULTIPLE]}
        ),
    },
    "required": ["type", "page", "box"],
}


def _wire_schema(schema: JsonSchemaValue) -> None:
    """Replace the schema pydantic derives for the reply with the one the model is sent."""
    schema["properties"] = {"items": {"type": "array", "items": _ITEM_SCHEMA}}
    schema["required"] = ["items"]
    schema["description"] = (
        "Question labels and student writing as one list in reading order. No question ids."
    )


# The reply: one field, ``items``. It is ``list[object]`` so that each element is
# validated on its own in ``parse_stream_items``: a bare string or a ``null`` in the list
# costs that one item and not the reply. A reply whose ``items`` is not a list at all
# still fails the parse; there is nothing to salvage from it.
#
# Built with ``create_model`` and not a class statement: pydantic's mypy plugin gives
# every model class an ``Any``-typed initialiser, which this project's type gate allows
# only in modules listed for it in ``pyproject.toml``.
_StreamOutput = create_model(
    "_StreamOutput",
    __config__=ConfigDict(json_schema_extra=_wire_schema),
    items=(list[object], ...),
)


@dataclass(frozen=True, slots=True)
class StreamRead:
    """The reader's list as stream items, in the order it gave them.

    ``drops`` counts, by reason, every reply item that was left out or changed on the
    way in. Left out: ``malformed_item`` (not an object), ``unknown_type``,
    ``empty_label``, ``empty_answer`` (the reader reported no writing). Kept and
    repaired: ``repaired_page``, ``unreadable_answer``, ``answer_under_text`` (an
    answer item whose writing came under ``text``; see ``_parse_answer``).
    ``reindexed_one_based`` is 1 for a read whose pages were numbered from 1 and so were
    all shifted down (``_numbered_from_one``); it counts the read, not its items.
    """

    items: list[StreamItem]
    drops: dict[str, int]


@dataclass(frozen=True, slots=True)
class BoundRead:
    """A bound stream as the records the rest of the pipeline uses.

    ``answers`` holds one answer per aligned leaf that has writing, in paper order.
    ``review_ids`` are the ids of the answers that may hold someone else's writing.
    ``unplaced_labels`` is a count. ``drops`` is the ``StreamRead``'s. The other fields
    are ``BoundStream``'s, unchanged: among them ``unaligned_reasons``, why each
    unaligned leaf was not bound (one of ``label_sequence.UNALIGNED_REASONS`` per id),
    which is what lets a log line or a review reason tell a fault of the mark scheme
    from a label the reader missed.
    """

    answers: list[ExtractedAnswer]
    unbound: list[UnboundWriting]
    unaligned_ids: list[str]
    unplaced_labels: int
    inferred_numbers: list[str]
    listing_suspects: list[str]
    review_ids: list[str]
    drops: dict[str, int]
    unaligned_reasons: dict[str, UnalignedReason] = field(default_factory=dict)


class BoxKwargs(TypedDict, total=False):
    """The one keyword a Claude read adds to ``GeminiClient.generate_structured``."""

    box_convention: str


def box_contract(
    client: GeminiClient, system_prompt: str, *, model: str | None, task_tag: str | None
) -> tuple[str, BoxKwargs]:
    """``system_prompt`` for the model the call resolves to, and the call kwargs that go with it.

    On a ``claude-`` model the prompt asks for pixel boxes and the kwargs name the box
    version (``GeminiClient.generate_structured(box_convention=...)``); on any other
    model both are what they were, so a Gemini request and key do not move.
    """
    active = model if model is not None else client.model_for_tag(task_tag or "")
    prompt, version = with_claude_boxes(system_prompt, active)
    return prompt, ({} if version is None else {"box_convention": version})


def _usable_box(box: object, page: int | None, page_count: int) -> SourceBox | None:
    """``box`` on ``page`` as a ``SourceBox``, or ``None`` when either is unusable."""
    coords = _coerce_box(box)
    if coords is None or page is None or not 0 <= page < page_count:
        return None
    try:
        return SourceBox(page=page, box=coords)
    except ValidationError:
        return None


def _read_text(value: object) -> tuple[str | None, bool]:
    """``value`` as text, and whether it was there but could not be read as text.

    ``None`` and a blank string are no text and nothing lost. A list, an object, a
    boolean, or a number with no finite text is something the reader reported and this
    code cannot read.
    """
    if value is None:
        return None, False
    try:
        text, _ = _coerce_answer_text(value)
    except ValueError:  # an integer with more digits than Python will print
        text = None
    if text is None:
        return None, True
    return (text if text.strip() else None), False


def _confidence(value: object) -> float:
    """``value`` as a legibility score from 0 to 1; 0.0 for anything that is not one."""
    try:
        return _coerce_confidence(value)[0]
    except OverflowError:  # an integer too large to be a float
        return 0.0


def _read_choice(value: object) -> str | None:
    """``value`` as the reader's ``mcq_choice``: a letter, ``blank``, ``multiple``, or as given.

    ``None`` and blank text are no choice. Case and white space are not told apart for the
    three kinds of value the schema offers. Anything else is kept as the reader wrote it
    (``"E"``, ``"ringed D"``), and a value that is not text is kept as ``"unreadable"``:
    ``_final_choice`` checks the choice against the question's options, and neither is one.
    """
    text, unread = _read_text(value)
    if unread:
        return _MCQ_UNREADABLE
    if text is None:
        return None
    text = text.strip()
    if text.casefold() in (MCQ_BLANK, MCQ_MULTIPLE):
        return text.casefold()
    return text.upper() if text.upper() in _MCQ_LETTERS else text


def _parse_label(
    raw: dict[object, object], page: int, box: list[int] | None
) -> tuple[SeenLabel | None, list[str]]:
    text, _ = _read_text(raw.get("text"))
    if text is None:
        return None, ["empty_label"]
    kind = raw.get("kind")
    handwritten = isinstance(kind, str) and kind.strip().lower() == "handwritten"
    return (
        SeenLabel(
            page=page,
            text=text.strip(),
            kind="handwritten" if handwritten else "printed",
            box=box,
        ),
        [],
    )


def _parse_answer(
    raw: dict[object, object], page: int, box: list[int] | None, *, page_repaired: bool
) -> tuple[SeenWriting | None, list[str]]:
    """An answer item as a block of writing, or ``None`` when it reports no writing.

    The reply's item schema is flat: ``text``, the field a label's text goes in, is a
    valid field on an answer item too, and the reader now and then puts an answer's
    writing there and leaves ``answer`` empty (8 answer items in 6 of 18 stored
    readings of one script). That is writing the reader saw, so an answer item with no
    ``answer`` takes its ``text`` as the answer, placed as the reader placed it, and is
    counted as ``answer_under_text``: a repair, not an item lost, so it fails no paper.
    ``text`` beside an ``answer`` is not read: some replies carry both types' fields on
    every item, and the answer is then in ``answer``.
    """
    answer, answer_unread = _read_text(raw.get("answer"))
    working_out, working_unread = _read_text(raw.get("working_out"))
    under_text = False
    if answer is None and not answer_unread:
        answer, answer_unread = _read_text(raw.get("text"))
        under_text = answer is not None
    unreadable = answer_unread or working_unread
    # A choice with no description is still a mark the reader saw, so it is kept.
    mcq_choice = _read_choice(raw.get("mcq_choice"))
    if answer is None and working_out is None and mcq_choice is None and not unreadable:
        return None, ["empty_answer"]  # the reader reported no writing here

    placement = raw.get("placed_by")
    placed_by: Literal["position", "arrow", "uncertain"] = "uncertain"
    # Writing that was reported but cannot be read, or whose page is a guess, is kept so
    # that its part is never taken for one left blank. It is not trusted to a leaf.
    if not (unreadable or page_repaired):
        if placement == "position":
            placed_by = "position"
        elif placement == "arrow":
            placed_by = "arrow"
    return (
        SeenWriting(
            page=page,
            answer=answer or "",
            working_out=working_out,
            confidence=_confidence(raw.get("confidence")),
            box=box,
            placed_by=placed_by,
            mcq_choice=mcq_choice,
        ),
        [
            *(["unreadable_answer"] if unreadable else []),
            *(["answer_under_text"] if under_text else []),
        ],
    )


def _parse_item(
    raw: object, page_count: int, last_page: int, *, one_based: bool = False
) -> tuple[StreamItem | None, list[str]]:
    """One reply item as a stream item, and every reason it was dropped or repaired.

    The item is read by its ``type``. Fields of the other type, and any field the reader
    added, are not read, with one exception: the ``text`` of an answer item that has no
    ``answer`` (``_parse_answer``). An item that is recognisably a label or an answer is kept
    whatever its ``page``: order is the binding evidence, so a bad page takes
    ``last_page`` and loses its box, which means nothing on a guessed page. With
    ``one_based`` (``_numbered_from_one``) the page is the reader's page less one, and
    that is not a repair.
    """
    if not isinstance(raw, dict):
        return None, ["malformed_item"]
    item_type = raw.get("type")
    item_type = item_type.strip().lower() if isinstance(item_type, str) else None
    if item_type not in ("label", "answer"):
        return None, ["unknown_type"]

    shift = 1 if one_based else 0
    page = _coerce_page(raw.get("page"), page_count + shift)
    if page is not None:
        page -= shift
    page_repaired = page is None
    if page is None:
        page = last_page
    # Boxes take no part in binding, so a bad one never costs the item.
    usable = None if page_repaired else _usable_box(raw.get("box"), page, page_count)
    box = usable.box if usable is not None else None

    item: StreamItem | None
    if item_type == "label":
        item, reasons = _parse_label(raw, page, box)
    else:
        item, reasons = _parse_answer(raw, page, box, page_repaired=page_repaired)
    if item is not None and page_repaired:
        reasons = ["repaired_page", *reasons]
    return item, reasons


# Items on the last page number needed before a read counts as numbered from 1. No item on
# page 0 is the normal state (page 0 is usually an unlabelled cover), so it proves nothing
# alone, and one stray item on page ``page_count`` stays a per-item repair. A real 1-based
# read had 14 items there (.superpowers/sdd/binding-investigation.md, 3 of 22 reads).
_MIN_ONE_BASED_TAIL_ITEMS = 2


def _numbered_from_one(raw_items: list[object], page_count: int) -> bool:
    """Whether the reader numbered the pages from 1, shifting the whole read by one.

    Evidence of a shift, all of it needed: no item on page 0; at least
    ``_MIN_ONE_BASED_TAIL_ITEMS`` items on page ``page_count`` (a page that does not exist
    counting from 0); and every item after the first one on that page is on it too, so those
    items are the tail of the stream. Earlier backtracks in the read are allowed: a shifted
    read still places an odd item a page early. One stray item on the last page leaves the
    rest of the read on page 0 and up, so it is not a shifted count.
    Evidence: 3 of 22 full-script reads of one 19-page script were numbered 1..19
    (.superpowers/sdd/binding-investigation.md).
    """
    known = [
        page
        for raw in raw_items
        if isinstance(raw, dict)
        and (page := _coerce_page(raw.get("page"), page_count + 1)) is not None
    ]
    if 0 in known or known.count(page_count) < _MIN_ONE_BASED_TAIL_ITEMS:
        return False
    tail = known[known.index(page_count) :]
    return all(page == page_count for page in tail)


def parse_stream_items(raw_items: list[object], *, page_count: int) -> StreamRead:
    """Turn the reply's ``items`` into stream items, one at a time and in order.

    Writing the reader reported is never left out: an answer item is dropped only when
    it holds no writing at all. An item that had to be repaired to be kept is counted
    in ``drops`` like one that was dropped, so nothing is changed silently. Dropping a
    label is the same as the reader missing it, which the binding is built to survive.

    A read numbered from 1 (``_numbered_from_one``) is shifted by one as a whole, before
    any item is repaired, and counted once as ``reindexed_one_based``: the order was
    right and only the count was off, so nothing is demoted. It is logged as
    ``binding_read_reindexed``.
    """
    if not isinstance(raw_items, list):
        raise TypeError(f"the reply's items must be a list, not {type(raw_items).__name__}")
    items: list[StreamItem] = []
    drops: dict[str, int] = {}
    last_page = 0
    one_based = _numbered_from_one(raw_items, page_count)
    if one_based:
        drops["reindexed_one_based"] = 1
        structlog.get_logger().bind(component="label_binder").warning(
            "binding_read_reindexed", pages=page_count, items=len(raw_items)
        )
    for raw in raw_items:
        item, reasons = _parse_item(raw, page_count, last_page, one_based=one_based)
        if item is not None:
            items.append(item)
            last_page = item.page
        for reason in reasons:
            drops[reason] = drops.get(reason, 0) + 1
    return StreamRead(items=items, drops=drops)


class LabelBinder:
    """Asks the model for the reading-order list of labels and writing on a script."""

    def __init__(self, client: GeminiClient, *, chunked: ChunkedLabelReader | None = None) -> None:
        self._client = client
        self._chunked = chunked

    def read(
        self,
        pages: list[RasterisedPage],
        mark_scheme: MarkScheme,
        *,
        uploads: ImageUploads,
        model: str | None = None,
        media_resolution: str = "high",
        extra_cache_key: str,
        task_tag: str = "extraction",
        cache_mode: Literal["read_write", "bypass", "refresh"] | None = None,
    ) -> StreamRead:
        """Read every page in one call and return the list the model gave.

        ``model`` overrides the configured extraction model. ``cache_mode`` is passed on
        to the call when given (a stub read is repeated under its own cache key,
        ``"bypass"`` when the run bypasses); the chunked reader never reads its cache.
        ``task_tag`` picks the call's thinking level and the cost bucket it is counted in.
        A cost-ceiling or service error from the call is not caught here. A script the
        chunked reader applies to (a claude- model, pages over the token budget at the floor)
        is read as an overview plus chunks instead.
        """
        if self._chunked is not None and self._chunked.applies(pages, model):
            if self._chunked.tier_guard:
                structlog.get_logger().bind(component="label_binder").warning(
                    "claude_tier_guard", pages=len(pages), model=model, tag=task_tag
                )
            return self._chunked.read(
                pages,
                mark_scheme,
                model=cast("str", model),
                media_resolution=media_resolution,
                extra_cache_key=extra_cache_key,
                task_tag=task_tag,
            )
        system_prompt, box_kwargs = box_contract(
            self._client, LABEL_BINDING_SYSTEM_PROMPT, model=model, task_tag=task_tag
        )
        call = partial(
            self._client.generate_structured,
            system_prompt=system_prompt,
            user_prompt=build_label_binding_user_prompt(mark_scheme, page_count=len(pages)),
            image_parts=[page.png_bytes for page in pages],
            image_uploads=uploads,
            media_resolution=media_resolution,
            response_schema=_StreamOutput,
            prompt_version=VERSION,
            model=model,
            extra_cache_key=extra_cache_key,
            task_tag=task_tag,
            **box_kwargs,
        )
        # ``cache_mode`` is named only when set, so a read that is not a repeat sends the
        # call it always did.
        raw = call() if cache_mode is None else call(cache_mode=cache_mode)
        return parse_stream_items(raw.model_dump()["items"], page_count=len(pages))

    def cache_key(
        self,
        pages: list[RasterisedPage],
        mark_scheme: MarkScheme,
        *,
        model: str | None = None,
        media_resolution: str = "high",
        extra_cache_key: str,
        task_tag: str = "extraction",
    ) -> str:
        """The key the reply of the ``read`` these arguments make is cached under.

        What a caller keeps of a read it may have to forget (``GeminiClient.forget_cached``):
        the next run on a script whose paper was held, before or after its answers were
        marked, or whose job failed, must look at it again and not be handed the same
        list. The arguments that decide the key are the same as ``read``'s, in the same
        form.
        """
        system_prompt, box_kwargs = box_contract(
            self._client, LABEL_BINDING_SYSTEM_PROMPT, model=model, task_tag=task_tag
        )
        return self._client.structured_cache_key(
            system_prompt=system_prompt,
            user_prompt=build_label_binding_user_prompt(mark_scheme, page_count=len(pages)),
            image_parts=[page.png_bytes for page in pages],
            media_resolution=media_resolution,
            response_schema=_StreamOutput,
            prompt_version=VERSION,
            model=model,
            extra_cache_key=extra_cache_key,
            task_tag=task_tag,
            **box_kwargs,
        )


def _source_box(writings: list[SeenWriting], page_count: int) -> SourceBox | None:
    """The union of the usable boxes on the first writing's page, or ``None``.

    The reader's boxes are unreliable by measurement (the first go/no-go measurement
    found one to six label boxes out of place in five of ten runs), which is why they
    take no part in binding: only the
    order of the list does. The box that leaves here as ``source_box`` feeds two
    things and nothing else: the crop re-read of a low-confidence answer, and the crop
    a teacher is shown. A box that is out of place therefore gives a re-read of the
    wrong patch of the page (a false "re-read disagrees" flag, or with
    ``grading.reread_substitution`` on, text chosen by where the box fell) and a
    wrong crop on the teacher's screen. It cannot move an answer to another question.
    """
    page = writings[0].page
    boxes = [
        usable.box
        for writing in writings
        if writing.page == page
        and (usable := _usable_box(writing.box, page, page_count)) is not None
    ]
    if not boxes:
        return None
    return SourceBox(
        page=page,
        box=[
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        ],
    )


def _status(leaf: BoundLeaf) -> BindingStatus:
    """``"unverified"`` when the leaf may hold someone else's writing.

    The two classes of doubt are ``label_sequence``'s, read from there and copied
    nowhere. A content doubt (``CONTENT_DOUBTS``) says the leaf may hold writing that
    is not its own, or lack some that is: unverified. An inference doubt
    (``INFERENCE_DOUBTS``: the leaf's question number was not seen and was inferred
    from strong evidence) says nothing against what the leaf holds. A doubt of neither
    class counts against the leaf: an unknown doubt must not pass.
    """
    if any(doubt in CONTENT_DOUBTS for doubt in leaf.doubts):
        return "unverified"
    if all(doubt in INFERENCE_DOUBTS for doubt in leaf.doubts):
        return "verified"
    return "unverified"


def _final_choice(writings: list[SeenWriting], options: frozenset[str]) -> str | None:
    """A multiple-choice leaf's final answer from its blocks' ``mcq_choice``, or ``None``.

    The answer is one letter of ``options``, ``MCQ_MULTIPLE`` or ``""`` (blank). Nothing
    is worked out from what the reader described: a block with no ``mcq_choice`` counts
    only when its ``answer`` is already a bare option letter. ``None`` says the choice
    cannot be taken as given, so the leaf keeps the text the reader wrote and the marker
    refuses it ("invalid MCQ answer"), which sends it to review with no mark. That is
    any block whose choice is not one of ``options``, ``blank`` or ``multiple`` (or that
    has none and is no bare letter), and a lettered block beside a ``blank`` one: the
    reader's own blocks disagree on whether anything was chosen.
    """
    letters: set[str] = set()
    blank = multiple = False
    for writing in writings:
        choice = writing.mcq_choice
        if choice is None:
            bare = writing.answer.strip().upper()
            choice = bare if bare in options else None
        if choice in options:
            letters.add(choice)
        elif choice == MCQ_MULTIPLE:
            multiple = True
        elif choice == MCQ_BLANK:
            blank = True
        else:
            return None
    if multiple or len(letters) > 1:
        return MCQ_MULTIPLE
    if letters:
        return None if blank else next(iter(letters))
    return ""


def _to_answer(
    leaf: BoundLeaf, page_count: int, options: frozenset[str] | None = None
) -> ExtractedAnswer:
    """The leaf's blocks as one answer.

    On a multiple-choice leaf (``options`` given) the answer is the validated final choice
    (``_final_choice``) and what the reader described goes to ``working_out``, as evidence
    for a teacher, never read by code. Anything else joins the blocks as written.
    """
    answers = [w.answer for w in leaf.writings if w.answer.strip()]
    workings = [w.working_out for w in leaf.writings if w.working_out and w.working_out.strip()]
    final = None if options is None else _final_choice(leaf.writings, options)
    if final is not None:
        workings = [
            text
            for w in leaf.writings
            for text in (w.answer, w.working_out)
            if text and text.strip() and text.strip().upper() != final
        ]
    return ExtractedAnswer(
        question_id=leaf.question_id,
        answer=_JOIN_ANSWERS.join(answers) if final is None else final,
        confidence=min(_confidence(w.confidence) for w in leaf.writings),
        source_box=_source_box(leaf.writings, page_count),
        working_out=_JOIN_WORKINGS.join(workings) if workings else None,
        binding_source="label",
        binding_status=_status(leaf),
        label_seen=leaf.label_seen,
    )


def to_bound_read(
    bound: BoundStream,
    *,
    page_count: int,
    drops: dict[str, int],
    mcq_options: Mapping[str, frozenset[str]] | None = None,
) -> BoundRead:
    """Turn a bound stream into answers. It only converts: no id is assigned here.

    An aligned leaf with writing becomes one answer, with the id ``bind_stream`` gave
    the leaf. An aligned leaf with no writing is a blank answer and becomes nothing.
    Unbound writing stays unbound. ``drops`` is the ``StreamRead.drops`` of the read the
    stream was bound from, carried along so that it can be reported with the answers.
    ``mcq_options`` maps the id of each multiple-choice leaf to its option letters
    (``binding_gate.mcq_option_letters``); the answer of such a leaf is its validated
    final choice (``_to_answer``).
    """
    options = mcq_options or {}
    answers = [
        _to_answer(leaf, page_count, options.get(leaf.question_id))
        for leaf in bound.leaves
        if leaf.writings
    ]
    return BoundRead(
        answers=answers,
        unbound=list(bound.unbound),
        unaligned_ids=list(bound.unaligned_ids),
        unplaced_labels=len(bound.unplaced_labels),
        inferred_numbers=list(bound.inferred_numbers),
        listing_suspects=list(bound.listing_suspects),
        review_ids=[a.question_id for a in answers if a.binding_status == "unverified"],
        drops=dict(drops),
        unaligned_reasons=dict(bound.unaligned_reasons),
    )
