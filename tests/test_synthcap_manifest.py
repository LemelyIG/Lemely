"""Pool, splits, sealed seed, group planning, planted controls and the hashed manifest."""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from scripts.synthcap import manifest, pool
from scripts.synthcap.build import HeldOutRefused, require_frozen
from scripts.synthcap.params import Params
from scripts.synthcap.theory_ink import SPLIT_FAMILIES
from tests.missing_pages_synth import make_pdf

PARAMS = Params.load()
LETTER = {"F/M": "m", "M/J": "s", "O/N": "w"}


@pytest.fixture(scope="module")
def pool_dir(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("pool")
    for subject in ("0625", "0580"):
        for year in range(15, 26):
            for series in ("F/M", "M/J", "O/N"):
                variants = (2,) if series == "F/M" else (1, 2, 3)
                for paper in (1, 2, 3):
                    for v in variants:
                        code = f"{subject}/{paper}{v}/{series}/{year:02d}"
                        name = f"{subject}_{LETTER[series]}{year:02d}_qp_{paper}{v}.pdf"
                        (root / name).write_bytes(make_pdf(code, variant=v, pages=4, kind="theory"))
    (root / "0625_s20_ms_22.pdf").write_bytes(b"%PDF-")  # a mark scheme: not a question paper
    (root / "notes.txt").write_text("ignore me")
    nested = (
        root / "isolated" / "0625_s19_qp_41.pdf"
    )  # a directory named like a PDF, as in the real pool
    nested.mkdir(parents=True)
    (nested / "0625_s19_qp_41.pdf").write_bytes(
        make_pdf("0625/41/M/J/19", variant=1, pages=3, kind="theory")
    )
    return root


@pytest.fixture(scope="module")
def the_pool(pool_dir) -> pool.Pool:
    return pool.scan_pool([pool_dir])


# ------------------------------------------------------------------------------- the pool


def test_names_parse_to_the_code_the_paper_prints() -> None:
    p = pool.parse_name("0625_s25_qp_22.pdf")
    assert p is not None and p.code == "0625/22/M/J/25" and p.component_key == "0625/2/M/J/25"
    assert pool.parse_name("0580_m23_qp_12.pdf").code == "0580/12/F/M/23"  # type: ignore[union-attr]
    assert pool.parse_name("0625_w24_qp_41.pdf").series == "O/N"  # type: ignore[union-attr]
    for bad in (
        "0625_s25_ms_22.pdf",
        "0625_s25_qp_02.pdf",
        "0625_s25_qp_24.pdf",
        "x.pdf",
        "../0625_s25_qp_22.pdf",
    ):
        assert pool.parse_name(bad) is None


def test_the_scan_keeps_question_papers_only_and_finds_files_in_odd_directories(the_pool) -> None:
    assert "0625/41/M/J/19" in the_pool.papers  # inside a directory named x.pdf
    assert not any("ms" in p.path.name for p in the_pool.papers.values())
    assert (
        len(the_pool) == 2 * 11 * (3 + 9 + 9) + 1
    )  # 2 subjects x 11 years x 21 papers, plus the nested one
    assert the_pool.codes() == sorted(the_pool.codes())


def test_the_first_root_wins_a_duplicate_code(tmp_path, pool_dir) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    for d in (first, second):
        d.mkdir()
        (d / "0625_s25_qp_22.pdf").write_bytes(make_pdf("0625/22/M/J/25", variant=1, pages=3))
    got = pool.scan_pool([first, second])
    assert got.papers["0625/22/M/J/25"].path.parent == first


def test_sibling_and_near_foreign_lookups(the_pool) -> None:
    code = "0625/22/M/J/20"
    assert {p.code for p in the_pool.variants(code)} == {"0625/21/M/J/20", "0625/23/M/J/20"}
    foreign = {p.code for p in the_pool.near_foreign(code)}
    assert "0625/22/M/J/19" in foreign  # another year
    assert "0625/22/O/N/20" in foreign  # another series
    assert "0625/32/M/J/20" in foreign  # another component
    assert not foreign & {"0625/21/M/J/20", "0625/23/M/J/20", code}  # siblings are not foreign
    assert "0580/22/M/J/20" not in foreign  # another subject differs by more
    assert "0625/32/M/J/19" not in foreign  # two things differ
    assert the_pool.page_count(code) == 4
    assert the_pool.read(code)[:5] == b"%PDF-"


def test_an_oversize_file_is_refused(tmp_path, monkeypatch) -> None:
    (tmp_path / "0625_s25_qp_22.pdf").write_bytes(make_pdf("0625/22/M/J/25", variant=1, pages=3))
    p = pool.scan_pool([tmp_path])
    monkeypatch.setattr(pool, "MAX_PDF_BYTES", 100)
    with pytest.raises(ValueError, match="larger"):
        p.read("0625/22/M/J/25")
    with pytest.raises(ValueError, match="larger"):
        p.page_count("0625/22/M/J/25")


# -------------------------------------------------------------------------------- splits


def test_a_session_falls_on_one_side_and_the_split_is_about_sixty_forty(the_pool) -> None:
    sides: dict[tuple[str, str, str], set[str]] = {}
    for p in the_pool.papers.values():
        sides.setdefault(p.session_key, set()).add(manifest.split_of(*p.session_key))
    assert all(len(s) == 1 for s in sides.values())  # every variant of a session on one side
    dev = manifest.split_papers(the_pool, "dev")
    held = manifest.split_papers(the_pool, "heldout")
    assert {p.session_key for p in dev}.isdisjoint({p.session_key for p in held})
    assert len(dev) + len(held) == len(the_pool)
    share = (
        sum(
            manifest.split_of("0625", s, f"{y:02d}") == "dev"
            for y in range(10, 60)
            for s in ("F/M", "M/J", "O/N")
        )
        / 150
    )
    assert 0.5 < share < 0.7
    assert manifest.session_bucket("0625", "M/J", "20") == manifest.session_bucket(
        "0625", "M/J", "20"
    )
    assert manifest.session_bucket("0625", "M/J", "20") != manifest.session_bucket(
        "0625", "O/N", "20"
    )


def test_fonts_never_overlap_across_splits_and_the_hairline_is_in_neither() -> None:
    dev, held = set(SPLIT_FAMILIES["dev"]), set(SPLIT_FAMILIES["heldout"])
    assert not dev & held and "Shadows Into Light" not in dev | held
    assert len(dev) == 5 and len(held) == 3


def test_the_sealed_seed_must_exist_be_owner_only_and_long_enough(tmp_path) -> None:
    assert manifest.master_seed("dev") == manifest.DEV_SEED
    path = tmp_path / "synthcap-heldout.seed"
    with pytest.raises(manifest.SealedSeedError, match="no sealed seed"):
        manifest.master_seed("heldout", sealed_path=path)
    path.write_text("0123456789abcdef0123456789abcdef\n")
    path.chmod(0o644)
    with pytest.raises(manifest.SealedSeedError, match="mode 600"):
        manifest.master_seed("heldout", sealed_path=path)
    path.chmod(0o600)
    assert manifest.master_seed("heldout", sealed_path=path) == "0123456789abcdef0123456789abcdef"
    path.write_text("short\n")
    with pytest.raises(manifest.SealedSeedError, match="too short"):
        manifest.master_seed("heldout", sealed_path=path)
    with pytest.raises(ValueError, match="unknown split"):
        manifest.master_seed("test")
    commitment = manifest.seed_commitment("0123456789abcdef0123456789abcdef")
    assert len(commitment) == 64 and "0123456789abcdef" not in commitment
    assert commitment == manifest.seed_commitment("0123456789abcdef0123456789abcdef")


# ------------------------------------------------------------------------------ the groups


def _groups(the_pool, split="dev", master="m1", n=60, fmt="theory"):
    return manifest.plan_groups(the_pool, split, master, n, PARAMS, fmt=fmt)


def test_groups_use_only_their_splits_papers_and_fonts(the_pool) -> None:
    for split in ("dev", "heldout"):
        groups = _groups(the_pool, split=split, n=40)
        ok = {p.code for p in manifest.split_papers(the_pool, split)}
        for g in groups:
            assert g.claimed_paper in ok and g.split == split
            assert g.fonts == SPLIT_FAMILIES[split]
            assert all(s.paper in ok or s.paper == "" for s in g.pages)  # even adversarial pages
    dev_fonts = {f for g in _groups(the_pool, "dev", n=10) for f in g.fonts}
    held_fonts = {f for g in _groups(the_pool, "heldout", n=10) for f in g.fonts}
    assert not dev_fonts & held_fonts


def test_planning_is_deterministic_and_seed_sensitive(the_pool) -> None:
    a = manifest.manifest_lines(_groups(the_pool), "dev", "m1", PARAMS, the_pool)
    assert a == manifest.manifest_lines(_groups(the_pool), "dev", "m1", PARAMS, the_pool)
    assert manifest.manifest_hash(a) == manifest.manifest_hash(list(a))
    b = manifest.manifest_lines(_groups(the_pool, master="m2"), "dev", "m2", PARAMS, the_pool)
    assert manifest.manifest_hash(a) != manifest.manifest_hash(b)
    changed = [*a[:-1], a[-1].replace("pages", "pagez")]
    assert manifest.manifest_hash(changed) != manifest.manifest_hash(a)


def test_group_statistics_follow_the_params(the_pool) -> None:
    groups = _groups(the_pool, n=600)
    tiers = Counter(g.tier for g in groups)
    assert abs(tiers["clean"] / 600 - 0.25) < 0.05 and abs(tiers["hard"] / 600 - 0.25) < 0.05
    chans = Counter(g.channel for g in groups)
    assert abs(chans["native"] / 600 - 0.40) < 0.06 and abs(chans["flatbed"] / 600 - 0.05) < 0.03
    assert abs(sum(g.shuffled for g in groups) / 600 - 0.30) < 0.06
    cover = sum(any(s.role == "cover" for s in g.pages) for g in groups) / 600
    assert abs(cover - 0.5) < 0.08
    roles = Counter(s.role for g in groups for s in g.pages)
    for role in ("question", "cover", "sibling_page", "near_foreign", "non_exam", "duplicate"):
        assert roles[role] > 0, role
    assert roles["answer_sheet"] == 0  # theory groups never carry an answer sheet
    missing = Counter(
        min(g.total_pages - 1 - len({s.ordinal for s in g.pages if s.role == "question"}), 4)
        for g in groups
    )  # question pages missing, as the plan's 0 / 1 / 2-3 / 4+ distribution counts them
    assert abs(missing[0] / 600 - 0.30) < 0.08 and abs(missing[1] / 600 - 0.35) < 0.08
    assert missing[2] > 0  # the pool papers are short, so the 2-3 and 4+ buckets are capped
    assert all(g.pages_missing >= 0 for g in groups)


def test_mcq_groups_may_carry_a_separate_answer_sheet_that_must_be_refused(the_pool) -> None:
    groups = _groups(the_pool, n=400, fmt="mcq")
    sheets = [s for g in groups for s in g.pages if s.role == "answer_sheet"]
    assert 0.02 < len(sheets) / 400 < 0.09  # about 5%
    assert all(s.expected == "sheet" and s.kind == "sheet" for s in sheets)
    assert {s.detail["family"] for s in sheets} <= {1, 2, 3, 4}
    assert all(s.detail["fill"] in ("partial", "filled") for s in sheets)


def test_adversarial_pages_come_from_the_right_papers(the_pool) -> None:
    for g in _groups(the_pool, n=500):
        mine = the_pool.papers[g.claimed_paper]
        for s in g.pages:
            if s.role == "sibling_page":
                assert (
                    the_pool.papers[s.paper].component_key == mine.component_key
                    and s.paper != mine.code
                )
                assert s.expected == "not_claimed"
            elif s.role == "near_foreign":
                assert s.paper in {p.code for p in the_pool.near_foreign(g.claimed_paper)}
                assert s.expected == "not_in_set"
            elif s.role in ("question", "cover"):
                assert s.paper == g.claimed_paper and 1 <= s.ordinal <= g.total_pages
        own = [s.ordinal for s in g.pages if s.role in ("question", "cover")]
        assert len(own) == len(set(own))  # no own page twice except as a labelled duplicate


def test_group_records_round_trip(the_pool) -> None:
    for g in _groups(the_pool, n=30):
        assert manifest.GroupSpec.from_record(json.loads(json.dumps(g.record()))) == g
    with pytest.raises(ValueError, match="no mcq papers"):
        manifest.plan_groups(the_pool, "dev", "m", 3, PARAMS, fmt="mcq", eligible=lambda p: False)


# ----------------------------------------------------------------------------- the controls


def test_every_control_type_is_planted_the_asked_number_of_times(the_pool) -> None:
    controls = manifest.plan_controls(the_pool, "dev", "m1", 3, PARAMS, fmt="theory")
    assert Counter(c.control for c in controls) == {t: 3 for t in manifest.CONTROL_TYPES}
    assert all(len(c.pages) == 1 and c.tier == "typical" for c in controls)
    ids = [c.group_id for c in controls]
    assert len(set(ids)) == len(ids)
    by = {t: [c for c in controls if c.control == t] for t in manifest.CONTROL_TYPES}
    for c in by["sibling_page_under_claim"]:
        s = c.pages[0]
        assert s.role == "sibling_page" and s.paper != c.claimed_paper
        assert (
            the_pool.papers[s.paper].component_key == the_pool.papers[c.claimed_paper].component_key
        )
    for c in by["footer_cut_off"]:
        pins = c.pages[0].scene_pins
        assert pins["crop_edge"] == "bottom" and 0.08 <= pins["crop_cut"] <= 0.12
    for c in by["footer_under_thumb"]:
        pins = c.pages[0].scene_pins
        assert pins["finger"] and pins["finger_footer"] and pins["finger_edge"] == "bottom"
    for c in by["sheet_as_question_page"]:
        assert c.pages[0].kind == "sheet" and c.pages[0].detail["family"] in (1, 3)
        assert c.pages[0].expected == "sheet"
    for c in by["identical_layout_across_siblings"]:
        assert c.pages[0].role == "cover" and c.pages[0].ordinal == 1
    for c in by["near_foreign_code"]:
        assert c.pages[0].paper in {p.code for p in the_pool.near_foreign(c.claimed_paper)}
    for c in by["blank_page"]:
        assert c.pages[0].kind == "blank_page"
    for c in by["two_page_spread"]:
        assert c.pages[0].scene_pins == {"spread": True, "spine": False}
    for c in controls:
        assert c.split == "dev" and the_pool.papers[c.claimed_paper].session_key in {
            p.session_key for p in manifest.split_papers(the_pool, "dev")
        }


def test_a_control_that_cannot_be_planted_is_a_loud_error(tmp_path) -> None:
    (tmp_path / "0625_s20_qp_22.pdf").write_bytes(make_pdf("0625/22/M/J/20", variant=1, pages=3))
    lone = pool.scan_pool([tmp_path])
    split = manifest.split_of("0625", "M/J", "20")
    with pytest.raises(ValueError, match="sibling_page_under_claim"):
        manifest.plan_controls(
            lone, split, "m", 1, PARAMS, fmt="theory", types=["sibling_page_under_claim"]
        )
    with pytest.raises(ValueError, match="near_foreign_code"):
        manifest.plan_controls(
            lone, split, "m", 1, PARAMS, fmt="theory", types=["near_foreign_code"]
        )
    with pytest.raises(ValueError, match="no paper"):
        manifest.plan_controls(
            lone,
            "dev" if split == "heldout" else "heldout",
            "m",
            1,
            PARAMS,
            fmt="theory",
            types=["blank_page"],
        )
    with pytest.raises(ValueError, match="unknown control"):
        manifest._control_group(lone, "0625/22/M/J/20", split, "m", 0, PARAMS, "magic", "theory")


# ------------------------------------------------------------------------------- manifest


def test_the_manifest_records_a_commitment_never_the_seed_and_round_trips(
    the_pool, tmp_path
) -> None:
    master = "0123456789abcdef0123456789abcdef"
    groups = manifest.plan_groups(the_pool, "heldout", master, 5, PARAMS, fmt="theory")
    lines = manifest.manifest_lines(groups, "heldout", master, PARAMS, the_pool)
    header = json.loads(lines[0])
    assert header["seed_commitment"] == manifest.seed_commitment(master)
    assert (
        master not in "\n".join(lines) and header["n_groups"] == 5 and header["split"] == "heldout"
    )
    assert header["params_version"] == "synthcap-params-1" and len(header["params_sha256"]) == 64
    path = tmp_path / "m.jsonl"
    digest = manifest.write_manifest(path, lines)
    assert digest == manifest.manifest_hash(lines)
    head, rows = manifest.read_manifest(path)
    assert head == header and len(rows) == 5
    assert [manifest.GroupSpec.from_record(r) for r in rows] == groups


# ----------------------------------------------------------------------------- the freeze


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*a: str) -> str:
        done = subprocess.run(  # noqa: S603
            ["git", "-C", str(repo), *a],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    git("config", "commit.gpgsign", "false")
    (repo / "a.txt").write_text("x")
    git("add", "a.txt")
    git("commit", "-q", "-m", "init")
    return repo


def test_held_out_work_is_refused_until_the_tree_is_frozen_and_clean(tmp_path) -> None:
    repo = _repo(tmp_path)
    head = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    with pytest.raises(HeldOutRefused, match="does not exist"):
        require_frozen(repo)
    frozen = repo.parent / "frozen.json"  # outside the tree so it cannot dirty it
    frozen.write_text(json.dumps({"reader_thresholds_hash": "h"}))
    with pytest.raises(HeldOutRefused, match="name a commit"):
        require_frozen(repo, frozen)
    frozen.write_text(json.dumps({"commit": "0" * 40}))
    with pytest.raises(HeldOutRefused, match="froze"):
        require_frozen(repo, frozen)
    frozen.write_text(json.dumps({"commit": head, "reader_thresholds_hash": "h"}))
    assert require_frozen(repo, frozen)["commit"] == head
    (repo / "a.txt").write_text("edited after the freeze")
    with pytest.raises(HeldOutRefused, match="not clean"):
        require_frozen(repo, frozen)
    (repo / "a.txt").write_text("x")
    (repo / "new.txt").write_text("untracked counts too")
    with pytest.raises(HeldOutRefused, match="not clean"):
        require_frozen(repo, frozen)
    with pytest.raises(HeldOutRefused, match="failed"):
        require_frozen(tmp_path / "not-a-repo", frozen)
