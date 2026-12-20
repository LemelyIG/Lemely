"""Unit tests for lemely.io.pdf_content_walk: the page-tree read and content walk.

Split from ``test_scan_limits.py`` (#262). Each behaviour is observed
through ``check_pdf_content_bytes`` (the whole document) or
``check_pdf_page_content`` (one page). A test reaches into the module's
private helpers only for what no entry point can show: the order of the
walk's checks, ``_page_tree``'s holder map, how much a bounded read reads,
and booby traps that prove a step never ran. Those patch and read the
helpers on ``pdf_content_walk``, whose globals the code reads.
"""

from __future__ import annotations

import io
import time
import tracemalloc
import unittest
import zlib
from unittest.mock import MagicMock, patch

import pymupdf
import pypdfium2 as pdfium
from PIL import Image

import lemely.io.pdf_canonical as pdf_canonical
import lemely.io.pdf_content_walk as pdf_content_walk
from lemely.io import scan_limits
from lemely.io._scan_common import (
    ScanRejectedError,
    ScanTooLargeError,
    ScanUnsupportedEncodingError,
)
from lemely.io.pdf_canonical import canonical_pdf_bytes, check_pdf_content_bytes
from lemely.io.pdf_content_walk import check_pdf_page_content, decoded_stream_size
from lemely.io.scan_limits import (
    MAX_CROP_PAGES,
    MAX_PAGE_CONTENT_BYTES,
    MAX_SCAN_CONTENT_BYTES,
    MAX_SCAN_PAGES,
    check_scan_bytes,
)
from tests.fakes_container_keys import (
    appearance_state_named_pdf,
    type3_charprocs_is_drawn_form_pdf,
    type3_glyph_named_pdf,
)
from tests.fakes_pdftex import pdftex_included_figure_pdf
from tests.pdf_fakes import (
    annot_ap_bomb_pdf,
    annot_ap_image_bomb_pdf,
    annot_ap_nested_bomb_pdf,
    assemble_pdf,
    bomb_on_second_page_pdf,
    born_digital_text_pdf,
    contents_also_appearance_bomb_pdf,
    deep_page_chain_pdf,
    deep_plain_dict_chain_bomb_pdf,
    deep_xobject_chain_bomb_pdf,
    embedded_font_pdf,
    empty_pages_nodes_pdf,
    extgstate_smask_bomb_pdf,
    filtered_page_pdf,
    flate_bomb_ops,
    form_also_graphics_state_bomb_pdf,
    form_xobject_cycle_pdf,
    image_bomb_pdf,
    image_labelled_appearance_pdf,
    indirect_ap_state_bomb_pdf,
    indirect_filter_page_pdf,
    indirect_smask_dimension_bomb_pdf,
    indirect_subtype_form_bomb_pdf,
    indirect_xobject_dict_bomb_pdf,
    inherited_resources_bomb_pdf,
    links_to_sibling_pages_pdf,
    long_parent_chain_pdf,
    many_form_xobjects_pdf,
    non_stream_contents_pdf,
    overstated_count_pdf,
    page_bomb_pdf,
    page_kids_bomb_pdf,
    page_kids_equal_count_bomb_pdf,
    page_tree_poison_pdf,
    pages_carrying_kids_pdf,
    parent_poisoned_ap_state_bomb_pdf,
    pdf_stream,
    real_smask_dimension_bomb_pdf,
    repeated_kid_pdf,
    repeated_xobject_pdf,
    resources_entry_pointing_at_pages_node_pdf,
    seeded_page_tree_bomb_pdf,
    sibling_page_as_soft_mask_bomb_pdf,
    sibling_page_listed_as_annotation_pdf,
    smask_bomb_pdf,
    stamp_with_jpeg_appearance_pdf,
    stream_extgstate_smask_bomb_pdf,
    tiling_pattern_bomb_pdf,
    tiling_pattern_image_bomb_pdf,
    tree_node_ap_state_bomb_pdf,
    type3_charproc_bomb_pdf,
    type3_dict_font_with_jpeg_pdf,
    type3_stream_font_bomb_pdf,
    typed_form_xobject_bomb_pdf,
    uncounted_bomb_pdf,
    wide_page_tree_pdf,
    wrapped_page_tree_pdf,
    xobject_also_listed_as_annotation_bomb_pdf,
    xobject_bomb_pdf,
)
from tests.test_scan_limits import _FIXTURE, _pdf_bytes, _require_committed_fixture


class ContentWalkPageCapTests(unittest.TestCase):
    def test_the_content_check_refuses_too_many_pages_without_walking_them(self) -> None:
        """Final review M1: the content check applies the page cap itself
        before reading the page tree, whoever calls it.

        A private pin, one of the two orderings the #262 spec keeps (the cap
        before the walk): ``_page_tree`` and ``_walk_resource_graph`` are
        booby traps on ``pdf_content_walk``."""
        data = _pdf_bytes(*([(595.0, 842.0)] * (MAX_SCAN_PAGES + 1)))
        with (
            patch.object(pdf_content_walk, "_page_tree") as page_tree,
            patch.object(pdf_content_walk, "_walk_resource_graph") as walk,
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_content_bytes(data)
        page_tree.assert_not_called()
        walk.assert_not_called()

    def test_an_understated_count_does_not_dodge_the_page_cap(self) -> None:
        """``/Count 1`` over 41 real kids: pymupdf believes the ``/Count``, so
        the ``doc.page_count`` check above passes it; the page-tree descent
        counts the kids and refuses it with the same page-cap message shape."""
        data = wide_page_tree_pdf(MAX_SCAN_PAGES + 1, count=1)
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            self.assertEqual(doc.page_count, 1)
        with self.assertRaises(ScanTooLargeError) as caught:
            check_pdf_content_bytes(data)
        self.assertIn(f"the limit is {MAX_SCAN_PAGES}.", str(caught.exception))

    def test_a_huge_tree_under_an_understated_count_is_refused_early(self) -> None:
        """20,000 real kids under ``/Count 1``: the descent reads at most a
        cap's worth of nodes, and the ``/Parent`` climb never starts.

        A private pin: how far the read gets before it refuses is invisible to
        ``check_pdf_content_bytes``, so ``pdf_content_walk``'s helpers are
        spied on, and ``_parent`` is a booby trap."""
        counting = MagicMock(wraps=pdf_content_walk._collection_refs)
        climbing = MagicMock(wraps=pdf_content_walk._parent)
        with (
            patch.object(pdf_content_walk, "_collection_refs", counting),
            patch.object(pdf_content_walk, "_parent", climbing),
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_content_bytes(wide_page_tree_pdf(20_000, count=1))
        # The root's /Kids (cut off one past the cap) is the one read made.
        self.assertLessEqual(counting.call_count, MAX_SCAN_PAGES + 2)
        climbing.assert_not_called()

    def test_scans_at_the_page_cap_still_pass_the_bounded_tree_read(self) -> None:
        """The bounded descent and climb refuse only what the cap refuses: a
        born-digital 40-page PDF (text, one shared font) and a flat 40-page
        tree both pass. The committed scan fixture is covered by
        ``test_the_committed_fixture_passes_with_room_to_spare``."""
        check_pdf_content_bytes(born_digital_text_pdf(pages=MAX_SCAN_PAGES))
        check_pdf_content_bytes(_pdf_bytes(*([(595.0, 842.0)] * MAX_SCAN_PAGES)))
        check_pdf_content_bytes(wide_page_tree_pdf(MAX_SCAN_PAGES, count=MAX_SCAN_PAGES))

    def test_spec_valid_trees_with_single_kid_inner_nodes_pass_at_the_cap(self) -> None:
        """Single-kid wrappers at the page cap: the spec does not require an
        inner ``/Pages`` node to have two or more kids, and MuPDF and pdfium count and render
        such trees. 40 pages under one or two single-kid wrappers each, or
        under intermediate nodes, pass both the upload and content checks."""
        for label, data in (
            ("1 wrapper each", wrapped_page_tree_pdf(MAX_SCAN_PAGES, wrap=1)),
            ("2 wrappers each", wrapped_page_tree_pdf(MAX_SCAN_PAGES, wrap=2)),
            ("fanout 2", wrapped_page_tree_pdf(MAX_SCAN_PAGES, fanout=2)),
            ("fanout 10", wrapped_page_tree_pdf(MAX_SCAN_PAGES, fanout=10)),
        ):
            with self.subTest(label):
                check_pdf_content_bytes(data)
                check_scan_bytes(data)

    def test_one_page_over_the_cap_under_single_kid_wrappers_gets_the_page_message(
        self,
    ) -> None:
        """41 pages, one wrapper each. The ``doc.page_count`` check refuses
        it first; the tree read refuses it with its own page message too -- a
        true one: 41 leaf references, not a tree too complex to count.

        Observed through ``check_pdf_content_bytes``: the root's ``/Count``
        rewritten to 1 (same length, so the xref offsets hold) lets the file
        past the ``page_count`` check, so the refusal is the tree read's."""
        data = wrapped_page_tree_pdf(MAX_SCAN_PAGES + 1, wrap=1)
        with self.assertRaises(ScanTooLargeError) as caught:
            check_pdf_content_bytes(data)
        self.assertIn(f"the limit is {MAX_SCAN_PAGES}.", str(caught.exception))
        root_count = f"/Count {MAX_SCAN_PAGES + 1}".encode()
        self.assertEqual(data.count(root_count), 1)
        understated = data.replace(root_count, b"/Count 1".ljust(len(root_count)))
        with pymupdf.open(stream=understated, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            self.assertEqual(doc.page_count, 1)
        with self.assertRaises(ScanTooLargeError) as caught:
            check_pdf_content_bytes(understated)
        self.assertEqual(str(caught.exception), scan_limits._SCAN_PAGES_MESSAGE)

    def test_a_page_typed_node_carrying_kids_is_refused_as_malformed(self) -> None:
        """Never counted as a page, whatever its kids: a
        ``/Type /Page`` naming ``/Kids`` is not valid PDF, and MuPDF (which
        takes the node as a page) and pdfium (which descends its ``/Kids``)
        resolve it differently by construction. Refused as malformed, at any
        page count -- never with a page count it may not have."""
        for pages in (1, MAX_SCAN_PAGES, MAX_SCAN_PAGES + 1):
            with self.subTest(pages=pages):
                with self.assertRaises(ScanRejectedError) as caught:
                    check_pdf_content_bytes(pages_carrying_kids_pdf(pages))
                self.assertEqual(
                    str(caught.exception), scan_limits._PAGE_STRUCTURE_MALFORMED_MESSAGE
                )

    def test_an_empty_pages_node_is_not_a_page(self) -> None:
        """An empty ``/Type /Pages`` node (``/Kids []``)
        names no kids but is no page to MuPDF or pdfium -- ``/Type`` decides,
        and ``/Kids`` only when ``/Type`` is absent. 40 pages beside one or
        five of them, under ``/Count 40``, pass the upload, content and crop
        checks; their references still count as work, so hundreds of them
        are refused as too complex, never as too many pages."""
        for empties in (1, 5):
            data = empty_pages_nodes_pdf(MAX_SCAN_PAGES, empties)
            with self.subTest(empties=empties):
                check_scan_bytes(data)
                check_pdf_content_bytes(data)
                with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
                    check_pdf_page_content(doc, MAX_SCAN_PAGES - 1)
        with self.assertRaises(ScanTooLargeError) as caught:
            check_pdf_content_bytes(
                empty_pages_nodes_pdf(MAX_SCAN_PAGES, pdf_content_walk._SCAN_PAGE_BOUND.work)
            )
        self.assertEqual(str(caught.exception), scan_limits._PAGE_TREE_TOO_COMPLEX_MESSAGE)

    def test_a_deep_chain_past_the_work_bound_is_refused_as_too_complex(self) -> None:
        """One page under more nested single-kid nodes than the work bound
        allows: refused, but never as "more than 40 pages" -- it has one.
        The same page under a chain inside the bound passes."""
        work = pdf_content_walk._SCAN_PAGE_BOUND.work
        with self.assertRaises(ScanTooLargeError) as caught:
            check_pdf_content_bytes(deep_page_chain_pdf(work))
        self.assertIn("too complex", str(caught.exception))
        self.assertNotIn("pages", str(caught.exception))
        check_pdf_content_bytes(deep_page_chain_pdf(work - 2))


class PageScopedContentCheckTests(unittest.TestCase):
    """Triage F8: ``check_pdf_page_content`` is ``check_pdf_content`` for the
    one page a caller is about to render -- and only that page."""

    def _doc(self, data: bytes) -> pymupdf.Document:
        return pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]

    def test_a_clean_page_passes_when_another_page_is_a_bomb(self) -> None:
        with self._doc(bomb_on_second_page_pdf(MAX_PAGE_CONTENT_BYTES + 1_000_000)) as doc:
            check_pdf_page_content(doc, 0)

    def test_the_bomb_page_itself_is_still_refused(self) -> None:
        with (
            self._doc(bomb_on_second_page_pdf(MAX_PAGE_CONTENT_BYTES + 1_000_000)) as doc,
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_page_content(doc, 1)

    def test_the_whole_document_check_still_refuses_it(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(bomb_on_second_page_pdf(MAX_PAGE_CONTENT_BYTES + 1_000_000))

    def test_only_the_named_page_is_walked(self) -> None:
        """A private pin: a clean page 1 would pass either way, so which pages
        were walked is read off a spy on ``_walk_resource_graph``."""
        with (
            self._doc(bomb_on_second_page_pdf(MAX_PAGE_CONTENT_BYTES + 1_000_000)) as doc,
            patch.object(pdf_content_walk, "_walk_resource_graph") as walk,
        ):
            check_pdf_page_content(doc, 0)
        pages_walked = {call.args[2].page_index for call in walk.call_args_list}
        self.assertEqual(pages_walked, {0})

    def test_the_page_cap_does_not_apply_to_a_page_scoped_check(self) -> None:
        """User decision 2 (2026-09-29): a stored scan over MAX_SCAN_PAGES
        keeps its review crops; the cap bounds whole-document work
        (extraction, preview) and a one-page render is not that."""
        with self._doc(_pdf_bytes(*([(595.0, 842.0)] * (MAX_SCAN_PAGES + 1)))) as doc:
            check_pdf_page_content(doc, 0)
            check_pdf_page_content(doc, MAX_SCAN_PAGES)

    def test_a_page_the_page_tree_read_never_reached_is_refused(self) -> None:
        """Fail closed: ``_page_tree`` stops at the first page whose number
        pymupdf cannot give. The whole-document walk never goes past that
        page, but a page-scoped check can name a later one, whose inherited
        ``/Resources`` the tree then never recorded -- walking it with no
        holders would skip them. Simulated by dropping every holder; both
        callers share ``_check_page``, so both refuse.

        A private pin on ``_page_tree``'s holder map: the stopped build is
        simulated by replacing that map, which no entry point can do."""
        real_page_tree = pdf_content_walk._page_tree

        def truncated(doc: pymupdf.Document, *, bound: pdf_content_walk._PageBound) -> object:
            return pdf_content_walk._PageTree(
                xrefs=real_page_tree(doc, bound=bound).xrefs, holders={}
            )

        data = xobject_bomb_pdf(MAX_PAGE_CONTENT_BYTES + 1_000_000)
        with patch.object(pdf_content_walk, "_page_tree", truncated):
            with (
                self.subTest("page-scoped"),
                self._doc(data) as doc,
                self.assertRaises(ScanRejectedError),
            ):
                check_pdf_page_content(doc, 0)
            with self.subTest("whole-document"), self.assertRaises(ScanRejectedError):
                check_pdf_content_bytes(data)

    def test_a_scan_at_the_crop_page_bound_passes(self) -> None:
        with self._doc(_pdf_bytes(*([(595.0, 842.0)] * MAX_CROP_PAGES))) as doc:
            check_pdf_page_content(doc, MAX_CROP_PAGES - 1)

    def test_a_scan_over_the_crop_page_bound_is_refused_before_the_tree_is_read(self) -> None:
        """The crop route's own page bound: ``_page_tree`` costs time in
        proportion to
        the page count, so the page-scoped check has its own bound
        (``MAX_CROP_PAGES``), applied before anything is read. ``_page_tree``
        is a booby trap on ``pdf_content_walk``."""
        with (
            self._doc(_pdf_bytes(*([(595.0, 842.0)] * (MAX_CROP_PAGES + 1)))) as doc,
            patch.object(pdf_content_walk, "_page_tree") as page_tree,
            self.assertRaises(ScanTooLargeError) as caught,
        ):
            check_pdf_page_content(doc, 0)
        page_tree.assert_not_called()
        self.assertIn(f"limit for a crop or a preview is {MAX_CROP_PAGES}", str(caught.exception))

    def test_an_understated_count_does_not_hide_pages_from_the_crop_bound(self) -> None:
        """``/Count 1`` over more real kids than the bound: pymupdf believes
        the ``/Count``, the descent counts the kids."""
        with self._doc(wide_page_tree_pdf(MAX_CROP_PAGES + 1, count=1)) as doc:
            self.assertEqual(doc.page_count, 1)
            with self.assertRaises(ScanTooLargeError):
                check_pdf_page_content(doc, 0)

    def test_a_shared_kid_does_not_hide_pages_from_the_crop_bound(self) -> None:
        """Every kid is a ``/Type /Page`` that also names the same one page
        under its own ``/Kids``: refused as malformed on the first one met
        (a page node naming kids), never with a page count."""
        with (
            self._doc(wide_page_tree_pdf(MAX_CROP_PAGES + 1, count=1, shared_kid=True)) as doc,
            self.assertRaises(ScanRejectedError) as caught,
        ):
            check_pdf_page_content(doc, 0)
        self.assertEqual(str(caught.exception), scan_limits._PAGE_STRUCTURE_MALFORMED_MESSAGE)

    def test_the_crop_bound_stops_the_descent_early_on_a_huge_tree(self) -> None:
        """20,000 real kids under ``/Count 1``: the descent reads at most
        a bound's worth of nodes, and the ``/Parent`` climb never starts.

        A private pin, as for the whole-document check: the work done before
        the refusal is invisible to ``check_pdf_page_content``."""
        counting = MagicMock(wraps=pdf_content_walk._collection_refs)
        climbing = MagicMock(wraps=pdf_content_walk._parent)
        with (
            self._doc(wide_page_tree_pdf(20_000, count=1)) as doc,
            patch.object(pdf_content_walk, "_collection_refs", counting),
            patch.object(pdf_content_walk, "_parent", climbing),
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_page_content(doc, 0)
        # The root's /Kids, then one read per kid up to the first past the bound.
        self.assertLessEqual(counting.call_count, MAX_CROP_PAGES + 2)
        climbing.assert_not_called()

    def test_a_repeated_kid_does_not_hide_pages_from_the_crop_bound(self) -> None:
        """One page named 201 times in the root's ``/Kids``: three tree
        objects, 201 pages to MuPDF, which counts every reference. Refused
        with the page message, which is true; 200 references pass."""
        with self._doc(repeated_kid_pdf(MAX_CROP_PAGES)) as doc:
            check_pdf_page_content(doc, 0)
        with (
            self._doc(repeated_kid_pdf(MAX_CROP_PAGES + 1)) as doc,
            self.assertRaises(ScanTooLargeError) as caught,
        ):
            check_pdf_page_content(doc, 0)
        self.assertIn(f"more than {MAX_CROP_PAGES} pages", str(caught.exception))

    def test_a_huge_repeated_kid_array_is_read_no_further_than_the_work_bound(self) -> None:
        """One page named 200,000 times: refused having read no more of the
        array than the work bound allows, not all 200,000 entries.

        A private pin: how much of the array is read is invisible to
        ``check_pdf_page_content``, so ``_collection_refs`` is spied on."""
        lengths: list[int] = []
        real_collection_refs = pdf_content_walk._collection_refs

        def recording(*args: object, **kwargs: object) -> list[int]:
            refs = real_collection_refs(*args, **kwargs)  # type: ignore[arg-type]
            lengths.append(len(refs))
            return refs

        with (
            self._doc(repeated_kid_pdf(200_000)) as doc,
            patch.object(pdf_content_walk, "_collection_refs", recording),
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_page_content(doc, 0)
        self.assertLessEqual(max(lengths), pdf_content_walk._CROP_PAGE_BOUND.work)

    def test_a_crop_at_the_bound_under_single_kid_inner_nodes_passes(self) -> None:
        """Single-kid wrappers at the crop bound: the spec does not require
        an inner ``/Pages`` node to have two or more kids. 200 pages each under one single-kid
        wrapper, and 134 each under two, are crops MuPDF renders."""
        for pages, wrap in ((MAX_CROP_PAGES, 1), (134, 2), (MAX_CROP_PAGES, 0)):
            with (
                self.subTest(pages=pages, wrap=wrap),
                self._doc(wrapped_page_tree_pdf(pages, wrap=wrap)) as doc,
            ):
                check_pdf_page_content(doc, pages - 1)

    def test_the_crop_bound_stops_a_long_parent_climb_early(self) -> None:
        """A one-page tree whose page's ``/Parent`` chain runs through 20,000
        objects outside the tree: the climb reads at most a bound's worth.

        A private pin: the refusal alone would not show how far the climb
        went, so ``_parent`` is spied on."""
        climbing = MagicMock(wraps=pdf_content_walk._parent)
        with (
            self._doc(long_parent_chain_pdf(20_000)) as doc,
            patch.object(pdf_content_walk, "_parent", climbing),
            self.assertRaises(ScanRejectedError),
        ):
            check_pdf_page_content(doc, 0)
        self.assertLessEqual(climbing.call_count, pdf_content_walk._CROP_PAGE_BOUND.work)

    def test_a_short_parent_chain_outside_the_tree_still_passes(self) -> None:
        """The climb bound refuses only a chain longer than any real tree
        under the page bound could have; a short odd one is walked as before."""
        with self._doc(long_parent_chain_pdf(3)) as doc:
            check_pdf_page_content(doc, 0)


class ContentStreamBombTests(unittest.TestCase):
    """Task 11b: a small PDF whose page content inflates to hundreds of MB
    must be refused from its raw streams, without inflating it."""

    def test_bomb_pdf_is_small_but_inflates_far_past_the_cap(self) -> None:
        data = page_bomb_pdf(112_000_000)
        self.assertLess(len(data), 400_000)

    def test_a_page_content_bomb_is_rejected_quickly_without_inflating_it(self) -> None:
        data = page_bomb_pdf(112_000_000)
        tracemalloc.start()
        started = time.perf_counter()
        try:
            with self.assertRaises(ScanTooLargeError) as ctx:
                check_pdf_content_bytes(data)
            elapsed = time.perf_counter() - started
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertIn("drawing", str(ctx.exception))
        self.assertLess(elapsed, 2.0)
        self.assertLess(peak, 64_000_000)  # 1 MB chunks, never the 112 MB

    def test_a_form_xobject_bomb_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(xobject_bomb_pdf(112_000_000))

    def test_a_form_xobject_reachable_twice_is_counted_once(self) -> None:
        # 5 MB once is under the 8 MB page cap; counted twice it would trip it.
        check_pdf_content_bytes(xobject_bomb_pdf(5_000_000))

    def test_page_and_scan_caps_are_the_documented_values(self) -> None:
        self.assertEqual((MAX_PAGE_CONTENT_BYTES, MAX_SCAN_CONTENT_BYTES), (8_000_000, 64_000_000))

    def test_content_just_under_the_page_cap_passes(self) -> None:
        check_pdf_content_bytes(page_bomb_pdf(MAX_PAGE_CONTENT_BYTES - 100_000))

    def test_the_scan_cap_binds_across_pages(self) -> None:
        # 9 pages x 7.5 MB = 67.5 MB: every page under its cap, the scan over its.
        raw = flate_bomb_ops(7_500_000)
        pages = [
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {12 + i} 0 R >>"
            ).encode()
            for i in range(9)
        ]
        streams = [pdf_stream(b"/Filter /FlateDecode", raw) for _ in range(9)]
        kids = " ".join(f"{3 + i} 0 R" for i in range(9))
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            f"<< /Type /Pages /Kids [{kids}] /Count 9 >>".encode(),
            *pages,
            *streams,
        ]
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(assemble_pdf(objects))
        self.assertIn("whole scan", str(ctx.exception))

    def test_an_unfiltered_stream_is_measured_by_its_raw_length(self) -> None:
        check_pdf_content_bytes(filtered_page_pdf(b"", b"q /Im0 Do Q"))
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(filtered_page_pdf(b"", b"0 0 m 1 1 l S\n" * 700_000))

    def test_an_unknown_content_filter_is_rejected_as_unsupported(self) -> None:
        for entry in (b"/Filter /LZWDecode", b"/Filter [/ASCIIHexDecode /FlateDecode]"):
            with self.assertRaises(ScanUnsupportedEncodingError) as ctx:
                check_pdf_content_bytes(filtered_page_pdf(entry, b"00>"))
            self.assertIsInstance(ctx.exception, ScanRejectedError)
            self.assertIn("re-export", str(ctx.exception))
            # The raw filter token is attacker-controlled
            # PDF syntax, not information a re-export needs -- must not leak.
            self.assertNotIn("LZW", str(ctx.exception))
            self.assertNotIn("ASCIIHex", str(ctx.exception))

    def test_a_one_element_flate_array_is_accepted(self) -> None:
        # `[/FlateDecode]` is a legitimate spelling.
        check_pdf_content_bytes(filtered_page_pdf(b"/Filter [/FlateDecode]", flate_bomb_ops(1_000)))
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(
                filtered_page_pdf(b"/Filter [/FlateDecode]", flate_bomb_ops(9_000_000))
            )

    def test_the_fl_abbreviation_is_accepted(self) -> None:
        # `/Fl` is the inline-image abbreviation (Table 93).
        check_pdf_content_bytes(filtered_page_pdf(b"/Filter /Fl", flate_bomb_ops(1_000)))

    def test_an_indirect_filter_naming_flatedecode_is_accepted(self) -> None:
        # `/Filter 5 0 R` where object 5 is `/FlateDecode`.
        check_pdf_content_bytes(indirect_filter_page_pdf(flate_bomb_ops(1_000)))

    def test_a_corrupt_flate_stream_counts_what_it_yielded(self) -> None:
        # pdfium renders what it can of a truncated stream; so should the cap.
        truncated = flate_bomb_ops(100_000)[:-40]
        check_pdf_content_bytes(filtered_page_pdf(b"/Filter /FlateDecode", truncated))

    def test_unparseable_and_encrypted_bytes_pass(self) -> None:
        check_pdf_content_bytes(b"%PDF-1.4 fake")
        check_pdf_content_bytes(b"not a pdf")

    def test_the_committed_fixture_passes_with_room_to_spare(self) -> None:
        _require_committed_fixture(_FIXTURE)
        check_pdf_content_bytes(_FIXTURE.read_bytes())
        doc = pymupdf.open(str(_FIXTURE))
        try:
            largest = max(
                sum(
                    decoded_stream_size(doc, xref, budget=MAX_PAGE_CONTENT_BYTES, page_index=i)
                    for xref in doc[i].get_contents()
                )
                for i in range(doc.page_count)
            )
        finally:
            doc.close()
        self.assertLess(largest, 1_000)  # a scanned page is `q ... cm /Im0 Do Q`

    def test_the_committed_fixture_passes_the_upload_check(self) -> None:
        _require_committed_fixture(_FIXTURE)
        check_scan_bytes(_FIXTURE.read_bytes())

    def test_check_scan_bytes_applies_the_content_cap_to_pdfs(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(page_bomb_pdf(112_000_000))


class ImageXObjectBombTests(unittest.TestCase):
    """A declared image size the renderer would allocate: an image XObject
    declaring more pixels than MAX_DECODE_PX is refused from its
    dictionary, on the page or inside a Form XObject, without reading the
    image stream."""

    def test_a_declared_1_6_gigapixel_image_is_rejected(self) -> None:
        data = image_bomb_pdf(40_000, 40_000)
        self.assertLess(len(data), 2_000)  # one grey pixel; only the header lies
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(data)
        self.assertIn("megapixel", str(ctx.exception))

    def test_an_oversized_image_inside_a_form_xobject_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(image_bomb_pdf(40_000, 40_000, nested=True))

    def test_a_600_dpi_a4_scan_image_passes(self) -> None:
        check_pdf_content_bytes(image_bomb_pdf(4_960, 7_016))  # 34.8 Mpx, under 40 Mpx

    def test_check_scan_bytes_applies_the_image_cap_to_pdfs(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(image_bomb_pdf(40_000, 40_000))


class AnnotationPatternType3BombTests(unittest.TestCase):
    """Annotation appearance streams, tiling
    patterns and Type3 CharProcs must count toward the same content
    budgets -- both renderers (pdfium at extraction, pymupdf at the crop
    and preview routes) draw all three, not just page content and Form
    XObjects."""

    def test_an_annotation_appearance_stream_bomb_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(annot_ap_bomb_pdf(112_000_000))
        self.assertIn("drawing", str(ctx.exception))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(annot_ap_bomb_pdf(112_000_000))

    def test_a_tiling_pattern_bomb_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(tiling_pattern_bomb_pdf(112_000_000))
        self.assertIn("drawing", str(ctx.exception))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(tiling_pattern_bomb_pdf(112_000_000))

    def test_a_type3_charproc_bomb_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(type3_charproc_bomb_pdf(112_000_000))
        self.assertIn("drawing", str(ctx.exception))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(type3_charproc_bomb_pdf(112_000_000))

    def test_a_form_xobject_cycle_terminates(self) -> None:
        # Two Form XObjects referencing each other: must return, not hang.
        check_pdf_content_bytes(form_xobject_cycle_pdf())

    def test_a_form_xobject_drawn_many_times_is_counted_once(self) -> None:
        # 5 MB once is under the page cap; the page draws it 500 times, but
        # /Resources lists it once, so the walk visits (and counts) it once.
        # Repeated *rendering* cost is a separate, still-open concern -- see
        # repeated_xobject_pdf's docstring and the report's follow-up.
        check_pdf_content_bytes(repeated_xobject_pdf(times=500, inflated_bytes=5_000_000))

    def test_hitting_the_object_cap_is_rejected(self) -> None:
        """A page whose resources list as many Form XObjects as the per-page
        object cap: with its content stream, one object past it, so refused
        with the cap's own message. Observed through ``check_pdf_content_bytes``
        at the real cap, read from ``pdf_content_walk``, whose global the walk
        reads."""
        cap = pdf_content_walk._MAX_OBJECTS_PER_PAGE
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(many_form_xobjects_pdf(cap))
        self.assertIn("drawing objects", str(ctx.exception))
        self.assertEqual(str(ctx.exception), scan_limits._TOO_MANY_OBJECTS_MESSAGE.format(page=1))

    def test_a_page_at_the_object_cap_passes(self) -> None:
        """One Form XObject fewer: the walk meets exactly the cap's worth of
        objects, and the cap refuses only past it. Observed through
        ``check_pdf_content_bytes`` at the real cap."""
        check_pdf_content_bytes(many_form_xobjects_pdf(pdf_content_walk._MAX_OBJECTS_PER_PAGE - 1))

    def test_an_indirect_xobject_dict_bomb_is_rejected(self) -> None:
        # An indirect name map: /Resources << /XObject 6 0 R >> --
        # object 6 (not /Resources itself) is the name->ref map.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(indirect_xobject_dict_bomb_pdf(112_000_000))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(indirect_xobject_dict_bomb_pdf(112_000_000))

    def test_an_indirect_ap_state_dict_bomb_is_rejected(self) -> None:
        # An indirect appearance-state dict: /AP << /N 6 0 R >> -- object 6 is the
        # /Off//On appearance-state dict, not the appearance stream itself.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(indirect_ap_state_bomb_pdf(112_000_000))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(indirect_ap_state_bomb_pdf(112_000_000))

    def test_an_extgstate_smask_transparency_group_bomb_is_rejected(self) -> None:
        # An /SMask reached through /ExtGState: its /G is a Form
        # XObject the renderer draws.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(extgstate_smask_bomb_pdf(112_000_000))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(extgstate_smask_bomb_pdf(112_000_000))

    def test_a_deep_plain_dict_chain_bomb_is_rejected(self) -> None:
        # A 2,000-deep chain of plain dicts: a walk that recursed into each
        # next-level plain dict via a direct Python call exceeded the
        # recursion limit before the bomb at the end of the chain was ever
        # reached, and the resulting RecursionError used to be swallowed
        # silently.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(
                deep_plain_dict_chain_bomb_pdf(depth=2000, inflated_bytes=112_000_000)
            )

    def test_a_deep_form_xobject_chain_bomb_is_rejected(self) -> None:
        # A 2,000-deep chain of nested Form XObjects: the same
        # recursion-depth hole, for an entirely ordinary chain of
        # legitimate forms. `page.get_images(full=True)` itself
        # independently walks nested Form XObjects looking for images and
        # hits the identical RecursionError on this fixture -- caught by
        # check_pdf_content's new fail-closed wrapper and turned into a
        # plain ScanRejectedError (not specifically ScanTooLargeError,
        # since it is pymupdf's own image-enumeration call that raises
        # here, not this module's byte-budget check).
        with self.assertRaises(ScanRejectedError):
            check_pdf_content_bytes(
                deep_xobject_chain_bomb_pdf(depth=2000, inflated_bytes=112_000_000)
            )

    def test_an_unexpected_error_during_the_walk_rejects_rather_than_passes(self) -> None:
        """Fail closed: a bug or unforeseen pymupdf quirk inside the
        resource-graph walk itself rejects the file, never passes it.

        Observed through ``check_pdf_content_bytes``: the quirk is pymupdf's
        own ``Document.xref_get_keys`` raising, which only the walk calls,
        and the refusal is the walk's own message for page 1."""
        with (
            patch.object(pymupdf.Document, "xref_get_keys", side_effect=RuntimeError("boom")),
            self.assertRaises(ScanRejectedError) as ctx,
        ):
            check_pdf_content_bytes(filtered_page_pdf(b"", b"q Q"))
        self.assertNotIsInstance(ctx.exception, ScanTooLargeError)
        self.assertEqual(str(ctx.exception), scan_limits._WALK_FAILED_MESSAGE.format(page=1))

    def test_a_non_resource_key_pointing_at_the_pages_node_is_never_walked(self) -> None:
        """``/Poison`` is not a resource category (ISO 32000-1 Table 33), so
        no renderer can reach anything through it and the walk does not read
        it at all. The in-category version of this attack is
        ``page_tree_poison_pdf``.

        Observed through all three entry points: the walk refuses every
        page-tree node it reaches, so a walk that followed ``/Poison`` into
        the ``/Pages`` node would refuse this file instead of passing it."""
        data = resources_entry_pointing_at_pages_node_pdf()
        check_pdf_content_bytes(data)  # must not raise
        check_scan_bytes(data)
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            check_pdf_page_content(doc, 0)


class ImageMaskBombTests(unittest.TestCase):
    """An image's /SMask and stream-valued /Mask
    are themselves image objects with their own declared size, and pdfium
    decodes each at that declared size to render it -- same rule as the
    image itself."""

    def test_a_declared_smask_bomb_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(smask_bomb_pdf(40_000, 40_000))
        self.assertIn("megapixel", str(ctx.exception))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(smask_bomb_pdf(40_000, 40_000))

    def test_a_600_dpi_smask_passes(self) -> None:
        check_pdf_content_bytes(smask_bomb_pdf(4_960, 7_016))  # 34.8 Mpx

    def test_an_smask_with_an_indirect_width_is_rejected(self) -> None:
        # An indirect /Width: /Width 7 0 R where object 7 is a bare
        # `40000` -- used to silently pass (kind != "int") without checking.
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(indirect_smask_dimension_bomb_pdf(40_000, 40_000))
        self.assertIn("megapixel", str(ctx.exception))

    def test_an_smask_with_a_real_number_width_is_rejected(self) -> None:
        # A real-number /Width: /Width 40000.0 (pymupdf's "float" kind, not
        # "int") used to make _resolve_int return None without checking.
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(real_smask_dimension_bomb_pdf(40000.0, 40_000))
        self.assertIn("megapixel", str(ctx.exception))


class PageTreeIdentityTests(unittest.TestCase):
    """The page tree is recognised by object identity -- the catalog, every
    page and every node reached through ``/Kids``, collected before any page
    is walked -- never by resource names or ``/Type`` values, which the
    PDF's author chooses and the renderer ignores. Reaching it from a page's
    drawing resources, ``/Contents`` or ``/Annots`` rejects the file."""

    def test_a_form_filed_under_a_page_tree_key_name_is_rejected(self) -> None:
        # In an indirect /XObject name map these are author-chosen resource
        # names the renderer draws by, like any other name.
        for name in ("P", "Contents", "Parent", "Kids", "Annots", "B", "Dest"):
            with self.subTest(name=name), self.assertRaises(ScanTooLargeError):
                check_pdf_content_bytes(indirect_xobject_dict_bomb_pdf(112_000_000, name=name))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(indirect_xobject_dict_bomb_pdf(112_000_000, name="P"))

    def test_an_appearance_state_named_contents_is_rejected(self) -> None:
        # /AP << /N 6 0 R >>, object 6 = << /Off .. /Contents 8 0 R >>,
        # /AS /Contents selects the bomb.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(indirect_ap_state_bomb_pdf(112_000_000, state="Contents"))

    def test_a_form_xobject_typed_as_a_page_tree_node_is_rejected(self) -> None:
        # The renderer draws by /Subtype /Form and ignores /Type.
        for type_name in ("Page", "Pages", "Catalog"):
            with self.subTest(type_name=type_name), self.assertRaises(ScanTooLargeError):
                check_pdf_content_bytes(
                    typed_form_xobject_bomb_pdf(112_000_000, type_name=type_name)
                )

    def test_containers_typed_as_fonts_are_still_walked(self) -> None:
        # A name map, a tiling pattern or a graphics state labelled
        # /Type /Font is drawn exactly as if it were not.
        cases = {
            "xobject map": indirect_xobject_dict_bomb_pdf(
                112_000_000, map_entries=b"/Type /Font /Subtype /TrueType"
            ),
            "tiling pattern": tiling_pattern_bomb_pdf(112_000_000, type_name="Font"),
            "extgstate": extgstate_smask_bomb_pdf(112_000_000, gs_type="Font"),
        }
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(ScanTooLargeError):
                check_pdf_content_bytes(data)

    def test_a_graphics_state_also_filed_as_a_font_is_still_walked(self) -> None:
        # One object under both /Font and /ExtGState: meeting it first as a
        # font must not stop it being walked as the graphics state it is.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(extgstate_smask_bomb_pdf(112_000_000, also_as_font=True))

    def test_inherited_resources_are_walked(self) -> None:
        # /Resources on the /Pages parent, none on the page: both renderers
        # inherit it (ISO 32000-1 Table 30).
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(inherited_resources_bomb_pdf(112_000_000))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(inherited_resources_bomb_pdf(112_000_000))

    def test_a_large_embedded_font_program_is_not_page_content(self) -> None:
        # Guard: a font reached through /Font is not expanded, so its
        # 9 MB program (over the 8 MB page cap) does not count.
        check_pdf_content_bytes(embedded_font_pdf(9_000_000))

    def test_a_poisoned_name_map_is_rejected_without_climbing(self) -> None:
        """Page 0's indirect /XObject map also names the catalog, a
        /Type-less /Pages root or a /Type-less sibling page. Reaching the
        page tree from drawing resources rejects the file -- by identity,
        before the node is expanded, so the siblings' 5 MB forms are never
        counted (an over-count would raise ScanTooLargeError instead).

        Observed through all three entry points, each refusing with the
        walk's malformed-structure message for page 1: expanding a tree node
        would instead count a sibling's form on top of page 0's and refuse
        the page as too large, and skipping it would pass the file."""
        malformed = scan_limits._MALFORMED_STRUCTURE_MESSAGE.format(page=1)
        cases = {
            "all three": b"/Cat 1 0 R /Root 2 0 R /Sib 5 0 R",
            "catalog": b"/Cat 1 0 R",
            "root": b"/Root 2 0 R",
            "sibling": b"/Sib 5 0 R",
        }
        for label, poison in cases.items():
            with self.subTest(label):
                data = page_tree_poison_pdf(form_bytes=5_000_000, poison=poison)
                for check in (check_pdf_content_bytes, check_scan_bytes):
                    with self.assertRaises(ScanRejectedError) as ctx:
                        check(data)
                    self.assertNotIsInstance(ctx.exception, ScanTooLargeError)
                    self.assertEqual(str(ctx.exception), malformed)
                with (
                    pymupdf.open(stream=data, filetype="pdf") as doc,  # type: ignore[no-untyped-call]
                    self.assertRaises(ScanRejectedError) as ctx,
                ):
                    check_pdf_page_content(doc, 0)
                self.assertEqual(str(ctx.exception), malformed)

    def test_a_page_tree_node_used_as_an_appearance_state_dict_is_rejected(self) -> None:
        # The /Pages root or a sibling page doubles as page 0's /AP /N state
        # dict, whose selected state is a Form XObject bomb.
        for node in ("root", "sibling"):
            with self.subTest(node=node):
                data = tree_node_ap_state_bomb_pdf(112_000_000, node=node)
                with self.assertRaises(ScanRejectedError):
                    check_pdf_content_bytes(data)
                with self.assertRaises(ScanRejectedError):
                    check_scan_bytes(data)

    def test_a_sibling_page_used_as_a_soft_mask_is_rejected(self) -> None:
        # An ordinary ExtGState names the sibling page as its /SMask; the
        # page's extra /G is the bomb. The tree is met inside a container.
        data = sibling_page_as_soft_mask_bomb_pdf(112_000_000)
        with self.assertRaises(ScanRejectedError) as ctx:
            check_pdf_content_bytes(data)
        self.assertNotIsInstance(ctx.exception, ScanTooLargeError)

    def test_a_tree_node_already_listed_as_contents_or_annotation_is_rejected(self) -> None:
        # The sibling page is listed in page 0's /Annots or /Contents before
        # the annotation's /AP reaches it: handled once already, it must be
        # rejected, not skipped.
        for seed in ("annots", "contents"):
            with self.subTest(seed=seed):
                data = seeded_page_tree_bomb_pdf(112_000_000, seed=seed)
                with self.assertRaises(ScanRejectedError):
                    check_pdf_content_bytes(data)
                with self.assertRaises(ScanRejectedError):
                    check_scan_bytes(data)

    def test_a_tree_node_is_rejected_even_when_already_seen(self) -> None:
        # Pins the order of the walk's checks: the tree test runs before the
        # visited-set test, so a tree node pre-seeded into `seen` (as
        # /Contents or another role could) still rejects. A private pin, one
        # of the two orderings the #262 spec keeps: no entry point can seed
        # `seen` with a tree node before the walk meets it.
        doc = pymupdf.open(stream=links_to_sibling_pages_pdf(), filetype="pdf")
        try:
            tree = pdf_content_walk._page_tree(doc, bound=pdf_content_walk._SCAN_PAGE_BOUND)
            walk = pdf_content_walk._PageWalk(
                page_index=0, tree=tree.xrefs, budget=pdf_content_walk._ContentBudget()
            )
            walk.seen.add(5)  # the sibling page
            with self.assertRaises(ScanRejectedError):
                pdf_content_walk._walk_resource_graph(doc, [(5, "any")], walk)
        finally:
            doc.close()

    def test_a_page_listed_in_annots_is_rejected(self) -> None:
        # Only the /Annots check reaches this page-tree node: the listed
        # page has no /AP and nothing else of page 0 names it.
        data = sibling_page_listed_as_annotation_pdf()
        with self.assertRaises(ScanRejectedError) as ctx:
            check_pdf_content_bytes(data)
        self.assertNotIsInstance(ctx.exception, ScanTooLargeError)

    def test_a_contents_entry_that_is_not_a_stream_is_rejected(self) -> None:
        with self.assertRaises(ScanRejectedError) as ctx:
            check_pdf_content_bytes(non_stream_contents_pdf())
        self.assertNotIsInstance(ctx.exception, ScanTooLargeError)

    def test_links_to_a_sibling_page_pass(self) -> None:
        # /Dest, /A /GoTo, /P and /Popup all name pages or annotations the
        # renderer does not draw from; the walk follows only /AP.
        data = links_to_sibling_pages_pdf()
        check_pdf_content_bytes(data)
        check_scan_bytes(data)

    def test_a_deep_form_chain_bomb_is_rejected_by_the_walk_alone(self) -> None:
        # With pymupdf's own (recursive) image enumeration taken
        # out, the bomb at the end of the 2,000-deep chain is still found
        # by this module's iterative walk and refused as too large.
        with (
            patch.object(pymupdf.Page, "get_images", return_value=[]),
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_content_bytes(
                deep_xobject_chain_bomb_pdf(depth=2000, inflated_bytes=112_000_000)
            )

    def test_a_bogus_parent_does_not_hide_an_object_from_the_walk(self) -> None:
        """The page's /Parent names its annotation's appearance-state dict.
        The tree set comes from /Kids, so that dict is still expanded.

        Observed through both content checks: had the climb put the dict in
        the tree set, reaching it through ``/AP`` would be refused as
        malformed structure, a :class:`ScanRejectedError` that is not the
        :class:`ScanTooLargeError` the bomb behind it earns."""
        data = parent_poisoned_ap_state_bomb_pdf(112_000_000)
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(data)
        with (
            pymupdf.open(stream=data, filetype="pdf") as doc,  # type: ignore[no-untyped-call]
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_page_content(doc, 0)


class StreamRoleTests(unittest.TestCase):
    """A stream is walked by what a renderer does with it: an appearance
    stream is run as a form whatever its ``/Subtype`` says, and a
    ``/Subtype`` written as an indirect name reads the same as a direct one."""

    def test_an_appearance_stream_without_a_subtype_has_its_resources_walked(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(annot_ap_nested_bomb_pdf(112_000_000, ap_dict=b""))

    def test_an_appearance_stream_labelled_as_an_image_is_walked_as_a_form(self) -> None:
        ap_dict = (
            b"/Type /XObject /Subtype /Image /Width 1 /Height 1 "
            b"/ColorSpace /DeviceGray /BitsPerComponent 8"
        )
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(annot_ap_nested_bomb_pdf(112_000_000, ap_dict=ap_dict))

    def test_a_form_with_an_indirect_subtype_has_its_resources_walked(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(indirect_subtype_form_bomb_pdf(112_000_000))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(indirect_subtype_form_bomb_pdf(112_000_000))

    def test_a_type3_font_that_is_a_stream_has_its_glyphs_walked(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(type3_stream_font_bomb_pdf(112_000_000))

    def test_a_graphics_state_that_is_a_stream_is_walked_as_a_container(self) -> None:
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(stream_extgstate_smask_bomb_pdf(112_000_000))

    def test_an_xobject_also_listed_as_an_annotation_has_its_appearance_walked(self) -> None:
        # Walked first as an XObject, the same object's /AP is still read
        # when /Annots lists it.
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(xobject_also_listed_as_annotation_bomb_pdf(112_000_000))

    def test_a_form_also_used_as_a_graphics_state_is_expanded_in_full(self) -> None:
        # Met first as an /XObject, the same form is still expanded as the
        # graphics state it also is: its /SMask group is the bomb.
        data = form_also_graphics_state_bomb_pdf(112_000_000, xobject_first=True)
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(data)
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(data)

    def test_the_outcome_does_not_depend_on_visit_order(self) -> None:
        # The same shared object reached in two roles, in both orders.
        outcomes = []
        for xobject_first in (True, False):
            with self.subTest(xobject_first=xobject_first):
                with self.assertRaises(ScanTooLargeError) as ctx:
                    check_pdf_content_bytes(
                        form_also_graphics_state_bomb_pdf(112_000_000, xobject_first=xobject_first)
                    )
                outcomes.append(str(ctx.exception))
        self.assertEqual(len(set(outcomes)), 1)

    def test_a_content_stream_also_used_as_an_appearance_has_its_resources_walked(
        self,
    ) -> None:
        data = contents_also_appearance_bomb_pdf(112_000_000)
        with self.assertRaises(ScanTooLargeError):
            check_pdf_content_bytes(data)
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(data)

    def test_a_stamp_appearance_drawing_a_jpeg_passes(self) -> None:
        # Guard for the walk above: its image is met under /XObject and
        # size-checked, never counted as unmeasurable page content.
        data = stamp_with_jpeg_appearance_pdf()
        check_pdf_content_bytes(data)
        check_scan_bytes(data)

    def test_a_type3_dict_font_drawing_a_jpeg_from_its_resources_passes(self) -> None:
        # Pins that a plain dict container keeps its /Resources roles: read
        # as bare text instead, the JPEG would be met in the "any" role,
        # counted as content, and refused as an unmeasurable encoding.
        data = type3_dict_font_with_jpeg_pdf()
        check_pdf_content_bytes(data)
        check_scan_bytes(data)

    def test_an_image_labelled_appearance_declaring_40000_squared_is_rejected(self) -> None:
        # Pins that an image-labelled stream is pixel-checked in every role,
        # not only under /XObject: this one is reached only as an /AP /N.
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(image_labelled_appearance_pdf(40_000, 40_000))
        self.assertIn("1600 megapixels", str(ctx.exception))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(image_labelled_appearance_pdf(40_000, 40_000))


class WalkedImageTests(unittest.TestCase):
    """An image the walk reaches is pixel-checked
    there too -- ``page.get_images(full=True)`` does not list images inside
    annotation appearance streams or tiling patterns."""

    def test_an_oversized_image_in_an_annotation_appearance_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(annot_ap_image_bomb_pdf(40_000, 40_000))
        self.assertIn("megapixel", str(ctx.exception))
        with self.assertRaises(ScanTooLargeError):
            check_scan_bytes(annot_ap_image_bomb_pdf(40_000, 40_000))

    def test_an_oversized_image_in_a_tiling_pattern_is_rejected(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_pdf_content_bytes(tiling_pattern_image_bomb_pdf(40_000, 40_000))
        self.assertIn("megapixel", str(ctx.exception))

    def test_a_600_dpi_image_in_an_annotation_appearance_passes(self) -> None:
        check_pdf_content_bytes(annot_ap_image_bomb_pdf(4_960, 7_016))


class ReaderCoverageTests(unittest.TestCase):
    """Task 9b: the content check must cover every page a renderer will
    render, and fail closed when it cannot. MuPDF walks; pdfium renders
    extraction; where they disagree, or MuPDF cannot read a page it
    counted, the file is refused rather than passed unmeasured."""

    _BOMB = MAX_PAGE_CONTENT_BYTES + 1_000_000

    def test_a_bomb_only_pdfium_sees_is_refused_at_upload_and_in_the_content_check(
        self,
    ) -> None:
        """The reviewer's reproduction: MuPDF takes the ``/Type /Page`` node
        as page 1 and cannot load page 2; pdfium renders the bomb as page 2.
        A ``/Type /Page`` naming ``/Kids`` is refused as malformed before any
        page is walked."""
        data = page_kids_bomb_pdf(self._BOMB)
        for check in (check_scan_bytes, check_pdf_content_bytes):
            with self.subTest(check.__name__):
                with self.assertRaises(ScanRejectedError) as caught:
                    check(data)
                self.assertEqual(
                    str(caught.exception), scan_limits._PAGE_STRUCTURE_MALFORMED_MESSAGE
                )

    def test_the_equal_count_page_kids_bomb_is_refused(self) -> None:
        """Equal counts: both readers count 2 pages, but MuPDF numbers
        [P, C] while pdfium renders P's kid, a bomb, as page 1. Every page
        MuPDF numbered loads, and the counts agree -- refused because P, a
        ``/Type /Page``, names ``/Kids``."""
        data = page_kids_equal_count_bomb_pdf(self._BOMB)
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            self.assertEqual(doc.page_count, 2)
        for check in (check_scan_bytes, check_pdf_content_bytes):
            with self.subTest(check.__name__):
                with self.assertRaises(ScanRejectedError) as caught:
                    check(data)
                self.assertEqual(
                    str(caught.exception), scan_limits._PAGE_STRUCTURE_MALFORMED_MESSAGE
                )

    def test_pages_the_tree_holds_but_mupdf_does_not_number_are_refused(self) -> None:
        """Defence in depth: the set of pages the tree
        descent finds must be the set MuPDF numbers. ``/Count 1`` over two
        real kids: both readers number one page and never render the other,
        so the file is malformed, and refused whatever the ``/Kids`` rule
        catches. Equal sets pass (a flat tree, a repeated kid)."""
        with self.assertRaises(ScanRejectedError) as caught:
            check_pdf_content_bytes(wide_page_tree_pdf(2, count=1))
        self.assertEqual(str(caught.exception), scan_limits._PAGE_STRUCTURE_MALFORMED_MESSAGE)
        check_pdf_content_bytes(wide_page_tree_pdf(2, count=2))
        check_pdf_content_bytes(repeated_kid_pdf(3))

    def test_readers_that_disagree_on_the_page_count_are_refused(self) -> None:
        """No ``/Count``, or ``/Count 0``: MuPDF sees no pages, so its walk
        measures nothing, while pdfium renders both, bomb included."""
        for count_entry in (b"", b"/Count 0"):
            data = uncounted_bomb_pdf(self._BOMB, count_entry=count_entry)
            with self.subTest(count_entry=count_entry):
                with self.assertRaises(ScanRejectedError) as caught:
                    check_scan_bytes(data)
                self.assertEqual(str(caught.exception), scan_limits._PAGE_COUNT_UNREADABLE_MESSAGE)

    def test_a_page_count_mupdf_cannot_read_is_refused(self) -> None:
        """``/Count -1``: MuPDF's own ``page_count`` raises. Opened but not
        countable is not "cannot open": refused, not swallowed."""
        data = uncounted_bomb_pdf(self._BOMB, count_entry=b"/Count -1")
        for check in (check_scan_bytes, check_pdf_content_bytes):
            with self.subTest(check.__name__):
                with self.assertRaises(ScanRejectedError) as caught:
                    check(data)
                self.assertEqual(str(caught.exception), scan_limits._PAGE_COUNT_UNREADABLE_MESSAGE)

    def test_an_overstated_count_is_refused_not_swallowed(self) -> None:
        """The guard probe's file: ``/Count 5`` over 3 real pages. Upload and
        the whole-document check refuse it; the crop route's page-scoped
        check refuses a missing page with a ``ScanRejectedError``, which that
        route answers with its 422, and still passes a real one."""
        data = overstated_count_pdf(3, count=5)
        for check in (check_scan_bytes, check_pdf_content_bytes):
            with self.subTest(check.__name__):
                with self.assertRaises(ScanRejectedError) as caught:
                    check(data)
                self.assertIn("Page 4 of this PDF could not be read", str(caught.exception))
        with pymupdf.open(stream=data, filetype="pdf") as doc:  # type: ignore[no-untyped-call]
            check_pdf_page_content(doc, 2)
            with self.assertRaises(ScanRejectedError):
                check_pdf_page_content(doc, 3)

    def test_a_deep_chain_is_refused_at_upload(self) -> None:
        """pdfium cannot plan a 2,000-deep chain, which used to end the upload
        check before the MuPDF check ran. It runs now, and its work bound
        refuses the chain."""
        with self.assertRaises(ScanTooLargeError) as caught:
            check_scan_bytes(deep_page_chain_pdf(2_000))
        self.assertEqual(str(caught.exception), scan_limits._PAGE_TREE_TOO_COMPLEX_MESSAGE)

    def test_a_file_mupdf_opened_but_could_not_walk_fails_closed(self) -> None:
        """Only "MuPDF will not open it at all" is exempt; anything else going
        wrong once it has is a refusal.

        Observed through ``check_pdf_content_bytes``: the file opens, then
        pymupdf's own ``Document.xref_length`` (the content check's first
        read, outside its walk's handler) raises, and the refusal is the
        "could not be checked" message, not a pass."""
        data = _pdf_bytes((595.0, 842.0))
        failing = patch.object(pymupdf.Document, "xref_length", side_effect=RuntimeError("x"))
        with failing, self.assertRaises(ScanRejectedError) as caught:
            check_pdf_content_bytes(data)
        self.assertEqual(str(caught.exception), scan_limits._UNCHECKABLE_MESSAGE)

    def test_a_pdf_only_pdfium_can_open_is_refused(self) -> None:
        """pdfium counted pages MuPDF could not open the file to measure: the
        two readers disagree, so refused. With no pdfium count (pdfium could
        not open it either) it passes, as garbage bytes always have."""
        data = _pdf_bytes((595.0, 842.0))
        with patch.object(pdf_canonical.pymupdf, "open", side_effect=RuntimeError("x")):
            with self.assertRaises(ScanRejectedError):
                check_pdf_content_bytes(data, pdfium_pages=1)
            check_pdf_content_bytes(data)

    def test_ordinary_pdfs_still_pass_upload(self) -> None:
        check_scan_bytes(_pdf_bytes((595.0, 842.0), (595.0, 842.0)))
        check_scan_bytes(born_digital_text_pdf(pages=MAX_SCAN_PAGES))
        check_scan_bytes(wrapped_page_tree_pdf(MAX_SCAN_PAGES, wrap=2))
        check_scan_bytes(b"%PDF-1.4 fake")

    def test_the_committed_fixture_still_passes_upload(self) -> None:
        _require_committed_fixture(_FIXTURE)
        check_scan_bytes(_FIXTURE.read_bytes())


class PieceInfoTests(unittest.TestCase):
    """#261: a form's ``/PieceInfo`` and ``/Metadata`` are not drawing data
    (ISO 32000-1 sections 14.5 and 14.3.2). pdfTeX copies Illustrator's
    private streams into every page's form; the walk must not count them,
    but an object also reachable through a drawn key still is."""

    def test_a_pdftex_figure_with_private_data_on_every_page_passes(self) -> None:
        """2 x 1 MB on each of 40 pages is 80 MB counted, over the whole-scan cap."""
        self.assertIsNone(check_scan_bytes(pdftex_included_figure_pdf(1_000_000, 40)))

    def test_a_single_page_figure_with_nine_megabytes_of_private_data_passes(self) -> None:
        self.assertIsNone(check_scan_bytes(pdftex_included_figure_pdf(4_500_000, 1)))

    def test_private_data_also_drawn_is_still_counted(self) -> None:
        """The skip is on the edge: the same stream under a drawn key counts."""
        with self.assertRaises(ScanTooLargeError) as caught:
            check_scan_bytes(pdftex_included_figure_pdf(9_000_000, 1, draw_private=True))
        self.assertIn("Page 1", str(caught.exception))

    def test_private_data_naming_the_page_tree_is_accepted_and_renders_alike(self) -> None:
        data = pdftex_included_figure_pdf(1000, 1, private_names_page_tree=True)
        self.assertIsNone(check_scan_bytes(data))
        rewritten = canonical_pdf_bytes(data)
        self.assertEqual(self._pdfium_grey(rewritten), self._pdfium_grey(data))

    def test_metadata_streams_are_not_counted(self) -> None:
        xmp = pdf_stream(
            b"/Type /Metadata /Subtype /XML /Filter /FlateDecode", flate_bomb_ops(9_000_000)
        )
        form = pdf_stream(
            b"/Type /XObject /Subtype /Form /BBox [0 0 200 200] /Metadata 6 0 R",
            b"q 0 0 1 rg 10 10 100 100 re f Q",
        )
        data = assemble_pdf(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
                b"/Resources << /XObject << /Fig 5 0 R >> >> >>",
                pdf_stream(b"", b"q /Fig Do Q"),
                form,
                xmp,
            ]
        )
        self.assertIsNone(check_scan_bytes(data))

    @staticmethod
    def _pdfium_grey(data: bytes) -> list[bytes]:
        pdf = pdfium.PdfDocument(data)
        try:
            grey = []
            for index in range(len(pdf)):
                page = pdf[index]
                try:
                    bitmap = page.render(scale=0.5)
                    try:
                        grey.append(bitmap.to_pil().convert("L").tobytes())
                    finally:
                        bitmap.close()
                finally:
                    page.close()
            return grey
        finally:
            pdf.close()


class ContainerKeyTests(unittest.TestCase):
    """A ``/CharProcs`` dict or an appearance-state dict names what it holds
    by arbitrary keys a renderer dereferences to draw. A glyph or a state
    named ``/PieceInfo``, ``/Metadata`` or ``/Resources`` is drawn like any
    other, so the walk counts it: the #261 skip applies only to a Form
    XObject drawn under ``/XObject``, and ``/Resources`` is read by category
    only when it names a dictionary."""

    _NINE_MB = 9_000_000

    def _assert_page_refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as caught:
            check_scan_bytes(data)
        self.assertIn("Page 1", str(caught.exception))

    def test_a_type3_glyph_named_pieceinfo_is_counted(self) -> None:
        self._assert_page_refused(type3_glyph_named_pdf(b"PieceInfo", self._NINE_MB))

    def test_a_type3_glyph_named_metadata_is_counted(self) -> None:
        self._assert_page_refused(type3_glyph_named_pdf(b"Metadata", self._NINE_MB))

    def test_a_type3_glyph_named_resources_is_counted(self) -> None:
        self._assert_page_refused(type3_glyph_named_pdf(b"Resources", self._NINE_MB))

    def test_an_appearance_state_named_metadata_is_counted(self) -> None:
        self._assert_page_refused(appearance_state_named_pdf(b"Metadata", self._NINE_MB))

    def test_an_appearance_state_named_pieceinfo_is_counted(self) -> None:
        self._assert_page_refused(appearance_state_named_pdf(b"PieceInfo", self._NINE_MB))

    def test_an_appearance_state_named_resources_is_counted(self) -> None:
        self._assert_page_refused(appearance_state_named_pdf(b"Resources", self._NINE_MB))

    def test_charprocs_that_is_also_a_drawn_form_is_counted(self) -> None:
        self._assert_page_refused(type3_charprocs_is_drawn_form_pdf(self._NINE_MB))

    def test_charprocs_drawn_as_a_form_first_is_still_counted_as_charprocs(self) -> None:
        """The walk meets the holder under ``/XObject`` before it meets it as
        ``/CharProcs``: the skipped edge is followed on the second meeting."""
        self._assert_page_refused(type3_charprocs_is_drawn_form_pdf(self._NINE_MB, form_first=True))

    def test_an_appearance_resources_image_is_still_checked_as_an_image(self) -> None:
        """A real ``/Resources`` dict on an appearance stream is read by
        category: its 9 MB image is pixel-checked, not counted as content."""
        image = pdf_stream(
            b"/Type /XObject /Subtype /Image /Width 1500 /Height 2000 "
            b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode",
            zlib.compress(bytes(1500 * 2000 * 3), 9),
        )
        data = assemble_pdf(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
                b"/Annots [5 0 R] >>",
                pdf_stream(b"", b"q Q"),
                b"<< /Type /Annot /Subtype /Stamp /Rect [10 10 300 300] /AP << /N 6 0 R >> >>",
                pdf_stream(
                    b"/Type /XObject /Subtype /Form /BBox [0 0 300 300] "
                    b"/Resources << /XObject << /Im 7 0 R >> >>",
                    b"q 300 0 0 300 0 0 cm /Im Do Q",
                ),
                image,
            ]
        )
        self.assertIsNone(check_scan_bytes(data))


def _declared_image_pdf(
    entries: bytes, *extra: bytes, width: int, height: int, data: bytes = b"\x00"
) -> bytes:
    """One page drawing image object 5, whose dictionary DECLARES ``width x height``.

    ``entries`` are the image's own keys after its size (colour space, depth,
    filter, masks); ``extra`` are objects 6 onwards for it to reference.
    The stream is ``data``, one byte unless a test needs a JPEG header: the
    walk judges the dictionary (and a DCT image's frame header) and never
    decodes.
    """
    image = pdf_stream(
        f"/Type /XObject /Subtype /Image /Width {width} /Height {height} ".encode() + entries,
        data,
    )
    return assemble_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            b"/Resources << /XObject << /Im0 5 0 R >> >> >>",
            pdf_stream(b"", b"q 595 0 0 842 0 0 cm /Im0 Do Q"),
            image,
            *extra,
        ]
    )


_BILEVEL = b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /FlateDecode"
_GREY = b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode"
_RGB = b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode"
#: An ``/ICCBased`` profile stream object declaring ``/N``; the profile bytes
#: are never read by the walk.
_ICC_N1 = pdf_stream(b"/N 1 /Alternate /DeviceGray", b"icc")
_ICC_N4 = pdf_stream(b"/N 4 /Alternate /DeviceCMYK", b"icc")
_GREY_DCT = b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /DCTDecode"


def _jpeg(mode: str = "L", **save: object) -> bytes:
    """A real 16x16 JPEG from Pillow; ``save`` passes ``progressive=True`` and the like."""
    buffer = io.BytesIO()
    Image.new(mode, (16, 16), 0 if mode == "CMYK" else 200).save(buffer, "JPEG", **save)
    return buffer.getvalue()


def _with_app_padding(jpeg: bytes, n_bytes: int) -> bytes:
    """``jpeg`` with ``n_bytes`` of APP15 segment bodies between SOI and the rest."""
    segments = bytearray()
    while n_bytes > 0:
        body = min(n_bytes, 65_000)
        segments += b"\xff\xef" + (body + 2).to_bytes(2, "big") + bytes(body)
        n_bytes -= body
    return jpeg[:2] + bytes(segments) + jpeg[2:]


def _sof_marker_set_to(jpeg: bytes, marker: int) -> bytes:
    """``jpeg`` with its SOF0 marker byte replaced (the segment layout is the same)."""
    at = jpeg.index(b"\xff\xc0")
    return jpeg[: at + 1] + bytes([marker]) + jpeg[at + 2 :]


class ImageModeCapTests(unittest.TestCase):
    """#273 item 3 (owner decision S6): an image inside a PDF is judged
    against ``decode_pixel_cap`` for the mode its dictionary declares, not
    the flat 40 Mpx colour cap. Bilevel and one-component grey get the grey
    ceilings (160 Mpx; 80 Mpx at 16 bits), measured inside both workers
    (Tasks 21 and 22) for no filter, Flate, CCITT G4 and a sequential
    one-component JPEG. Colour of any kind keeps the colour cap, as does
    anything unproven -- ``/Indexed``, an unknown colour space, JBIG2, JPX,
    a progressive or colour JPEG, any other filter or a filter chain, a
    1-bit colour image -- and any image drawn through a soft
    mask or stream mask, with the mask itself (Task 22 review)."""

    def _passes(self, data: bytes) -> None:
        self.assertIsNone(check_scan_bytes(data))

    def _refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(data)
        self.assertEqual(ctx.exception.reason, "image_px")
        self.assertIn("megapixels, which is too large to process safely", str(ctx.exception))

    def test_a_hundred_megapixel_bilevel_image_in_a_pdf_passes(self) -> None:
        self._passes(_declared_image_pdf(_BILEVEL, width=10_000, height=10_000))

    def test_a_hundred_megapixel_unfiltered_bilevel_image_passes(self) -> None:
        self._passes(
            _declared_image_pdf(
                b"/ColorSpace /DeviceGray /BitsPerComponent 1", width=10_000, height=10_000
            )
        )

    def test_an_image_mask_of_a_hundred_megapixels_passes(self) -> None:
        self._passes(
            _declared_image_pdf(
                b"/ImageMask true /Filter /FlateDecode", width=10_000, height=10_000
            )
        )

    def test_a_hundred_megapixel_ccitt_bilevel_image_passes(self) -> None:
        self._passes(
            _declared_image_pdf(
                b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /CCITTFaxDecode "
                b"/DecodeParms << /K -1 /Columns 10000 /Rows 10000 >>",
                width=10_000,
                height=10_000,
            )
        )

    def test_a_hundred_megapixel_eight_bit_grey_image_passes(self) -> None:
        self._passes(_declared_image_pdf(_GREY, width=10_000, height=10_000))

    def test_a_hundred_megapixel_sequential_grey_jpeg_passes(self) -> None:
        """Baseline (SOF0) and extended sequential (SOF1), one component each,
        as the first frame header within the first 256 KiB (64 KiB before #289)."""
        image_mask = b"/ImageMask true /Filter /DCTDecode"
        for name, entries, jpeg in (
            ("baseline", _GREY_DCT, _jpeg()),
            ("extended sequential", _GREY_DCT, _sof_marker_set_to(_jpeg(), 0xC1)),
            ("after 60 KiB of APP segments", _GREY_DCT, _with_app_padding(_jpeg(), 60 * 1024)),
            ("an image mask", image_mask, _jpeg()),
        ):
            with self.subTest(name):
                self._passes(_declared_image_pdf(entries, width=10_000, height=10_000, data=jpeg))

    def test_a_dct_image_that_is_not_a_sequential_grey_jpeg_keeps_the_colour_cap(self) -> None:
        """Task 22 review: a progressive grey JPEG at 159 Mpx cost 68% of the
        extraction worker's limit, and a JPEG holding 3 or 4 components decodes
        as such whatever the dictionary says. Only the stream's first frame
        header vouches for a DCT image; without one it keeps 40 Mpx."""
        for name, entries, jpeg in (
            ("progressive", _GREY_DCT, _jpeg(progressive=True)),
            ("lossless frame", _GREY_DCT, _sof_marker_set_to(_jpeg(), 0xC3)),
            ("arithmetic frame", _GREY_DCT, _sof_marker_set_to(_jpeg(), 0xC9)),
            ("three components", _GREY_DCT, _jpeg("RGB")),
            ("four components", _GREY_DCT, _jpeg("CMYK")),
            ("not a JPEG", _GREY_DCT, b"\x00" * 64),
            ("cut off before its frame header", _GREY_DCT, _jpeg()[:20]),
            ("frame header past 256 KiB", _GREY_DCT, _with_app_padding(_jpeg(), 300 * 1024)),
            (
                "an image mask holding a colour JPEG",
                b"/ImageMask true /Filter /DCTDecode",
                _jpeg("RGB"),
            ),
        ):
            with self.subTest(name):
                self._refused(_declared_image_pdf(entries, width=10_000, height=10_000, data=jpeg))

    def test_a_hundred_megapixel_eight_bit_grey_image_passes_icc_based_n1(self) -> None:
        self._passes(
            _declared_image_pdf(
                b"/ColorSpace [/ICCBased 6 0 R] /BitsPerComponent 8 /Filter /FlateDecode",
                _ICC_N1,
                width=10_000,
                height=10_000,
            )
        )

    def test_grey_spelled_indirectly_or_as_cal_gray_passes(self) -> None:
        for entries, extra in (
            (b"/ColorSpace 6 0 R /BitsPerComponent 8", (b"/DeviceGray",)),
            (b"/ColorSpace 6 0 R /BitsPerComponent 8", (b"[/ICCBased 7 0 R]", _ICC_N1)),
            (b"/ColorSpace [/CalGray << /WhitePoint [1 1 1] >>] /BitsPerComponent 8", ()),
            (b"/ColorSpace /DeviceGray /BitsPerComponent 6 0 R", (b"1",)),
            (b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter 6 0 R", (b"/FlateDecode",)),
        ):
            with self.subTest(entries=entries):
                self._passes(_declared_image_pdf(entries, *extra, width=10_000, height=10_000))

    def test_a_hundred_megapixel_rgb_image_is_still_refused(self) -> None:
        self._refused(_declared_image_pdf(_RGB, width=10_000, height=10_000))

    def test_a_hundred_megapixel_indexed_image_is_still_refused(self) -> None:
        self._refused(
            _declared_image_pdf(
                b"/ColorSpace [/Indexed /DeviceGray 1 <00FF>] /BitsPerComponent 1",
                width=10_000,
                height=10_000,
            )
        )

    def test_unproven_grey_and_bilevel_images_keep_the_colour_cap(self) -> None:
        """No measurement covers these, so none is widened past 40 Mpx."""
        for entries in (
            b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /JBIG2Decode",
            b"/ImageMask true /Filter /JBIG2Decode",
            b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /JPXDecode",
            b"/Filter /JPXDecode",
            b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /LZWDecode",
            b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter [/ASCIIHexDecode /FlateDecode]",
            b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /RunLengthDecode",
            b"/ColorSpace /DeviceGray /BitsPerComponent 4 /Filter /LZWDecode",
            b"/ColorSpace /DeviceRGB /BitsPerComponent 1 /Filter /FlateDecode",
            b"/ColorSpace [/Separation /Black /DeviceGray 6 0 R] /BitsPerComponent 8",
            b"/ColorSpace /G /BitsPerComponent 8",
            b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter 5",
            b"/BitsPerComponent 8",
        ):
            with self.subTest(entries=entries):
                self._refused(_declared_image_pdf(entries, width=10_000, height=10_000))

    def test_two_and_four_bit_grey_get_the_grey_cap(self) -> None:
        """#306: measured at 159 Mpx in both workers (2026-12-12): the worst
        path was 24% of the extraction limit for one image and 23% for 20 on
        one page, pixel-identical to an unlimited render. Unfiltered and
        Flate only, as for 8-bit grey; past the grey cap they are refused."""
        for bits in (2, 4):
            for spelled in (b"", b" /Filter /FlateDecode"):
                entries = b"/ColorSpace /DeviceGray /BitsPerComponent %d" % bits + spelled
                with self.subTest(bits=bits, entries=entries):
                    self._passes(_declared_image_pdf(entries, width=12_600, height=12_600))
                    self._refused(_declared_image_pdf(entries, width=13_000, height=13_000))

    def test_a_sixteen_bit_grey_image_over_eighty_megapixels_is_refused(self) -> None:
        self._refused(
            _declared_image_pdf(
                b"/ColorSpace /DeviceGray /BitsPerComponent 16 /Filter /FlateDecode",
                width=9_000,
                height=9_000,
            )
        )

    def test_a_sixteen_bit_grey_image_of_eighty_megapixels_passes(self) -> None:
        self._passes(
            _declared_image_pdf(
                b"/ColorSpace /DeviceGray /BitsPerComponent 16 /Filter /FlateDecode",
                width=8_000,
                height=10_000,
            )
        )

    def test_a_bilevel_image_over_one_hundred_sixty_megapixels_is_refused(self) -> None:
        self._refused(_declared_image_pdf(_BILEVEL, width=13_000, height=13_000))

    def test_colour_keeps_the_flat_colour_cap_whatever_its_depth_or_components(self) -> None:
        """S6 widens bilevel and grey only: CMYK, ICC ``/N 4`` and 16-bit
        colour are judged at 40 Mpx, as before #273 (an A4 CMYK page at
        600 dpi, 34.8 Mpx, passes)."""
        icc4 = b"/ColorSpace [/ICCBased 6 0 R] /BitsPerComponent 8 /Filter /FlateDecode"
        for entries, extra in (
            (b"/ColorSpace /DeviceCMYK /BitsPerComponent 8 /Filter /FlateDecode", ()),
            (icc4, (_ICC_N4,)),
            (b"/ColorSpace /DeviceRGB /BitsPerComponent 16 /Filter /FlateDecode", ()),
            (b"/ColorSpace /DeviceCMYK /BitsPerComponent 16 /Filter /FlateDecode", ()),
        ):
            with self.subTest(entries=entries):
                self._passes(_declared_image_pdf(entries, *extra, width=4_960, height=7_016))
                self._refused(_declared_image_pdf(entries, *extra, width=5_000, height=8_001))

    def test_a_grey_soft_mask_keeps_the_colour_cap(self) -> None:
        """Task 22 review: a mask is drawn with its image, so neither is widened."""
        for (w, h), passes in (((5_000, 8_000), True), ((10_000, 10_000), False)):
            with self.subTest(width=w, height=h):
                data = _declared_image_pdf(
                    _RGB + b" /SMask 6 0 R",
                    pdf_stream(
                        f"/Type /XObject /Subtype /Image /Width {w} /Height {h} ".encode() + _GREY,
                        b"\x00",
                    ),
                    width=1_000,
                    height=1_000,
                )
                if passes:
                    self._passes(data)
                else:
                    self._refused(data)

    def test_a_stream_mask_keeps_the_colour_cap(self) -> None:
        data = _declared_image_pdf(
            _RGB + b" /Mask 6 0 R",
            pdf_stream(
                b"/Type /XObject /Subtype /Image /Width 10000 /Height 10000 "
                b"/ImageMask true /Filter /FlateDecode",
                b"\x00",
            ),
            width=1_000,
            height=1_000,
        )
        self._refused(data)

    def test_a_grey_image_with_a_grey_soft_mask_keeps_the_colour_cap(self) -> None:
        """Task 22 review, critical: a 159 Mpx grey image with a 159 Mpx grey
        soft mask rendered blank under the extraction worker's limit, for a
        progressive-JPEG pair and for a Flate pair. A masked image is judged
        at 40 Mpx, and so is its mask, however small the other one is."""
        pairs = {"flate pair": (_GREY, b"\x00"), "dct pair": (_GREY_DCT, _jpeg())}
        for name, (entries, data) in pairs.items():
            for (iw, ih), (mw, mh), passes in (
                ((10_000, 15_900), (10_000, 15_900), False),
                ((10_000, 15_900), (1, 1), False),
                ((1, 1), (10_000, 15_900), False),
                ((5_000, 7_950), (5_000, 7_950), True),
            ):
                with self.subTest(name, image=(iw, ih), mask=(mw, mh)):
                    mask = pdf_stream(
                        f"/Type /XObject /Subtype /Image /Width {mw} /Height {mh} ".encode()
                        + entries,
                        data,
                    )
                    pdf = _declared_image_pdf(
                        entries + b" /SMask 6 0 R", mask, width=iw, height=ih, data=data
                    )
                    if passes:
                        self._passes(pdf)
                    else:
                        self._refused(pdf)

    def _on_page_and_in_an_appearance(self, entries: bytes, *extra: bytes) -> list[bytes]:
        """A 100 Mpx grey image keyed ``entries`` (``{ref}`` naming the first of
        ``extra``), drawn from the page -- judged by ``get_images`` and the walk --
        and from an annotation appearance, which only the walk reaches."""
        size = b"/Type /XObject /Subtype /Image /Width 10000 /Height 10000 " + _GREY + b" "
        page = _declared_image_pdf(
            _GREY + b" " + entries.replace(b"{ref}", b"6 0 R"),
            *extra,
            width=10_000,
            height=10_000,
        )
        appearance = assemble_pdf(
            [
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                b"/Contents 4 0 R /Annots [5 0 R] >>",
                pdf_stream(b"", b"q Q"),
                b"<< /Type /Annot /Subtype /Stamp /Rect [0 0 300 300] /AP << /N 6 0 R >> >>",
                pdf_stream(
                    b"/Type /XObject /Subtype /Form /BBox [0 0 300 300] "
                    b"/Resources << /XObject << /Im 7 0 R >> >>",
                    b"q 300 0 0 300 0 0 cm /Im Do Q",
                ),
                pdf_stream(size + entries.replace(b"{ref}", b"8 0 R"), b"\x00"),
                *extra,
            ]
        )
        return [page, appearance]

    def test_a_colour_key_mask_leaves_the_image_unmasked(self) -> None:
        """Task 22 re-review: pymupdf's ``get_images`` puts an indirect
        ``/Mask`` in its smask column even when it names a colour-key array,
        which is no allocation; both paths read the dictionary instead."""
        for entries, extra in (
            (b"/Mask [0 10]", ()),
            (b"/Mask {ref}", (b"[0 10]",)),
        ):
            for data in self._on_page_and_in_an_appearance(entries, *extra):
                with self.subTest(entries=entries, extra=extra):
                    self._passes(data)

    def test_a_mask_key_that_names_no_stream_keeps_the_colour_cap(self) -> None:
        """A dangling ``/SMask`` (or one naming no stream) never widens the cap."""
        for entries, extra in (
            (b"/SMask 99 0 R", ()),
            (b"/SMask {ref}", (b"<< /Width 1 >>",)),
            (b"/SMask /None", ()),
            (b"/Mask 99 0 R", ()),
        ):
            for data in self._on_page_and_in_an_appearance(entries, *extra):
                with self.subTest(entries=entries, extra=extra):
                    self._refused(data)

    def test_an_rgb_soft_mask_keeps_the_colour_cap(self) -> None:
        data = _declared_image_pdf(
            _RGB + b" /SMask 6 0 R",
            pdf_stream(
                b"/Type /XObject /Subtype /Image /Width 10000 /Height 10000 " + _RGB, b"\x00"
            ),
            width=1_000,
            height=1_000,
        )
        self._refused(data)

    def test_a_walked_bilevel_image_gets_the_grey_cap(self) -> None:
        """An image only the walk reaches (an annotation appearance; not in
        ``get_images``) is judged the same way."""
        for entries, passes in ((_BILEVEL, True), (_RGB, False)):
            with self.subTest(entries=entries):
                data = assemble_pdf(
                    [
                        b"<< /Type /Catalog /Pages 2 0 R >>",
                        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                        b"/Contents 4 0 R /Annots [5 0 R] >>",
                        pdf_stream(b"", b"q Q"),
                        b"<< /Type /Annot /Subtype /Stamp /Rect [0 0 300 300] "
                        b"/AP << /N 6 0 R >> >>",
                        pdf_stream(
                            b"/Type /XObject /Subtype /Form /BBox [0 0 300 300] "
                            b"/Resources << /XObject << /Im 7 0 R >> >>",
                            b"q 300 0 0 300 0 0 cm /Im Do Q",
                        ),
                        pdf_stream(
                            b"/Type /XObject /Subtype /Image /Width 10000 /Height 10000 " + entries,
                            b"\x00",
                        ),
                    ]
                )
                if passes:
                    self._passes(data)
                else:
                    self._refused(data)


_RGB_DCT = b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode"


def _jpeg_declaring(jpeg: bytes, *, width: int, height: int) -> bytes:
    """``jpeg`` with its SOF0 frame header rewritten to declare ``width x height``.

    Only the header changes; the walk never decodes the scan data behind it.
    """
    at = jpeg.index(b"\xff\xc0")
    size = height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return jpeg[: at + 5] + size + jpeg[at + 9 :]


def _image_on_page_and_in_an_appearance(entries: bytes, data: bytes) -> dict[str, bytes]:
    """A 1 x 1 image keyed ``entries`` holding ``data``, two ways.

    ``"page"`` draws it from the page, where ``get_images`` and the walk both
    judge it; ``"appearance"`` from an annotation appearance, which only the
    walk reaches.
    """
    image = pdf_stream(b"/Type /XObject /Subtype /Image /Width 1 /Height 1 " + entries, data)
    appearance = assemble_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Contents 4 0 R /Annots [5 0 R] >>",
            pdf_stream(b"", b"q Q"),
            b"<< /Type /Annot /Subtype /Stamp /Rect [0 0 300 300] /AP << /N 6 0 R >> >>",
            pdf_stream(
                b"/Type /XObject /Subtype /Form /BBox [0 0 300 300] "
                b"/Resources << /XObject << /Im 7 0 R >> >>",
                b"q 300 0 0 300 0 0 cm /Im Do Q",
            ),
            image,
        ]
    )
    return {
        "page": _declared_image_pdf(entries, width=1, height=1, data=data),
        "appearance": appearance,
    }


class JpegFrameTests(unittest.TestCase):
    """Final review R2 I1 and triage 8c: a DCT image's frame header.

    The header is read once per image per check, whichever path and page
    reach the image, and fill bytes are skipped at C speed: 40 pages sharing
    60 such images took 27 s to check, re-read per page and per path one
    fill byte at a time. A renderer decodes a JPEG at its frame's size, so
    the larger of the dictionary's size and the frame's is judged, for every
    lone ``/DCTDecode`` image, colour included, and every mask."""

    def _passes(self, data: bytes) -> None:
        self.assertIsNone(check_scan_bytes(data))

    def _refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(data)
        self.assertEqual(ctx.exception.reason, "image_px")
        self.assertIn("megapixels, which is too large to process safely", str(ctx.exception))

    def test_the_frame_header_gives_its_marker_size_and_components(self) -> None:
        frame = pdf_content_walk._jpeg_frame(_jpeg_declaring(_jpeg(), width=300, height=200))
        self.assertEqual(frame, (0xC0, 200, 300, 1))
        self.assertEqual(pdf_content_walk._jpeg_frame(_jpeg("RGB")), (0xC0, 16, 16, 3))

    def test_a_run_of_fill_bytes_before_a_marker_is_skipped(self) -> None:
        jpeg = _jpeg()
        at = jpeg.index(b"\xff\xc0")
        filled = jpeg[:at] + b"\xff" * 1_000 + jpeg[at:]
        self.assertEqual(pdf_content_walk._jpeg_frame(filled), (0xC0, 16, 16, 1))

    def test_a_prefix_of_fill_bytes_is_walked_at_c_speed(self) -> None:
        """5-6 ms a call per 64 KiB one fill byte at a time (over 2 s for these 100 calls)."""
        prefix = b"\xff\xd8" + b"\xff" * (pdf_content_walk._JPEG_HEADER_PREFIX_BYTES - 2)
        began = time.perf_counter()
        for _ in range(100):
            self.assertIsNone(pdf_content_walk._jpeg_frame(prefix))
        self.assertLess(time.perf_counter() - began, 0.1)

    def test_the_marker_walk_gives_up_past_its_bound(self) -> None:
        """A real JPEG has a few dozen markers before its frame; past
        ``_MAX_JPEG_MARKERS`` the frame is not read (and not vouched for)."""
        self.assertEqual(pdf_content_walk._MAX_JPEG_MARKERS, 1024)
        jpeg = _jpeg()
        for restarts, found in ((1000, True), (1100, False)):
            padded = jpeg[:2] + b"\xff\xd0" * restarts + jpeg[2:]
            with self.subTest(restarts=restarts):
                self.assertEqual(pdf_content_walk._jpeg_frame(padded) is not None, found)

    def test_each_dct_image_is_read_once_per_check(self) -> None:
        """40 pages share one ``/Resources`` naming six DCT images, grey and
        colour, and one annotation whose appearance draws them too: each
        image's raw prefix is read once, not once per page and path."""
        pages, images = 40, 6
        first_image, first_page = 7, 7 + images
        names = " ".join(f"/Im{i} {first_image + i} 0 R" for i in range(images))
        draws = b" ".join(f"/Im{i} Do".encode() for i in range(images))
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            (
                "<< /Type /Pages /Kids ["
                + " ".join(f"{first_page + p} 0 R" for p in range(pages))
                + f"] /Count {pages} >>"
            ).encode(),
            f"<< /XObject << {names} >> >>".encode(),
            pdf_stream(b"", b"q " + draws + b" Q"),
            b"<< /Type /Annot /Subtype /Stamp /Rect [0 0 300 300] /AP << /N 6 0 R >> >>",
            pdf_stream(
                b"/Type /XObject /Subtype /Form /BBox [0 0 300 300] /Resources 3 0 R", draws
            ),
        ]
        for i in range(images):
            entries, jpeg = (_GREY_DCT, _jpeg()) if i % 2 else (_RGB_DCT, _jpeg("RGB"))
            objects.append(
                pdf_stream(b"/Type /XObject /Subtype /Image /Width 16 /Height 16 " + entries, jpeg)
            )
        objects.extend(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources 3 0 R "
            b"/Contents 4 0 R /Annots [5 0 R] >>"
            for _ in range(pages)
        )
        data = assemble_pdf(objects)
        reader = pdf_content_walk._image_prefix
        with patch.object(pdf_content_walk, "_image_prefix", wraps=reader) as read:
            check_pdf_content_bytes(data)
        reads = [call.args[1] for call in read.call_args_list]
        self.assertEqual(sorted(reads), list(range(first_image, first_page)))

    def test_a_dictionary_under_its_jpeg_frame_is_judged_by_the_frame(self) -> None:
        """A dictionary declaring 1 x 1 over a JPEG whose frame declares
        158.8 Mpx: the colour cap (40 Mpx) refuses it, on either path."""
        jpeg = _jpeg_declaring(_jpeg("RGB"), width=12_600, height=12_600)
        for path, data in _image_on_page_and_in_an_appearance(_RGB_DCT, jpeg).items():
            with self.subTest(path):
                self._refused(data)

    def test_a_frame_within_the_cap_passes(self) -> None:
        """Exactly the colour cap (5000 x 8000) passes behind a 1 x 1 dictionary."""
        jpeg = _jpeg_declaring(_jpeg("RGB"), width=5_000, height=8_000)
        for path, data in _image_on_page_and_in_an_appearance(_RGB_DCT, jpeg).items():
            with self.subTest(path):
                self._passes(data)

    def test_a_grey_jpeg_frame_is_judged_against_the_grey_cap(self) -> None:
        """A sequential grey JPEG keeps its own cap (160 Mpx): 158.8 Mpx passes
        behind a 1 x 1 dictionary, 169 Mpx does not."""
        for side, passes in ((12_600, True), (13_000, False)):
            jpeg = _jpeg_declaring(_jpeg(), width=side, height=side)
            for path, data in _image_on_page_and_in_an_appearance(_GREY_DCT, jpeg).items():
                with self.subTest(path, side=side):
                    if passes:
                        self._passes(data)
                    else:
                        self._refused(data)

    def test_a_mask_is_judged_by_its_jpeg_frame(self) -> None:
        """A DCT soft mask declaring 1 x 1 over a 158.8 Mpx frame is held to
        the colour cap like any mask."""
        mask = pdf_stream(
            b"/Type /XObject /Subtype /Image /Width 1 /Height 1 " + _GREY_DCT,
            _jpeg_declaring(_jpeg(), width=12_600, height=12_600),
        )
        self._refused(_declared_image_pdf(_RGB + b" /SMask 6 0 R", mask, width=1_000, height=1_000))


# ---------------------------------------------------------------------------
# U8: fonts (#285), /DecodeParms (#287), inline images (#288), DCT and JPX
# frames (#289), widened images per page (#290).
# ---------------------------------------------------------------------------


def _font_objects(
    first: int, program: bytes, *, filters: bytes = b"/Filter /FlateDecode"
) -> list[bytes]:
    """A TrueType font (object ``first``), its descriptor and its program stream."""
    return [
        b"<< /Type /Font /Subtype /TrueType /BaseFont /Synthetic /FirstChar 65 /LastChar 65 "
        + f"/Widths [600] /FontDescriptor {first + 1} 0 R >>".encode(),
        b"<< /Type /FontDescriptor /FontName /Synthetic /Flags 32 /FontBBox [0 0 1000 1000] "
        b"/ItalicAngle 0 /Ascent 800 /Descent -200 /CapHeight 700 /StemV 80 "
        + f"/FontFile2 {first + 2} 0 R >>".encode(),
        pdf_stream(filters, program),
    ]


def _zeros_flate(n_bytes: int) -> bytes:
    return zlib.compress(b"\x00" * n_bytes, 9)


def _fonts_page_pdf(*programs: int) -> bytes:
    """One page using one font per entry of ``programs``, each program decoding to that size."""
    font_map = b" ".join(f"/F{i} {5 + 3 * i} 0 R".encode() for i in range(len(programs)))
    objects = [
        *_CATALOG_AND_PAGES_U8,
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /Font << " + font_map + b" >> >> >>",
        pdf_stream(b"", b"BT /F0 12 Tf (A) Tj ET"),
    ]
    for i, size in enumerate(programs):
        objects.extend(_font_objects(5 + 3 * i, _zeros_flate(size)))
    return assemble_pdf(objects)


_CATALOG_AND_PAGES_U8 = [
    b"<< /Type /Catalog /Pages 2 0 R >>",
    b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
]


def _acroform_dr_font_pdf(program_bytes: int) -> bytes:
    """A page with no fonts; a font reachable only from the catalog's ``/AcroForm /DR``."""
    return assemble_pdf(
        [
            b"<< /Type /Catalog /Pages 2 0 R "
            b"/AcroForm << /Fields [] /NeedAppearances true "
            b"/DR << /Font << /Helv 5 0 R >> >> >> >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>",
            pdf_stream(b"", b"0 0 m 10 10 l S"),
            *_font_objects(5, _zeros_flate(program_bytes)),
        ]
    )


class FontDataBudgetTests(unittest.TestCase):
    """#285: a font's program is parsed by the font engine, not drawn, so it
    is not page content; but it is decoded, and a 697 KB file whose font
    program inflates to 700 MiB passed upload and then aborted the
    extraction worker. Every stream reached from a non-Type3 font now
    counts toward a per-page font-data budget (:data:`MAX_PAGE_FONT_BYTES`),
    measured with a bounded decode, and so do fonts only ``/AcroForm /DR``
    names, which pdfium loads for a form under ``/NeedAppearances``."""

    def _refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(data)
        self.assertEqual(ctx.exception.reason, "font_data")

    def test_the_budget_is_generous(self) -> None:
        self.assertEqual(pdf_content_walk.MAX_PAGE_FONT_BYTES, 32_000_000)

    def test_a_font_program_over_the_budget_is_refused_at_upload(self) -> None:
        self._refused(embedded_font_pdf(40_000_000))

    def test_a_large_but_honest_font_program_still_passes(self) -> None:
        check_scan_bytes(embedded_font_pdf(20_000_000))
        check_scan_bytes(_fonts_page_pdf(9_000_000, 9_000_000))

    def test_the_fonts_of_one_page_add_up(self) -> None:
        self._refused(_fonts_page_pdf(20_000_000, 20_000_000))

    def test_a_font_program_under_another_filter_is_measured_not_refused_by_name(self) -> None:
        """Font programs are not content streams: any filter MuPDF decodes is
        measured by decoding it, bounded, rather than refused for its name."""
        small = _zeros_flate(1_000).hex().encode() + b">"
        big = _zeros_flate(40_000_000).hex().encode() + b">"
        chain = b"/Filter [/ASCIIHexDecode /FlateDecode]"
        for label, program, refused in (("small", small, False), ("big", big, True)):
            data = assemble_pdf(
                [
                    *_CATALOG_AND_PAGES_U8,
                    b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
                    b"/Resources << /Font << /F0 5 0 R >> >> >>",
                    pdf_stream(b"", b"BT /F0 12 Tf (A) Tj ET"),
                    *_font_objects(5, program, filters=chain),
                ]
            )
            with self.subTest(label):
                if refused:
                    self._refused(data)
                else:
                    check_scan_bytes(data)

    def test_a_type0_fonts_descendant_program_is_measured(self) -> None:
        data = assemble_pdf(
            [
                *_CATALOG_AND_PAGES_U8,
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
                b"/Resources << /Font << /F0 5 0 R >> >> >>",
                pdf_stream(b"", b"BT /F0 12 Tf <0001> Tj ET"),
                b"<< /Type /Font /Subtype /Type0 /BaseFont /Synthetic /Encoding /Identity-H "
                b"/DescendantFonts [6 0 R] >>",
                b"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /Synthetic "
                b"/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
                b"/FontDescriptor 7 0 R >>",
                b"<< /Type /FontDescriptor /FontName /Synthetic /Flags 32 "
                b"/FontBBox [0 0 1000 1000] /ItalicAngle 0 /Ascent 800 /Descent -200 "
                b"/CapHeight 700 /StemV 80 /FontFile2 8 0 R >>",
                pdf_stream(b"/Filter /FlateDecode", _zeros_flate(40_000_000)),
            ]
        )
        self._refused(data)

    def test_a_font_only_acroform_dr_names_is_measured(self) -> None:
        check_scan_bytes(_acroform_dr_font_pdf(1_000))
        self._refused(_acroform_dr_font_pdf(40_000_000))

    def test_the_one_page_check_measures_fonts_and_dr_too(self) -> None:
        for data in (embedded_font_pdf(40_000_000), _acroform_dr_font_pdf(40_000_000)):
            with (
                self.subTest(),
                pymupdf.open(stream=data, filetype="pdf") as doc,  # type: ignore[no-untyped-call]
                self.assertRaises(ScanTooLargeError) as ctx,
            ):
                check_pdf_page_content(doc, 0)
            self.assertEqual(ctx.exception.reason, "font_data")


class DecodeParmsExtentTests(unittest.TestCase):
    """#287: MuPDF sizes a CCITT or predictor line buffer by ``/DecodeParms
    /Columns`` (and CCITT's ``/Rows``), not by the dictionary's size: a 1 x 1
    image with ``/Columns 1073741824`` passed and cost 256 MiB to crop.
    The size judged is ``max(Width, Columns) x max(Height, Rows)``."""

    def _refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(data)
        self.assertEqual(ctx.exception.reason, "image_px")

    def test_a_ccitt_image_with_huge_columns_is_refused(self) -> None:
        self._refused(
            _declared_image_pdf(
                b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /CCITTFaxDecode "
                b"/DecodeParms << /K -1 /Columns 1073741824 /BlackIs1 true >>",
                width=1,
                height=1,
            )
        )

    def test_a_ccitt_image_with_huge_rows_is_refused(self) -> None:
        self._refused(
            _declared_image_pdf(
                b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /CCITTFaxDecode "
                b"/DecodeParms << /K -1 /Columns 20000 /Rows 20000 >>",
                width=1,
                height=1,
            )
        )

    def test_a_flate_predictor_image_with_huge_columns_is_refused(self) -> None:
        self._refused(
            _declared_image_pdf(
                _RGB + b" /DecodeParms << /Predictor 15 /Colors 3 /Columns 1073741824 >>",
                width=1,
                height=1,
            )
        )

    def test_decode_parms_in_an_array_or_behind_a_reference_are_read(self) -> None:
        self._refused(
            _declared_image_pdf(
                b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter [/FlateDecode] "
                b"/DecodeParms [6 0 R]",
                b"<< /Predictor 15 /Columns 1073741824 >>",
                width=1,
                height=1,
            )
        )
        self._refused(
            _declared_image_pdf(
                _RGB + b" /DecodeParms << /Predictor 15 /Columns 6 0 R >>",
                b"1073741824",
                width=1,
                height=1,
            )
        )

    def test_honest_decode_parms_change_nothing(self) -> None:
        check_scan_bytes(
            _declared_image_pdf(
                _RGB + b" /DecodeParms << /Predictor 15 /Colors 3 /Columns 2000 >>",
                width=2_000,
                height=2_000,
            )
        )


def _inline_image_page(ops: bytes, *, in_form: bool = False) -> bytes:
    if not in_form:
        return assemble_pdf([*_CATALOG_AND_PAGES_U8, _A4_PAGE_U8 + b" >>", pdf_stream(b"", ops)])
    return assemble_pdf(
        [
            *_CATALOG_AND_PAGES_U8,
            _A4_PAGE_U8 + b" /Resources << /XObject << /Fm0 5 0 R >> >> >>",
            pdf_stream(b"", b"/Fm0 Do"),
            pdf_stream(b"/Type /XObject /Subtype /Form /BBox [0 0 10 10]", ops),
        ]
    )


_A4_PAGE_U8 = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"


def _inline(entries: bytes, data: bytes = b"\x00\x00\x00") -> bytes:
    return b"q 10 0 0 10 0 0 cm BI " + entries + b" ID " + data + b" EI Q"


class InlineImageTests(unittest.TestCase):
    """#288: an inline image (``BI ... ID ... EI``) was judged only by the
    content-size bound, never by its declared size: a 159 Mpx RGB inline
    image of a few kilobytes aborted the extraction worker. The walk now
    reads every inline image dictionary in the content it measures and
    judges ``/W x /H`` (with ``/DecodeParms`` as #287) against the colour
    cap: inline images are meant to be small, so none is widened."""

    def _refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(data)
        self.assertEqual(ctx.exception.reason, "image_px")

    def test_a_huge_inline_image_is_refused(self) -> None:
        self._refused(_inline_image_page(_inline(b"/W 12600 /H 12600 /CS /RGB /BPC 8 /F /Fl")))

    def test_the_long_key_names_and_real_numbers_are_read(self) -> None:
        self._refused(
            _inline_image_page(
                _inline(b"/Width 12600.0 /Height 12600 /ColorSpace /DeviceRGB /BitsPerComponent 8")
            )
        )

    def test_an_inline_image_in_a_flate_content_stream_is_refused(self) -> None:
        ops = zlib.compress(b"0 0 m 1 1 l S\n" + _inline(b"/W 12600 /H 12600 /CS /G /BPC 8"))
        self._refused(
            assemble_pdf(
                [
                    *_CATALOG_AND_PAGES_U8,
                    _A4_PAGE_U8 + b" >>",
                    pdf_stream(b"/Filter /FlateDecode", ops),
                ]
            )
        )

    def test_an_inline_image_inside_a_form_is_refused(self) -> None:
        self._refused(
            _inline_image_page(_inline(b"/W 12600 /H 12600 /CS /RGB /BPC 8"), in_form=True)
        )

    def test_an_inline_image_with_huge_decode_parms_columns_is_refused(self) -> None:
        self._refused(
            _inline_image_page(
                _inline(b"/W 1 /H 1 /CS /G /BPC 1 /F /CCF /DP << /K -1 /Columns 1073741824 >>")
            )
        )

    def test_the_page_check_reads_inline_images_too(self) -> None:
        data = _inline_image_page(_inline(b"/W 12600 /H 12600 /CS /RGB /BPC 8"))
        with (
            pymupdf.open(stream=data, filetype="pdf") as doc,  # type: ignore[no-untyped-call]
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_page_content(doc, 0)

    def test_a_dictionary_padded_past_any_window_is_still_read(self) -> None:
        """Review: a lexer has no dictionary length limit, so 8 KiB of
        whitespace and comments between ``BI`` and ``ID`` hides nothing."""
        padding = b" " * 4096 + b"% a comment\n" * 400
        self._refused(_inline_image_page(_inline(b"/W 12600 /H 12600" + padding + b"/CS /RGB")))
        self._refused(_inline_image_page(_inline(padding + b"/W 12600 /H 12600 /CS /RGB")))

    def test_comments_neither_end_the_dictionary_nor_split_a_key_from_its_value(self) -> None:
        self._refused(_inline_image_page(_inline(b"% ID \n/W 12600 /H 12600 /CS /RGB")))
        self._refused(_inline_image_page(_inline(b"/W %x\n12600 /H % y\n 12600 /CS /RGB")))
        self._refused(_inline_image_page(_inline(b"/Fake (a ID b) /W 12600 /H 12600 /CS /RGB")))

    def test_an_inline_image_split_across_two_contents_streams_is_refused(self) -> None:
        """Review: a renderer runs a page's ``/Contents`` array as one stream,
        so ``BI`` ending one stream and ``ID`` starting the next are one image."""
        data = assemble_pdf(
            [
                *_CATALOG_AND_PAGES_U8,
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents [4 0 R 5 0 R] >>",
                pdf_stream(b"", b"q 10 0 0 10 0 0 cm BI /W 12600 /H"),
                pdf_stream(b"", b"12600 /CS /RGB /BPC 8 ID \x00\x00\x00 EI Q"),
            ]
        )
        self._refused(data)
        with (
            pymupdf.open(stream=data, filetype="pdf") as doc,  # type: ignore[no-untyped-call]
            self.assertRaises(ScanTooLargeError),
        ):
            check_pdf_page_content(doc, 0)

    def test_small_inline_images_and_lookalike_bytes_pass(self) -> None:
        check_scan_bytes(_inline_image_page(_inline(b"/W 3 /H 1 /CS /G /BPC 8")))
        # A string that spells BI, and bytes that are not an inline image.
        check_scan_bytes(_inline_image_page(b"BT /F1 1 Tf (BI /W 99 ID) Tj ET 0 0 m 1 1 l S"))
        check_scan_bytes(_inline_image_page(b"0 0 m 1 1 l S % BI junk\n"))


def _flate_over_dct_pdf(jpeg: bytes, *, width: int = 1, height: int = 1) -> bytes:
    return _declared_image_pdf(
        b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter [/FlateDecode /DCTDecode]",
        width=width,
        height=height,
        data=zlib.compress(jpeg),
    )


def _jpx_codestream(width: int, height: int) -> bytes:
    """A JPEG 2000 codestream's SOC and SIZ marker segments, declaring ``width x height``."""
    siz_body = (
        (0).to_bytes(2, "big")  # Rsiz
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + (0).to_bytes(4, "big") * 2  # XOsiz, YOsiz
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")  # tile size
        + (0).to_bytes(4, "big") * 2
        + (1).to_bytes(2, "big")  # Csiz
        + bytes([7, 1, 1])
    )
    return b"\xff\x4f\xff\x51" + (len(siz_body) + 2).to_bytes(2, "big") + siz_body


def _jp2_file(width: int, height: int) -> bytes:
    """A JP2 file: signature, ftyp, a jp2h superbox holding ihdr, then the codestream."""

    def box(kind: bytes, body: bytes) -> bytes:
        return (len(body) + 8).to_bytes(4, "big") + kind + body

    ihdr = box(
        b"ihdr",
        height.to_bytes(4, "big")
        + width.to_bytes(4, "big")
        + (1).to_bytes(2, "big")
        + bytes([7, 7, 0, 0]),
    )
    return (
        box(b"jP  ", b"\r\n\x87\n")
        + box(b"ftyp", b"jp2 \x00\x00\x00\x00jp2 ")
        + box(b"jp2h", ihdr)
        + box(b"jp2c", _jpx_codestream(width, height))
    )


class FrameThroughFiltersTests(unittest.TestCase):
    """#289: a JPEG's frame decides its decode size whatever the dictionary
    says. The frame is now found through a filter chain ending in DCT, and
    within a larger prefix (:data:`_JPEG_HEADER_PREFIX_BYTES`), and a JPX
    image's codestream size is read the same way."""

    def _refused(self, data: bytes) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(data)
        self.assertEqual(ctx.exception.reason, "image_px")

    def test_a_large_frame_behind_flate_is_refused(self) -> None:
        self._refused(_flate_over_dct_pdf(_jpeg_declaring(_jpeg(), width=12_600, height=12_600)))

    def test_a_small_frame_behind_flate_passes(self) -> None:
        check_scan_bytes(_flate_over_dct_pdf(_jpeg(), width=16, height=16))

    def test_a_large_frame_after_more_than_64_kib_of_segments_is_refused(self) -> None:
        """A grey frame over even the grey cap, past 200 KiB of APP segments."""
        jpeg = _with_app_padding(_jpeg_declaring(_jpeg(), width=13_000, height=13_000), 200 * 1024)
        self._refused(_declared_image_pdf(_GREY_DCT, width=1, height=1, data=jpeg))

    def test_a_large_jpx_frame_is_refused(self) -> None:
        for label, stream in (
            ("codestream", _jpx_codestream(12_600, 12_600)),
            ("jp2", _jp2_file(12_600, 12_600)),
        ):
            with self.subTest(label):
                self._refused(
                    _declared_image_pdf(
                        b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /JPXDecode",
                        width=1,
                        height=1,
                        data=stream,
                    )
                )

    def test_a_small_jpx_frame_passes(self) -> None:
        check_scan_bytes(
            _declared_image_pdf(
                b"/Filter /JPXDecode", width=100, height=100, data=_jp2_file(100, 100)
            )
        )


def _many_images_page(
    entries: bytes, *, count: int, width: int, height: int, shared: bool = False
) -> bytes:
    """One page drawing ``count`` image objects (or one, ``shared``).

    Each declares ``width x height``.
    """
    names = b" ".join(f"/Im{i} {5 + (0 if shared else i)} 0 R".encode() for i in range(count))
    draws = b" ".join(f"q 595 0 0 842 0 0 cm /Im{i} Do Q".encode() for i in range(count))
    image = pdf_stream(
        f"/Type /XObject /Subtype /Image /Width {width} /Height {height} ".encode() + entries,
        b"\x00",
    )
    return assemble_pdf(
        [
            *_CATALOG_AND_PAGES_U8,
            _A4_PAGE_U8 + b" /Resources << /XObject << " + names + b" >> >> >>",
            pdf_stream(b"", draws),
            *([image] * (1 if shared else count)),
        ]
    )


_CCITT_159 = (
    b"/ColorSpace /DeviceGray /BitsPerComponent 1 /Filter /CCITTFaxDecode "
    b"/DecodeParms << /K -1 /Columns 12600 /Rows 12600 >>"
)


class WidenedImageBudgetTests(unittest.TestCase):
    """#290: one bilevel or grey image up to 160 Mpx passes on its own
    (#273), but each distinct one drawn on a page adds memory: 28 CCITT
    images of 159 Mpx failed extraction. The images admitted above the
    colour cap now share a per-page budget (:data:`MAX_PAGE_WIDENED_PX`,
    20 such images), so a page the colour cap alone accepts is never
    newly refused."""

    def test_twenty_widened_images_on_a_page_pass(self) -> None:
        check_scan_bytes(_many_images_page(_CCITT_159, count=20, width=12_600, height=12_600))

    def test_twenty_eight_widened_images_on_a_page_are_refused(self) -> None:
        with self.assertRaises(ScanTooLargeError) as ctx:
            check_scan_bytes(_many_images_page(_CCITT_159, count=28, width=12_600, height=12_600))
        self.assertEqual(ctx.exception.reason, "image_px")

    def test_one_widened_image_drawn_many_times_counts_once(self) -> None:
        check_scan_bytes(
            _many_images_page(_CCITT_159, count=28, width=12_600, height=12_600, shared=True)
        )

    def test_images_under_the_colour_cap_are_not_charged(self) -> None:
        check_scan_bytes(_many_images_page(_RGB, count=30, width=6_000, height=6_000))
        ccitt_36 = _CCITT_159.replace(b"12600", b"6000")
        check_scan_bytes(_many_images_page(ccitt_36, count=40, width=6_000, height=6_000))


if __name__ == "__main__":
    unittest.main()
