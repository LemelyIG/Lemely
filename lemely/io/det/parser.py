"""Deterministic CAIE mark-scheme PDF parser — orchestrator.

Wires together all pipeline stages into ``DeterministicMarkSchemeParser``.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import takewhile
from typing import TYPE_CHECKING, Any

import structlog
from pydantic import ValidationError

from lemely.core.loose_schemas import (
    MarkScheme,
    MarkSchemeMetadata,
    MathMarkType,
    PaperType,
    Question,
)
from lemely.io.det import gmp as _gmp
from lemely.io.det import metadata as _meta
from lemely.io.det import reconcile as _reconcile
from lemely.io.det.columns import (
    CANONICAL_LAYOUT,
    EMBEDDED_LAYOUT,
    ColumnLayout,
    detect_columns,
    header_layout,
    normalise_row,
)
from lemely.io.det.marks import parse_marks_cell
from lemely.io.det.mcq import MCQParseDiagnostics, parse_mcq_tables
from lemely.io.det.profiles import get_profile
from lemely.io.det.refusals import StructureRefusal, locate_pages
from lemely.io.det.rows import GRID_MARK, build_questions
from lemely.io.det.tables import (
    ExtractedTable,
    select_tables_with_emphasis,
    select_tables_with_pages,
)
from lemely.runtime.config import DetParserSettings
from lemely.runtime.errors import ParseError

if TYPE_CHECKING:
    from pathlib import Path

log = structlog.get_logger(__name__)


class DeterministicMarkSchemeParser:
    """Parse a CAIE mark-scheme PDF to ``MarkScheme`` without Gemini API calls.

    Raises ``ParseError`` when:
    - The document contains question types that require AI assistance
      (levels-based, indicative-content, image-only pages).
    - Critical metadata cannot be extracted.
    - The parsed leaf-mark total does not match ``maximum_mark`` within the
      configured tolerance (routes the paper to Gemini via the chain).

    Args:
        cfg: Parser settings.  Defaults to ``DetParserSettings()`` (strict
             reconciliation on, tolerance 0) so existing call sites that omit
             this argument keep working without change.
    """

    def __init__(self, cfg: DetParserSettings | None = None) -> None:
        self._cfg = cfg or DetParserSettings()

    def __call__(self, pdf_path: Path) -> MarkScheme:
        metadata, questions = self._read(pdf_path)
        cfg = self._cfg

        # --- Stage 4: reconcile (outside pdfplumber context) ---------------
        _reconcile.check(
            questions,
            metadata,
            escalate_on_mark_mismatch=cfg.escalate_on_mark_mismatch,
            mark_reconcile_tolerance=cfg.mark_reconcile_tolerance,
            escalate_on_defaulted_marks=cfg.escalate_on_defaulted_marks,
            escalate_on_duplicate_leaf_ids=cfg.escalate_on_duplicate_leaf_ids,
            escalate_on_primary_sum_breach=cfg.escalate_on_primary_sum_breach,
            source=pdf_path.name,
        )

        # --- Stage 5: pydantic validation ----------------------------------
        try:
            scheme = MarkScheme(metadata=metadata, questions=questions)
            _revalidate_ruled_leaves(questions)
        except ValidationError as exc:
            raise ParseError(f"MarkScheme validation failed for {pdf_path.name}: {exc}") from exc

        # --- Stage 6: no point without its answer text ----------------------
        # A parse-time check, not a model validator: schemes already stored keep loading.
        if blanks := scheme.blank_answer_point_ids():
            raise ParseError(
                f"Answer point without answer text in {pdf_path.name}: {', '.join(blanks)}"
            )
        return scheme

    def _read(
        self, pdf_path: Path, refusals: list[StructureRefusal] | None = None
    ) -> tuple[MarkSchemeMetadata, list[Question]]:
        """Stages 1-3: the metadata and the question tree.

        With *refusals*, a leaf refused for its structure is left out of the tree and
        described there; without it, the first such leaf raises.
        """
        try:
            import pdfplumber
        except ImportError as exc:
            raise ImportError(
                "pdfplumber is required for deterministic parsing. "
                "Install it with: pip install pdfplumber"
            ) from exc

        cfg = self._cfg
        log.debug("det_parser_start", source=pdf_path.name)

        with pdfplumber.open(pdf_path) as pdf:
            # --- Stage 1: metadata -----------------------------------------
            metadata = _meta.extract_metadata(
                pdf,
                pdf_path,
                skip_line_tokens=cfg.skip_line_tokens,
            )
            log.debug(
                "det_parser_metadata",
                source=pdf_path.name,
                subject=metadata.subject,
                paper_type=metadata.paper_type,
                maximum_mark=metadata.maximum_mark,
            )

            # --- Stage 2: GMP ----------------------------------------------
            _gmp.extract_gmp(
                pdf,
                metadata,
                pages_start=cfg.gmp_pages_start,
                pages_end=cfg.gmp_pages_end,
            )

            # --- Stage 3: questions ----------------------------------------
            questions = self._extract_questions(pdf, metadata, refusals)
        return metadata, questions

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _extract_questions(
        self, pdf: Any, metadata: Any, refusals: list[StructureRefusal] | None = None
    ) -> list[Question]:
        cfg = self._cfg

        if metadata.paper_type == PaperType.MCQ:
            # MCQ papers have no GMP section; questions start on page 1.
            all_tables: list[list[list[str | None]]] = []
            for page in pdf.pages[1:]:
                all_tables.extend(page.extract_tables())
            if not all_tables:
                raise ParseError(
                    f"No tables found in {metadata.source_document or 'PDF'} — "
                    "may be an image-only or scan-based PDF"
                )
            mcq_diag = MCQParseDiagnostics()
            questions_mcq = parse_mcq_tables(
                all_tables,
                source=metadata.source_document or "unknown",
                diagnostics=mcq_diag,
            )
            # The reconciler compares MARKS against maximum_mark; this compares
            # QUESTION COUNTS, which is not the same check. On an MCQ paper the
            # two coincide only because every question carries one mark, and a
            # drop compensated by an overcount elsewhere would net out of the
            # mark comparison while still losing questions (#94).
            expected = metadata.maximum_mark
            if expected and len(questions_mcq) < expected:
                log.warning(
                    "det_mcq_question_shortfall",
                    source=metadata.source_document or "unknown",
                    parsed_questions=len(questions_mcq),
                    # One mark per MCQ question makes maximum_mark a proxy for
                    # the question count, not a declared count — the papers do
                    # not print one. Stated here rather than implied.
                    expected_questions_proxy=expected,
                    shortfall=expected - len(questions_mcq),
                    **mcq_diag.as_log_fields(),
                )
            return questions_mcq

        # Theory / practical papers
        profile = get_profile(metadata.subject_code)
        extracted: list[ExtractedTable] | None = None
        if profile.strict_science_shapes:
            # 0610 and 5070: cells rebuilt from the page's characters (font-aware ticks, inline
            # sub/superscripts, inner answer grids one line per row, underlined and bold runs).
            extracted = select_tables_with_emphasis(
                pdf, page_start=2, max_mark=cfg.max_mark_per_point
            )
            paged = [(table.page, table.rows) for table in extracted]
        else:
            paged = select_tables_with_pages(
                pdf,
                page_start=2,
                max_mark=cfg.max_mark_per_point,
            )
        all_tables = [table for _, table in paged]
        if not all_tables:
            raise ParseError(
                f"No tables found in {metadata.source_document or 'PDF'} — "
                "may be an image-only or scan-based PDF"
            )

        log.debug(
            "det_parser_tables_selected",
            source=metadata.source_document,
            table_count=len(all_tables),
        )
        questions = self._parse_theory_tables(
            all_tables,
            source=metadata.source_document or "",
            refusals=refusals,
            keep_multi_idea_points_whole=profile.keeps_multi_idea_points_whole,
            strict_shapes=profile.strict_science_shapes,
            strip_mark_markers=profile.strips_printed_mark_markers,
            extracted=extracted,
        )
        if refusals is not None:
            refusals[:] = [replace(r, pages=locate_pages(r.text, paged)) for r in refusals]
        return questions

    def _parse_theory_tables(
        self,
        tables: list[list[list[str | None]]],
        source: str = "",
        refusals: list[StructureRefusal] | None = None,
        keep_multi_idea_points_whole: bool = False,
        strict_shapes: bool = False,
        strip_mark_markers: bool = False,
        extracted: list[ExtractedTable] | None = None,
    ) -> list[Question]:
        cfg = self._cfg
        # Rows holding a cell rebuilt from an inner answer grid, and the emphasised runs per cell
        # text (both from ``extracted``; empty for every subject that does not rebuild its cells).
        grid_rows, emphasis = _rebuilt_cell_facts(extracted)

        # Rows per table, header rows filtered out. Table boundaries are kept
        # until each table's own layout is known: one PDF mixes table widths,
        # so one layout for the whole document reads the wrong marks column.
        bodies: list[list[list[str | None]]] = []
        for table in tables:
            body: list[list[str | None]] = []
            for row in table:
                if not row or len(row) < 2:
                    continue
                cells_lower = {(c or "").strip().lower() for c in row}
                if cells_lower & cfg.header_keywords:
                    continue
                body.append(row)
            bodies.append(body)

        merged = [row for body in bodies for row in body]
        if not merged:
            raise ParseError("No valid theory table rows found — expected tables with ≥ 2 columns")

        ncols = max(len(r) for r in merged)
        if ncols < 2:
            raise ParseError(f"Table has fewer than 2 columns ({ncols} found)")

        printed = [
            header_layout(table, body, cfg.max_mark_per_point)
            for table, body in zip(tables, bodies, strict=True)
        ]
        if any(layout is not None for layout in printed):
            layouts = self._table_layouts(tables, printed)
            log.debug(
                "det_parser_table_columns",
                marks_cols=sorted({layout.marks_col for layout in layouts}),
            )
            rows: list[list[str | None]] = []
            for body, layout in zip(bodies, layouts, strict=True):
                normalised = [normalise_row(row, layout) for row in body]
                if strict_shapes and layout is not EMBEDDED_LAYOUT:
                    for source_row, row in zip(body, normalised, strict=True):
                        if id(source_row) in grid_rows or _spans_answer_columns(
                            source_row, row, layout
                        ):
                            row[1] = f"{row[1]}{GRID_MARK}" if row[1] else row[1]
                if layout is EMBEDDED_LAYOUT:
                    _append_embedded_table(rows, normalised, mark=strict_shapes)
                else:
                    rows.extend(normalised)
            _apply_errata(rows, source)
            return build_questions(
                _expand_printed_criteria(
                    _hoist_marks_printed_above_label(
                        _place_centred_labels(
                            _join_marks_extracted_below_text(rows), cfg.max_mark_per_point
                        )
                    ),
                    cfg.max_mark_per_point,
                    ladders=cfg.emit_scoring_rules,
                ),
                CANONICAL_LAYOUT,
                max_mark=cfg.max_mark_per_point,
                header_keywords=cfg.header_keywords,
                marks_column_known=True,
                emit_scoring_rules=cfg.emit_scoring_rules,
                refusals=refusals,
                keep_multi_idea_points_whole=keep_multi_idea_points_whole,
                strict_shapes=strict_shapes,
                strip_mark_markers=strip_mark_markers,
                emphasis=emphasis,
            )

        # No table prints a Question/Marks header: infer one layout from the data.
        layout = detect_columns(merged, max_mark=cfg.max_mark_per_point)
        log.debug(
            "det_parser_columns",
            q_col=layout.q_col,
            marks_col=layout.marks_col,
            guidance_col=layout.guidance_col,
            answer_col_end=layout.answer_col_end,
        )

        return build_questions(
            merged,
            layout,
            max_mark=cfg.max_mark_per_point,
            header_keywords=cfg.header_keywords,
            refusals=refusals,
            keep_multi_idea_points_whole=keep_multi_idea_points_whole,
            strict_shapes=strict_shapes,
            strip_mark_markers=strip_mark_markers,
            emphasis=emphasis,
        )

    def _table_layouts(
        self,
        tables: list[list[list[str | None]]],
        printed: list[ColumnLayout | None],
    ) -> list[ColumnLayout]:
        """One layout per table: its printed header, else a same-width table's.

        A headerless table of a width no headed table shares is an embedded
        answer table, not a scheme table: it gets :data:`EMBEDDED_LAYOUT`, so
        its cells stay answer text. Reading a question or marks column out of
        its own numbers would open phantom questions and mint marks.
        """
        by_width: dict[int, ColumnLayout] = {}
        for table, layout in zip(tables, printed, strict=True):
            if layout is not None:
                by_width.setdefault(max(len(r) for r in table), layout)

        layouts: list[ColumnLayout] = []
        for table, layout in zip(tables, printed, strict=True):
            if layout is None:
                layout = by_width.get(max(len(r) for r in table))
            if layout is None:
                layout = EMBEDDED_LAYOUT
            layouts.append(layout)
        return layouts


def _revalidate_ruled_leaves(questions: list[Question]) -> None:
    """Run ``Question``'s validators over each leaf that carries a scoring rule.

    ``rows.py`` sets a leaf's marks, points and rule after construction, and pydantic does not
    revalidate a built ``Question`` (``revalidate_instances='never'``), so the rule branch of
    ``Question.validate_mark_point_sum`` never ran on det output: a rule that disagrees with its
    leaf's final marks parsed fine and failed on load from storage. A dump and reload runs the
    validators the way storage does. Flat leaves are left as they are: how a primary-sum breach
    is treated stays ``DetParserSettings.escalate_on_primary_sum_breach``'s call.
    """
    for question in questions:
        if question.parts:
            _revalidate_ruled_leaves(question.parts)
        elif question.scoring_rule is not None:
            Question.model_validate(question.model_dump(mode="json"))


def _rebuilt_cell_facts(
    extracted: list[ExtractedTable] | None,
) -> tuple[set[int], dict[str, tuple[str, ...]]]:
    """The rows that hold a grid-rebuilt cell (by ``id``) and the underlined runs by cell text.

    Only underline marks words CAIE requires; bold is scheme structure ("NOTE", "AVP", headings).
    A text printed in several cells keeps its runs only when every one of them prints the same
    runs: a cell with no underline must not inherit another's.
    """
    grid_rows: set[int] = set()
    seen: dict[str, tuple[str, ...] | None] = {}
    for table in extracted or []:
        grid_rows.update(id(table.rows[r]) for r, _ in table.grid_cells)
        for r, per_cell in enumerate(table.underlined):
            for c, runs in enumerate(per_cell):
                text = (table.rows[r][c] or "").strip() if c < len(table.rows[r]) else ""
                if text:
                    seen[text] = runs if seen.get(text, runs) == runs else None
    return grid_rows, {text: runs for text, runs in seen.items() if runs}


def _spans_answer_columns(
    source: list[str | None], normalised: list[str | None], layout: ColumnLayout
) -> bool:
    """True when a row's answer region holds the text of two or more printed cells.

    The cells of an inner answer grid (a tick table, a two-column comparison) are extra columns
    of the scheme table; ``normalise_row`` joins them with a space, so which cell was in which
    column is lost. A question label that a sparse table prints one slot right of the Question
    column is the question, not an answer cell (``normalised[0]`` is that label).
    """
    if layout.q_col < 0:
        return False
    filled = [
        index
        for index in range(layout.q_col + 1, min(layout.answer_col_end, len(source)))
        if (source[index] or "").strip()
    ]
    label = (normalised[0] or "").strip()
    if (
        filled
        and label
        and filled[0] == layout.q_col + 1
        and not (source[layout.q_col] or "").strip()
        and (source[filled[0]] or "").strip() == label
    ):
        filled = filled[1:]
    return len(filled) >= 2


def _append_embedded_table(
    rows: list[list[str | None]], table: list[list[str | None]], *, mark: bool = False
) -> None:
    """Add an embedded answer table's text to the answer row it sits under.

    With *mark*, the row is tagged as holding a table (``GRID_MARK``) so its leaf is refused.

    The table illustrates the answer above it and carries no marks of its own
    (`0610_w25_ms_51` prints a numbered key under 1(d)(ii)), so its lines must
    neither open questions nor become separately marked points.
    """
    text = "\n".join(answer for _, answer, _, _ in table if answer)
    if not text:
        return
    tag = GRID_MARK if mark else ""
    for row in reversed(rows):
        if row[0] or row[1]:
            row[1] = f"{row[1]}\n{text}{tag}" if row[1] else f"{text}{tag}"
            return
    rows.append(["", f"{text}{tag}", "", ""])


# Question labels Cambridge misprinted, each checked against the question paper.
# Scheme stem -> (label printed twice, how the mislabelled row's answer starts,
# the label the question paper gives that answer). Applied only while the page
# still shows the misprint: the label on exactly two rows, one of them that answer.
_LABEL_ERRATA: dict[str, tuple[str, str, str]] = {
    # 0625_s20_qp_61 3(b)(ii) "measure ... the length a", (iii) "the length b".
    "0625_s20_ms_61": ("3(b)(iii)", "Correct a to within", "3(b)(ii)"),
    # 5070_s20_qp_42 2(a): test (ii) limewater [2], test (iii) barium nitrate.
    "5070_s20_ms_42": ("2(a)(ii)", "(solution contains) SO", "2(a)(iii)"),
    # 0625_w19_qp_61 1(a)(i) the distance b [1], 1(a)(ii) a / b [1].
    "0625_w19_ms_61": ("1(a)(i)", "a / b", "1(a)(ii)"),
}


# Labels Cambridge reprinted on a later row of the same question, each checked
# against the question paper. Scheme stem -> labels whose second printing
# continues the first. Applied only while the label is on exactly two rows.
_CONTINUED_LABELS: dict[str, tuple[str, ...]] = {
    # 0625_w25_qp_41 2(c)(i) [2] (arrow, then its 30 N label on the next
    # page) and 5(d) [3] (three B1 blanks, two rows labelled).
    "0625_w25_ms_41": ("2(c)(i)", "5(d)"),
    # 0580_s26_qp_21 25(b) "Show that P, Q and D lie on a straight line" [3]: three
    # B1 rows, the first and the last labelled.
    "0580_s26_ms_21": ("25(b)",),
}


# Marks Cambridge misprinted in or left out of the Marks column, each read from
# the question paper. Scheme stem -> (how the row's answer starts, the marks
# cell as printed, the marks cell as read). Applied only while exactly one row
# starts that way and its marks cell still shows the misprint.
_TARIFF_ERRATA: dict[str, tuple[tuple[str, str, str], ...]] = {
    # 0625_m21_qp_42 9(c)(i) "Complete the column for point R" [1].
    "0625_m21_ms_42": (("1\n0\n1\n0", "", "B1"),),
    # 0625_s24_qp_43 10(c)(i) [1] and 10(c)(ii) [1].
    "0625_s24_ms_43": (
        ("(very short half-life)", "", "B1"),
        ("(very long half-life)", "", "B1"),
    ),
    # 0625_s20_qp_52 question 4 [7]: MP1 to MP7, the first six printed as 1 each.
    "0625_s20_ms_52": (("MP7 ", "", "1"),),
    # 0625_w19_qp_33 8(c) [2]: the process and the reason, one B1 printed.
    "0625_w19_ms_33": (("refraction\nchange in speed", "B1", "B1\nB1"),),
}


# Answer text Cambridge misprinted, each checked against the question paper.
# Scheme stem -> (the answer cell as printed, the answer cell as read). Applied
# only while exactly one row prints that answer.
_ANSWER_ERRATA: dict[str, tuple[tuple[str, str], ...]] = {
    # 0625_s20_qp_42 5(b) [3]: formula C1, substitution C1, answer A1. The
    # substitution row is printed "OR ..." beside its own C1.
    "0625_s20_ms_42": (("OR (f =) 1.2 / 0.36", "(f =) 1.2 / 0.36"),),
}


def _apply_errata(rows: list[list[str | None]], source: str) -> None:
    """Apply, in place, the verified errata recorded for ``source``."""
    stem = source.removesuffix(".pdf")
    for printed_answer, answer in _ANSWER_ERRATA.get(stem, ()):
        named = [row for row in rows if (row[1] or "").strip() == printed_answer]
        if len(named) == 1:
            named[0][1] = answer
            log.warning("det_parser_answer_erratum", source=source, answer=answer)
    for answer_start, printed_mark, mark in _TARIFF_ERRATA.get(stem, ()):
        named = [row for row in rows if (row[1] or "").strip().startswith(answer_start)]
        if len(named) == 1 and (named[0][3] or "").strip() == printed_mark:
            named[0][3] = mark
            log.warning("det_parser_tariff_erratum", source=source, answer=answer_start, mark=mark)
    for continued in _CONTINUED_LABELS.get(stem, ()):
        labelled = [row for row in rows if (row[0] or "").strip() == continued]
        if len(labelled) == 2:
            labelled[1][0] = ""
            log.warning("det_parser_label_continued", source=source, label=continued)
    erratum = _LABEL_ERRATA.get(stem)
    if erratum is None:
        return
    printed, answer_start, corrected = erratum
    labelled = [row for row in rows if (row[0] or "").strip() == printed]
    wrong = [row for row in labelled if (row[1] or "").strip().startswith(answer_start)]
    if len(labelled) == 2 and len(wrong) == 1:
        wrong[0][0] = corrected
        log.warning("det_parser_label_erratum", source=source, printed=printed, read_as=corrected)


def _is_plain_mark(code: str, max_mark: int) -> bool:
    mark = parse_marks_cell(code, max_mark)
    return mark is not None and not mark.is_alternative


def _expand_printed_criteria(
    rows: list[list[str | None]], max_mark: int, *, ladders: bool = False
) -> list[list[str | None]]:
    """Recover criteria merged into one cell despite printing one tariff per line."""
    expanded: list[list[str | None]] = []
    # A labelled row with text and no mark, directly above unlabelled marked
    # rows, is the model answer or a marking instruction those rows assess
    # ("Graph:", a decay equation, "mark both ... together"). It is not a
    # creditable point: its label and text pass to the first criterion.
    # A label seen before continues that question on a new page instead.
    carried: tuple[str, str] | None = None
    seen: set[str] = set()
    route_heading: str | None = None
    for index, source_row in enumerate(rows):
        row: list[str | None] = source_row  # rebuilt below once a label or heading joins it
        question, answer, guidance, marks = (cell or "" for cell in row)
        if route_heading:
            answer = f"{route_heading}\n{answer}"
            route_heading = None
            row = [question, answer, guidance, marks]
        if carried and not any((question, answer, guidance, marks)):
            continue  # blank rows between an instruction and its first criterion
        if carried:
            question = carried[0]
            guidance = f"{carried[1]}\n{guidance}" if guidance else carried[1]
            carried = None
            row = [question, answer, guidance, marks]
        first_sight = bool(question) and question not in seen
        seen.add(question)
        if first_sight and answer and not marks and index + 1 < len(rows):
            following = next((r for r in rows[index + 1 :] if any(r)), rows[index + 1])
            next_question, next_answer, _, next_marks = following
            next_mark = parse_marks_cell(next_marks or "", max_mark)
            if not next_question and next_answer and next_mark:
                carried = (question, f"{answer}\n{guidance}" if guidance else answer)
                continue

        # An unmarked, unlabelled line above BRACKETED marks names the route
        # those marks belong to ("alternative route for last 2 m.p.s"). It
        # joins the first of them. Above unbracketed marks it is left alone:
        # that route repeats the tariff and cannot be read as extra points.
        if not question and answer and not marks and index + 1 < len(rows):
            next_question, next_answer, _, next_marks = rows[index + 1]
            next_mark = parse_marks_cell(next_marks or "", max_mark)
            if not next_question and next_answer and next_mark and next_mark.is_alternative:
                route_heading = answer
                continue

        codes = marks.splitlines()
        criteria = answer.splitlines()
        # Marks stacked down a cell that spans this row and the unmarked rows
        # below it: one mark per row, when the rows are exactly as many.
        below = list(takewhile(lambda r: not r[0] and r[1] and not r[3], rows[index + 1 :]))
        if (
            len(codes) > 1
            and len(below) == len(codes) - 1
            and all(_is_plain_mark(code, max_mark) for code in codes)
        ):
            row = [question, answer, guidance, codes[0]]
            for other, code in zip(below, codes[1:], strict=True):
                other[3] = code
            expanded.append(row)
            continue
        if len(codes) < 2 or len(criteria) != len(codes) or not all(criteria):
            expanded.append(row)
            continue
        parsed = [parse_marks_cell(code, max_mark) for code in codes]
        typed = all(mark is not None and mark.math_mark_type is not None for mark in parsed)
        ones = all(code.strip() == "1" for code in codes)
        if not (typed or ones):
            expanded.append(row)
            continue
        # Several compensatory levels for the same answer are mutually exclusive.
        # The existing group cap can represent a final answer and one alternative.
        alternatives = [i for i, mark in enumerate(parsed) if mark and mark.is_alternative]
        if alternatives and (alternatives != [1] or len(codes) != 2):
            # With scoring rules, a ladder -- A3, (C2), (C1), each bracketed
            # mark lower than the one above -- is one answer and its steps.
            values = [mark.value if mark else 0 for mark in parsed]
            is_ladder = 0 not in alternatives and all(
                values[i] < values[i - 1] for i in alternatives
            )
            if not (ladders and is_ladder):
                expanded.append(row)
                continue
        for offset, (criterion, code) in enumerate(zip(criteria, codes, strict=True)):
            expanded.append(
                [question if offset == 0 else "", criterion, guidance if offset == 0 else "", code]
            )
    return expanded


def _place_centred_labels(rows: list[list[str | None]], max_mark: int) -> list[list[str | None]]:
    """Put a label extracted on a row of its own onto the first row of its question.

    A label centred beside several rows is extracted as an empty labelled row
    among them (`0625_w23_ms_43` 2(b)(i): an M1 row, the label, an A1 row). Rows
    are ``[question, answer, guidance, marks]``. The question starts at the
    method marks (M or C) printed directly above the label, because a question
    cannot end on a method mark; with none above, it starts at the row below.
    Only a label not seen before is moved: a repeated one continues a question.
    """
    out: list[list[str | None]] = []
    seen: set[str] = set()
    taken = -1  # index of a row already emitted under the label above it
    for index, row in enumerate(rows):
        if index == taken:
            continue
        question = (row[0] or "").strip()
        first_sight = bool(question) and question not in seen
        seen.add(question)
        below = rows[index + 1] if index + 1 < len(rows) else None
        if not (
            first_sight
            and not any(row[1:])
            and below is not None
            and not below[0]
            and (below[1] or below[3])
        ):
            out.append(list(row))
            continue
        start = len(out)
        while start > 0:
            above = out[start - 1]
            mark = parse_marks_cell(above[3] or "", max_mark)
            method = (
                mark is not None
                and not mark.is_alternative
                and mark.math_mark_type in {MathMarkType.M, MathMarkType.C}
            )
            if above[0] or not method:
                break
            start -= 1
        if start < len(out):
            out[start][0] = question
        else:
            out.append([question, *below[1:]])
            taken = index + 1
    return out


def _join_marks_extracted_below_text(rows: list[list[str | None]]) -> list[list[str | None]]:
    """Join a marks-only row to the unmarked text row directly above it.

    `0625_w25_ms_41` 7(b)(i) and 8(b)(iii) print each M1 level with its text;
    extraction leaves the text row with no mark and puts the M1 on an empty
    row below (blank rows may sit between). Left apart, the text is minted 1
    and the M1 is added to the tariff. Not joined when the next row is a
    labelled row with no mark: that row may be the one the mark belongs to
    (see `_hoist_marks_printed_above_label`).
    """
    out = [list(row) for row in rows]

    def cells(row: list[str | None]) -> tuple[str, str, str, str]:
        question, answer, guidance, marks = ((cell or "").strip() for cell in row)
        return question, answer, guidance, marks

    filled = [index for index, row in enumerate(out) if any(cells(row))]
    for position, index in enumerate(filled):
        question, answer, guidance, marks = cells(out[index])
        if not marks or question or answer or guidance or position == 0:
            continue
        above = filled[position - 1]
        _, above_answer, _, above_marks = cells(out[above])
        if not above_answer or above_marks:
            continue
        if position + 1 < len(filled):
            next_question, _, _, next_marks = cells(out[filled[position + 1]])
            if next_question and not next_marks:
                continue
        out[above][3], out[index][3] = out[index][3], ""
    return out


def _hoist_marks_printed_above_label(rows: list[list[str | None]]) -> list[list[str | None]]:
    """Move a tariff extracted one row above its question label onto that row.

    Rows are ``[question, answer, guidance, marks]``. `0610_s21_ms_41` yields
    ``['', '', '', '6']`` and then ``['1(c)', 'total of six from:', '', '']``:
    left alone, the 6 is added to question 1(b) and 1(c) is minted from its
    answer lines.

    Position alone does not say which question a marks-only row belongs to, and
    a wrong move keeps the paper total, so reconcile cannot see it. The mark
    moves only when both neighbours agree: the question above already has a
    mark of its own (so this one is not its tariff printed low in a tall
    cell), and the labelled row below has no mark anywhere in its block (so it
    is still owed one). Blank rows are skipped.
    """
    out = [list(row) for row in rows]

    def cells(row: list[str | None]) -> tuple[str, str, str, str]:
        question, answer, guidance, marks = ((cell or "").strip() for cell in row)
        return question, answer, guidance, marks

    labelled = [index for index, row in enumerate(out) if cells(row)[0]]

    def block_has_marks(start: int, end: int) -> bool:
        return any(cells(out[index])[3] for index in range(start, end))

    for position, label_index in enumerate(labelled):
        if position == 0:
            continue
        candidates = [
            index
            for index in range(labelled[position - 1] + 1, label_index)
            if any(cells(out[index]))
        ]
        if not candidates:
            continue
        above = candidates[-1]
        _, answer, guidance, marks = cells(out[above])
        if not marks or answer or guidance:
            continue
        block_end = labelled[position + 1] if position + 1 < len(labelled) else len(out)
        if block_has_marks(label_index, block_end):
            continue
        if not block_has_marks(labelled[position - 1], above):
            continue
        out[label_index][3], out[above][3] = out[above][3], ""
    return out


def parse_with_refusals(
    pdf_path: Path, cfg: DetParserSettings | None = None
) -> tuple[MarkSchemeMetadata, list[Question], list[StructureRefusal]]:
    """Parse a mark scheme, leaving out each leaf refused for its structure.

    Every other question is parsed as :class:`DeterministicMarkSchemeParser` parses it. Each
    refused leaf is left out of the tree (its parent stays) and described once in the list.
    The mark-total check does not run here, because the refused leaves' marks are missing:
    whoever puts them back runs it on the whole scheme. Any failure that is not a
    structure refusal still raises.
    """
    refusals: list[StructureRefusal] = []
    metadata, questions = DeterministicMarkSchemeParser(cfg)._read(pdf_path, refusals)
    return metadata, questions, refusals
