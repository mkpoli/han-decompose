"""Regression tests for multi-technology splitting resolvers in `cutters/deal.py`."""

from __future__ import annotations

import pytest

from han_decompose import descriptions, pins
from han_decompose.cutters import deal
from han_decompose.outline import Face
from han_decompose.pieces import Drawing

FONT = "noto-sans-cjk-jp@2.004"


def _cached_drawing(font_id: str = FONT) -> Drawing:
    row = pins.font(font_id)
    try:
        path = pins.font_path(row, fetch=False)
    except pins.PinError:
        pytest.skip(f"{font_id} is not in the local cache")
    return Drawing(Face(row, path))


def _cached_table() -> descriptions.Table:
    try:
        return descriptions.table("babelstone")
    except pins.PinError:
        pytest.skip("babelstone table is not in the local cache")


def test_synthetic_template_resolves_compound_no_reference_glyph() -> None:
    """㠭 (⿱⿰工工⿰工工) has two compound operands with no standalone glyph; synthetic recursive
    template composition supplies fingerprints for both ⿰工工 operands and resolves the split."""
    table, drawing = _cached_table(), _cached_drawing()
    glyph = drawing.glyph("U+382D")
    desc = table.first("㠭")
    assert glyph is not None and desc is not None
    rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert len(rows[0]["cuts"]) == 4


def test_tiebreak_resolves_ambiguous_reading() -> None:
    """㒾 (⿱冃施) previously raised `ambiguous`; aspect-ratio + floor + gap tie-breaking resolves it."""
    table, drawing = _cached_table(), _cached_drawing()
    glyph = drawing.glyph("U+34BE")
    desc = table.first("㒾")
    assert glyph is not None and desc is not None
    rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert [c["class"] for c in rows[0]["cuts"]] == ["u:5183", "u:65BD"]


def test_contour_fallback_resolves_too_few_pieces_after_subpiece() -> None:
    """㐁 (⿱一⿻人口) has touching pieces in piece grain; allow_subpiece cascades to contour grain."""
    table, drawing = _cached_table(), _cached_drawing()
    glyph = drawing.glyph("U+3401")
    desc = table.first("㐁")
    assert glyph is not None and desc is not None
    rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert rows[0]["method"]["grain"] in ("subpiece", "contour")


def test_agglomerative_clustering_handles_too_many_pieces_enclosure() -> None:
    """Enclosures with >12 pieces (too-many-pieces) cluster spatially instead of raising immediately."""
    table, drawing = _cached_table(), _cached_drawing()
    # 癴 (⿸疒攣) has >12 pieces in Noto Sans CJK JP; agglomerative clustering reduces it below MOST_DEALS.
    glyph = drawing.glyph("U+7674")
    desc = table.first("癴")
    if glyph is None or desc is None or len(glyph.pieces) <= 12:
        pytest.skip("Font does not draw 癴 with >12 pieces")
    cutter = deal.Cutter(glyph, [drawing], table.glyph)
    clusters = cutter._enclosure_units(list(range(len(glyph.pieces))), 2)
    assert len(clusters) <= 7
    assert sorted(i for c in clusters for i in c) == list(range(len(glyph.pieces)))


def test_compound_boundary_fused_edge_dot_rejects_piece_and_recovers_via_subpiece() -> None:
    """Noto Sans CJK JP 㱎 (U+3C4E, ⿰⿱眔魚欠) fuses 魚's fourth 灬 dot into 欠's leg.
    Piece-grain must reject the corrupt split via `_boundary_leaf` in `fused_edge_dot`, and
    `allow_subpiece=True` recovers a clean sub-piece cut separating the dot from 欠."""
    table, drawing = _cached_table(), _cached_drawing()
    glyph = drawing.glyph("U+3C4E")
    desc = table.first("㱎")
    assert glyph is not None and desc is not None

    with pytest.raises(deal.Skipped) as skipped:
        deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=False)
    assert skipped.value.code == "unlike-element"

    rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert rows[0]["method"]["grain"] in ("contour", "subpiece")
    # Contour-grain must preserve intact `魚` pieces (contour 6 = top horizontal of 𠂊 stays in 魚).
    fish_contour_cut = next(c for c in rows[0]["cuts"] if c["class"] == "u:9B5A")
    assert 6 in fish_contour_cut["contours"] and 9 in fish_contour_cut["contours"]

    sub_rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, grain="subpiece")
    assert len(sub_rows) == 1 and sub_rows[0]["chosen"] is True
    assert sub_rows[0]["method"]["grain"] == "subpiece"
    fish_cut = next(c for c in sub_rows[0]["cuts"] if c["class"] == "u:9B5A")
    assert "outline" in fish_cut


def test_contour_first_cascade_resolves_unmerged_stroke_fusions() -> None:
    """Noto Sans 鼇 (U+9F07, ⿱敖黽) and 䆠 (U+41A0, ⿱穴臣) have unmerged stroke contours;
    contour-first cascade resolves them cleanly with exact font contours instead of bad neck cuts."""
    table, drawing = _cached_table(), _cached_drawing()
    for cp, ch in (("U+9F07", "鼇"), ("U+41A0", "䆠"), ("U+420A", "䈊")):
        glyph = drawing.glyph(cp)
        desc = table.first(ch)
        assert glyph is not None and desc is not None
        rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
        assert len(rows) == 1 and rows[0]["chosen"] is True
        assert rows[0]["method"]["grain"] == "contour"
        assert rows[0]["evidence"]["redrawn"] >= 0.60


def test_stretched_component_soft_likeness_rescue() -> None:
    """䞰 (U+47B0, ⿺走赤) has a stretched 走 boat whose strict likeness is 0.27 but soft likeness
    is 0.45 alongside a strong 0.65 赤 match; bounded soft-likeness rescue accepts the clean split."""
    table, drawing = _cached_table(), _cached_drawing()
    glyph = drawing.glyph("U+47B0")
    desc = table.first("䞰")
    assert glyph is not None and desc is not None
    rows = deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert rows[0]["method"]["grain"] == "piece"


def test_unlike_whole_retry_rejects_marginal_contour_scramble() -> None:
    """差 (U+5DEE, ⿸⺶工) and Noto Serif 㖝 (U+359D, ⿱未𠮟) fail piece-grain with unlike-whole;
    retry must not accept a marginal contour scramble (0.45) or serif-chopping subpiece cut (0.49)."""
    table, drawing = _cached_table(), _cached_drawing()
    glyph = drawing.glyph("U+5DEE")
    desc = table.first("差")
    assert glyph is not None and desc is not None
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(glyph, [drawing], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert skipped.value.code == "unlike-whole"

    serif = _cached_drawing("noto-serif-cjk-jp@2.003")
    g2 = serif.glyph("U+359D")
    d2 = table.first("㖝")
    assert g2 is not None and d2 is not None
    with pytest.raises(deal.Skipped) as skipped2:
        deal.read(g2, [serif], d2, d2.tree(), table.glyph, allow_subpiece=True)
    assert skipped2.value.code == "unlike-whole"


def test_plangothic_multi_point_fused_zhuan_is_not_mis_cut() -> None:
    """Plangothic P1 篿 (U+7BFF, ⿱𥫗專) fuses 𥫗 to 專's top bar at multiple points; subpiece must
    not slice 專's central stem below its top horizontal bar and hand that bar to 𥫗."""
    table = _cached_table()
    ns = _cached_drawing()
    pg = _cached_drawing("plangothic-p1@2.9.5795")
    glyph = pg.glyph("U+7BFF")
    desc = table.first("篿")
    assert glyph is not None and desc is not None
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(glyph, [pg, ns], desc, desc.tree(), table.glyph, allow_subpiece=True)
    assert skipped.value.code == "too-few-pieces"


def test_contour_intact_piece_tiebreak_resolves_xiang_and_rang() -> None:
    """At contour grain, penalizing shattered intact pieces resolves near-ties in favor of the
    split that keeps unfused components whole: Noto Sans 鯗 (U+9BD7, ⿳䒑夫魚) keeps all 11
    contours of 魚 intact, and Noto Serif 瓤 (U+74E4, ⿰襄瓜) keeps 襄's right 口 intact."""
    table = _cached_table()
    ns = _cached_drawing()
    g1 = ns.glyph("U+9BD7")
    d1 = table.first("鯗")
    assert g1 is not None and d1 is not None
    r1 = deal.read(g1, [ns], d1, d1.tree(), table.glyph, allow_subpiece=True)
    assert len(r1) == 1 and r1[0]["chosen"] is True and r1[0]["method"]["grain"] == "contour"
    fish = next(c for c in r1[0]["cuts"] if c["class"] == "u:9B5A")
    assert len(fish["contours"]) == 11

    nf = _cached_drawing("noto-serif-cjk-jp@2.003")
    g2 = nf.glyph("U+74E4")
    d2 = table.first("瓤")
    assert g2 is not None and d2 is not None
    r2 = deal.read(g2, [nf, ns], d2, d2.tree(), table.glyph, allow_subpiece=True)
    assert len(r2) == 1 and r2[0]["chosen"] is True and r2[0]["method"]["grain"] == "contour"
    assert [len(c["contours"]) for c in r2[0]["cuts"]] == [18, 6]


def test_relaxed_overlap_fallback_resolves_sweeping_hooks_without_regressing_jue() -> None:
    """When strict max_overlap=0.50 finds zero ordered runs, retrying runs at 0.76 resolves
    Plangothic 疋 (U+758B, ⿱乛龰) and 夢 (U+5922, ⿳⿱艹罒冖夕) while leaving 爵 (U+7235) rejected."""
    table = _cached_table()
    ns = _cached_drawing()
    pg = _cached_drawing("plangothic-p1@2.9.5795")

    for cp, ch, expected_grain in (("U+758B", "疋", "subpiece"), ("U+5922", "夢", "piece")):
        g = pg.glyph(cp)
        d = table.first(ch)
        assert g is not None and d is not None
        rows = deal.read(g, [pg, ns], d, d.tree(), table.glyph, allow_subpiece=True)
        assert len(rows) == 1 and rows[0]["chosen"] is True
        assert rows[0]["method"]["grain"] == expected_grain
        assert rows[0]["evidence"]["redrawn"] >= 0.70

    g_jue = pg.glyph("U+7235")
    d_jue = table.first("爵")
    assert g_jue is not None and d_jue is not None
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(g_jue, [pg, ns], d_jue, d_jue.tree(), table.glyph, allow_subpiece=True)
    assert skipped.value.code == "unlike-element"


def test_hole_bridge_subpiece_resolves_fused_counter_loops() -> None:
    """Notch-anchored, symmetric 2-chord hole-bridge cuts resolve Plangothic 巻 (U+5DFB, ⿱龹己)
    cleanly while rejecting asymmetric half-hole / mid-stroke cuts on 善 (U+5584), 養 (U+990A),
    and 篿 (U+7BFF)."""
    table = _cached_table()
    ns = _cached_drawing()
    pg = _cached_drawing("plangothic-p1@2.9.5795")

    g = pg.glyph("U+5DFB")
    d = table.first("巻")
    assert g is not None and d is not None
    rows = deal.read(g, [pg, ns], d, d.tree(), table.glyph, allow_subpiece=True)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert rows[0]["method"]["grain"] == "subpiece"
    assert rows[0]["evidence"]["redrawn"] >= 0.55

    for cp, ch in (("U+5584", "善"), ("U+990A", "養")):
        g_bad = pg.glyph(cp)
        d_bad = table.first(ch)
        assert g_bad is not None and d_bad is not None
        with pytest.raises(deal.Skipped):
            deal.read(g_bad, [pg, ns], d_bad, d_bad.tree(), table.glyph, allow_subpiece=True)

