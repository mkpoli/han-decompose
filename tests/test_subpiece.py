import pathops
import pytest

from han_decompose import descriptions
from han_decompose import geometry as G
from han_decompose.cutters import deal, subpiece, survey
from han_decompose.pieces import Drawing, Glyph, assemble
from han_decompose.schema import Json, problems

from .conftest import FONT
from .fonts import pinned_face
from .test_pieces import box


def _union(*paths: G.Path) -> G.Path:
    return G.union_of(list(paths))


def _hollow_box(x0: float, y0: float, x1: float, y1: float, t: float) -> G.Path:
    outer = box(x0, y0, x1, y1)
    inner = box(x0 + t, y0 + t, x1 - t, y1 - t)
    out = pathops.op(outer, inner, pathops.PathOp.DIFFERENCE)
    out.simplify()
    return out


def test_find_notches_and_watertight_neck_split_on_bridged_bars() -> None:
    # Two vertical bars bridged by a narrow horizontal neck: 4 concave notches at the bridge corners.
    left = box(100, 100, 300, 900)
    right = box(500, 100, 700, 900)
    bridge = box(280, 460, 520, 540)
    fused = _union(left, right, bridge)

    necks = subpiece.candidate_necks(fused)
    assert necks, "bridged bars must yield at least one candidate neck"
    assert necks[0].length == pytest.approx(80.0, abs=6.0)

    parts = subpiece.split_at_chord(fused, necks[0].p0, necks[0].p1)
    assert parts is not None and len(parts) == 2

    orig_area = abs(fused.area)
    parts_area = sum(abs(p.area) for p in parts)
    assert abs(parts_area - orig_area) < 0.005 * orig_area, "split must be watertight"

    overlap = abs(pathops.op(parts[0], parts[1], pathops.PathOp.INTERSECTION).area)
    assert overlap < 1.0, "split halves must not overlap"


def test_t_junction_single_notch_raycast_splits_cleanly() -> None:
    # A vertical stem with a horizontal arm extending from its right side (L/T-junction).
    stem = box(100, 100, 220, 900)
    arm = box(200, 450, 700, 530)
    fused = _union(stem, arm)

    splits = subpiece.subpiece_candidates(fused, max_splits=6)
    assert splits, "T-junction should produce at least one sub-piece split"
    best = splits[0]
    assert len(best.parts) == 2
    orig_area = abs(fused.area)
    assert abs(sum(abs(p.area) for p in best.parts) - orig_area) < 0.005 * orig_area


def test_neck_chords_never_cut_through_a_counter() -> None:
    # A 口-like hollow square fused via a short stem to a 十-like cross above it (like 古).
    mouth = _hollow_box(220, 100, 780, 460, 60)
    cross_h = box(150, 680, 850, 750)
    cross_v = box(465, 440, 535, 900)
    fused = _union(mouth, cross_h, cross_v)

    necks = subpiece.candidate_necks(fused)
    assert necks
    # The top-ranked neck should sever the 70u vertical stem connecting 十 and 口.
    assert any(60.0 <= n.length <= 85.0 for n in necks[:4])
    splits = subpiece.subpiece_candidates(fused, max_splits=6)
    # At least one split should preserve the hollow counter of 口 intact in the lower piece.
    assert any(
        len(s.parts) == 2 and any(G.windows([p]) == 1 for p in s.parts)
        for s in splits
    )


def _cached_table() -> descriptions.Table:
    try:
        return descriptions.table("babelstone")
    except Exception:
        pytest.skip("The pinned tables are not in the cache; run `han-decompose fetch`.")


def test_deal_subpiece_recovers_fused_synthetic_gu_and_validates_schema(outlines: Json, cuts: Json) -> None:
    """Fusing 十 and 口 from a real font into a single piece causes piece-grain `deal.read` to fail
    with `too-few-pieces`, while `allow_subpiece=True` cuts the connecting neck and produces a
    Schema 2.0-valid `subpiece` reading with synthetic `outline` contours."""
    table = _cached_table()
    drawing = Drawing(pinned_face(FONT))
    shi = drawing.glyph("U+5341")  # 十
    kou = drawing.glyph("U+53E3")  # 口
    gu_desc = table.first("古")
    assert shi is not None and kou is not None and gu_desc is not None

    # Build a synthetic single-piece fused 古 (十 touching 口's top bar with a 70u stem).
    shi_scaled = G.scaled(shi.pieces, (160, 450, 840, 920))
    kou_scaled = G.scaled(kou.pieces, (220, 80, 780, 470))
    fused_outline = G.union_of([*shi_scaled, *kou_scaled])
    contours = subpiece.path_to_contours(fused_outline)
    paths = [G.filled(c) for c in fused_outline.contours]
    fused_glyph: Glyph = assemble(FONT, "U+53E4", contours, paths, fused_outline, 1000.0)
    assert len(fused_glyph.pieces) == 1, "synthetic fused 古 must be a single merged piece"

    with pytest.raises(deal.Skipped) as skipped:
        deal.read(fused_glyph, [drawing], gu_desc, gu_desc.tree(), table.glyph)
    assert skipped.value.code == "too-few-pieces"

    rows = deal.read(fused_glyph, [drawing], gu_desc, gu_desc.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1
    row = rows[0]
    assert row["method"]["grain"] == "subpiece"
    assert row["complete"] is True
    assert len(row["cuts"]) == 2
    assert all("outline" in cut and len(cut["outline"]) >= 1 for cut in row["cuts"])

    # Synthetic outlines are quantized at Q=100, so cut boxes sit on the 1000-unit em (not 1/100th).
    assert row["cuts"][0]["box"][2] - row["cuts"][0]["box"][0] > 400.0
    assert row["cuts"][1]["box"][2] - row["cuts"][1]["box"][0] > 300.0
    assert row["cuts"][0]["sig"] != row["cuts"][1]["sig"]

    # Validate against Schema 2.0 with the synthetic outline file.
    outlines_file: Json = {**outlines, "glyphs": {"U+53E4": fused_glyph.record()}}
    cuts_file: Json = {
        **{k: cuts[k] for k in ("format", "font", "design")},
        "drawn": {},
        "readings": rows,
        "skipped": [],
    }
    assert problems("outlines", outlines_file) == []
    assert problems("cuts", cuts_file, outlines_file) == []

    # Corrupting a sub-piece cut's box is caught against its synthetic outline.
    bad_cut = {**row["cuts"][0], "box": [0, 0, 10, 10]}
    bad_file: Json = {**cuts_file, "readings": [{**row, "cuts": [bad_cut, row["cuts"][1]]}]}
    assert any("the outline spans" in msg for msg in problems("cuts", bad_file, outlines_file))

    # Duplicate sibling synthetic outlines sharing contours are rejected.
    dup_cut = {**row["cuts"][1], "outline": row["cuts"][0]["outline"], "box": row["cuts"][0]["box"]}
    dup_file: Json = {**cuts_file, "readings": [{**row, "cuts": [row["cuts"][0], dup_cut]}]}
    assert any("overlaps sibling" in msg for msg in problems("cuts", dup_file, outlines_file))

    # Synthetic outlines are rejected on ordinary piece-grain readings.
    piece_row = {**row, "method": {**row["method"], "grain": "piece"}}
    piece_file: Json = {**cuts_file, "readings": [piece_row]}
    assert any("only allowed in a subpiece reading" in msg for msg in problems("cuts", piece_file, outlines_file))


def test_deal_subpiece_recovers_real_fused_noto_gu() -> None:
    """Real Noto Sans CJK JP `古` (U+53E4) is a single fused piece in piece-grain; `allow_subpiece`
    splits it cleanly into 十 and 口 with a valid Schema 2.0 reading and exact ink conservation."""
    table = _cached_table()
    drawing = Drawing(pinned_face(FONT))
    glyph = drawing.glyph("U+53E4")
    desc = table.first("古")
    assert glyph is not None and desc is not None
    if len(glyph.pieces) >= 2:
        pytest.skip("This font does not fuse 古 into a single piece.")

    # Every returned sub-piece candidate preserves original ink area (no filled counters).
    orig_area = abs(glyph.pieces[0].area)
    for cand in subpiece.subpiece_candidates(glyph.pieces[0], max_splits=6):
        assert abs(sum(abs(p.area) for p in cand.parts) - orig_area) <= max(0.015 * orig_area, G.EPS_AREA)

    rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1
    assert rows[0]["method"]["grain"] in ("contour", "subpiece")
    assert rows[0]["complete"] is True
    assert [c["class"] for c in rows[0]["cuts"]] == ["u:5341", "u:53E3"]

    sub_rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, grain="subpiece")
    assert len(sub_rows) == 1
    assert sub_rows[0]["method"]["grain"] == "subpiece"
    assert sub_rows[0]["complete"] is True
    assert [c["class"] for c in sub_rows[0]["cuts"]] == ["u:5341", "u:53E3"]
    assert all("outline" in c for c in sub_rows[0]["cuts"])
    # Ten (十) spans most of the em width (~895u), not 1/100th scale.
    shi_box = sub_rows[0]["cuts"][0]["box"]
    assert shi_box[2] - shi_box[0] > 500.0


def test_survey_allow_subpiece_recovers_fused_gu() -> None:
    """`survey.survey(..., allow_subpiece=True)` recovers fused `古` that piece-grain skips."""
    table = _cached_table()
    drawing = Drawing(pinned_face(FONT))
    glyph = drawing.glyph("U+53E4")
    if glyph is None or len(glyph.pieces) >= 2:
        pytest.skip("This font does not fuse 古 into a single piece.")

    skipped = list(survey.survey(table, [drawing], "口", only=["古"]))
    assert len(skipped) == 1 and skipped[0].readings is None

    recovered = list(survey.survey(table, [drawing], "口", only=["古"], allow_subpiece=True))
    assert len(recovered) == 1 and recovered[0].readings is not None
    assert recovered[0].readings[0]["method"]["grain"] in ("contour", "subpiece")


def test_subpiece_survey_emits_only_schema_valid_readings() -> None:
    """Every reading emitted by `grain='subpiece'` passes `schema.problems` without PathOpsError
    or ink reconstruction drift (regression for 匳, 卭, 叩)."""
    from han_decompose.store import Store

    table = _cached_table()
    drawing = Drawing(pinned_face(FONT))
    for char, target in (("匳", "匚"), ("卭", "工"), ("叩", "口")):
        store = Store()
        for outcome in survey.survey(table, [drawing], target, only=[char], holds={char}, grain="subpiece"):
            if outcome.readings is not None:
                for row in outcome.readings:
                    store.reading(row)
                for glyph_id, record in outcome.glyphs.items():
                    font, selector = glyph_id.split("/", 1)
                    store.record(font, selector, record)
        files = dict(store.files())
        for name, cut_file in files.items():
            if name.startswith("cuts/"):
                outlines_file = files[name.replace("cuts/", "outlines/")]
                assert problems("cuts", cut_file, outlines_file) == [], f"{char}: {name}"


def _synthetic_glyph(selector: str, outline: G.Path) -> Glyph:
    contours = subpiece.path_to_contours(outline)
    paths = [G.filled(c) for c in outline.contours]
    return assemble(FONT, selector, contours, paths, outline, 1000.0)


class _MemoryDrawing(Drawing):
    """In-memory Drawing fixture so multi-cut tests run in CI without cached fonts or tables."""

    def __init__(self, glyphs: dict[str, Glyph]) -> None:
        self.id = FONT
        self.kept: dict[object, object] = {}
        self._store = glyphs

    def glyph(self, selector: str) -> Glyph | None:
        return self._store.get(selector)


def test_multicut_subpiece_offline_three_way_and_unsplittable_bars(outlines: Json, cuts: Json) -> None:
    """Cache-free CI regression: a 3-way fused `⿳十口十` stack (even flanked by two larger
    unsplittable `丨` bars in `⿲丨⿳十口十丨`) is cleanly recovered by 2 chained cuts."""
    shi_path = _union(box(150, 460, 850, 540), box(460, 100, 540, 900))
    kou_path = _hollow_box(200, 150, 800, 850, 70)
    bar_path = box(420, 60, 580, 940)
    drawing = _MemoryDrawing(
        {
            "U+5341": _synthetic_glyph("U+5341", shi_path),
            "U+53E3": _synthetic_glyph("U+53E3", kou_path),
            "U+4E28": _synthetic_glyph("U+4E28", bar_path),
        }
    )
    top_shi = G.scaled([shi_path], (200, 620, 800, 940))
    mid_kou = G.scaled([kou_path], (260, 350, 740, 640))
    bot_shi = G.scaled([shi_path], (200, 60, 800, 400))

    # 1. Pure 1-piece 3-element stack `⿳十口十`.
    stack_glyph = _synthetic_glyph("U+53E4", G.union_of([*top_shi, *mid_kou, *bot_shi]))
    assert len(stack_glyph.pieces) == 1
    desc_stack = descriptions.Description(source="babelstone", subject="古", text="⿳十口十")
    glyph_of = lambda s: s if len(s) == 1 else None  # noqa: E731
    rows = deal.read(stack_glyph, [drawing], desc_stack, desc_stack.tree(), glyph_of, allow_subpiece=True)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert [c["class"] for c in rows[0]["cuts"]] == ["u:5341", "u:53E3", "u:5341"]
    outlines_file: Json = {**outlines, "glyphs": {"U+53E4": stack_glyph.record()}}
    cuts_file: Json = {
        **{k: cuts[k] for k in ("format", "font", "design")},
        "drawn": {},
        "readings": rows,
        "skipped": [],
    }
    assert problems("cuts", cuts_file, outlines_file) == []

    # 2. Same fused stack flanked by two larger unsplittable `丨` bars (`⿲丨⿳十口十丨`):
    #    known-unsplittable bars must not exhaust the depth-2 budget.
    flanked = _synthetic_glyph(
        "U+53E4",
        G.union_of([box(0, 60, 155, 940), box(845, 60, 1000, 940), *top_shi, *mid_kou, *bot_shi]),
    )
    assert len(flanked.pieces) == 3
    desc_flanked = descriptions.Description(source="babelstone", subject="古", text="⿲丨⿳十口十丨")
    rows2 = deal.read(flanked, [drawing], desc_flanked, desc_flanked.tree(), glyph_of, allow_subpiece=True)
    assert len(rows2) == 1 and rows2[0]["chosen"] is True
    assert [c["class"] for c in rows2[0]["cuts"]] == ["u:4E28", "u:5341", "u:53E3", "u:5341", "u:4E28"]


def test_multicut_subpiece_recovers_three_way_fused_stack(outlines: Json, cuts: Json) -> None:
    """A 3-element stack `⿳十口十` fused into a single piece cannot be split by 1 cut (`len=2 < 3`),
    so multi-cut chaining performs 2 watertight neck cuts and produces a Schema 2.0-valid reading."""
    table = _cached_table()
    drawing = Drawing(pinned_face(FONT))
    shi = drawing.glyph("U+5341")  # 十
    kou = drawing.glyph("U+53E3")  # 口
    assert shi is not None and kou is not None

    top_shi = G.scaled(shi.pieces, (200, 620, 800, 940))
    mid_kou = G.scaled(kou.pieces, (260, 350, 740, 640))
    bot_shi = G.scaled(shi.pieces, (200, 60, 800, 400))
    fused_outline = G.union_of([*top_shi, *mid_kou, *bot_shi])
    contours = subpiece.path_to_contours(fused_outline)
    paths = [G.filled(c) for c in fused_outline.contours]
    fused_glyph: Glyph = assemble(FONT, "U+53E4", contours, paths, fused_outline, 1000.0)
    assert len(fused_glyph.pieces) == 1, "3-element synthetic stack must be 1 fused piece"

    desc = descriptions.Description(source="babelstone", subject="古", text="⿳十口十")
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(fused_glyph, [drawing], desc, desc.tree(), table.glyph)
    assert skipped.value.code == "too-few-pieces"

    rows = deal.read(fused_glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1
    row = rows[0]
    assert row["method"]["grain"] == "subpiece"
    assert row["complete"] is True
    assert [c["class"] for c in row["cuts"]] == ["u:5341", "u:53E3", "u:5341"]
    assert all("outline" in c for c in row["cuts"])

    outlines_file: Json = {**outlines, "glyphs": {"U+53E4": fused_glyph.record()}}
    cuts_file: Json = {
        **{k: cuts[k] for k in ("format", "font", "design")},
        "drawn": {},
        "readings": rows,
        "skipped": [],
    }
    assert problems("cuts", cuts_file, outlines_file) == []


def test_split_at_chord_returns_none_on_pieces_of_pathops_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A degenerate sliver causing `pieces_of(diff)` to raise `PathOpsError` rejects the chord."""
    import pathops

    def boom(_path: G.Path) -> list[G.Path]:
        raise pathops.PathOpsError("operation did not succeed")

    monkeypatch.setattr(subpiece, "pieces_of", boom)
    piece = box(100, 100, 900, 900)
    assert subpiece.split_at_chord(piece, (500.0, 100.0), (500.0, 900.0)) is None
