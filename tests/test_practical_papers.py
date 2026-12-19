"""Which practical tests are marked like theory (owner, 2026-12-12 ingestion run, T0.3b)."""

from lemely.core.loose_schemas import PaperType
from lemely.core.practical_papers import marked_practical_papers, marks_practical_paper
from lemely.io.det.profiles import get_profile


def test_the_igcse_sciences_mark_their_practical_test() -> None:
    assert marked_practical_papers() == frozenset({("0610", 5), ("0620", 5), ("0625", 5)})
    for code in ("0610", "0620", "0625"):
        assert marks_practical_paper(code, 5)
        # The parser reads the paper as a practical test, and nothing else gates its marking.
        assert get_profile(code).paper_type(5, "") is PaperType.PRACTICAL


def test_only_paper_5_of_the_sciences_is_marked() -> None:
    # 0625 also flags Paper 6 (Alternative to Practical) practical; it stays refused.
    assert not marks_practical_paper("0625", 6)
    for code in ("0580", "0606", "5070", "4MA1", "4WM", "9999"):
        for number in range(1, 7):
            assert not marks_practical_paper(code, number)
