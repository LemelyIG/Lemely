"""The whitespace-bomb fake inflates to what it claims (#298 item 9).

The fake is built from one compressed 1 MiB block repeated, not by
compressing every MiB, so these pin that the stream it writes still inflates
to exactly the requested number of spaces with a valid zlib checksum.
"""

from __future__ import annotations

import re
import zlib

import pytest

from tests.fakes_scheme_pdfs import whitespace_bomb_pdf

_MIB = 1_048_576


def _content_stream(pdf: bytes) -> bytes:
    found = re.search(rb"/Length (\d+) >>\nstream\n", pdf)
    assert found is not None
    end = found.end() + int(found.group(1))
    assert pdf.startswith(b"\nendstream", end)
    return pdf[found.end() : end]


@pytest.mark.parametrize(
    ("requested", "inflated"),
    [(_MIB, _MIB), (3 * _MIB, 3 * _MIB), (3 * _MIB + 1, 4 * _MIB), (1, _MIB)],
)
def test_the_bomb_inflates_to_whole_mib_of_spaces(requested: int, inflated: int) -> None:
    decompressor = zlib.decompressobj()
    data = decompressor.decompress(_content_stream(whitespace_bomb_pdf(requested)))
    data += decompressor.flush()
    assert decompressor.eof
    assert decompressor.unused_data == b""
    assert len(data) == inflated
    assert data.strip(b" ") == b""


def test_the_bomb_stays_small_on_disk() -> None:
    assert len(whitespace_bomb_pdf(64 * _MIB)) < 128 * 1024
