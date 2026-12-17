"""Tests for production overlapping stroke reconstruction (`han_decompose.cutters.stroke`)."""

from __future__ import annotations

import numpy as np
import pytest

shapely = pytest.importorskip("shapely")
pytest.importorskip("skimage")
pytest.importorskip("scipy")
pytest.importorskip("PIL")

from shapely.geometry import box as sbox  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from han_decompose import identifiers as I  # noqa: E402
from han_decompose.cutters import stroke as st  # noqa: E402
from han_decompose.cutters.subpiece import contours_to_path  # noqa: E402
from han_decompose.pieces import Drawing  # noqa: E402
from han_decompose.schema import Json, problems  # noqa: E402

from .conftest import FONT  # noqa: E402
from .fonts import pinned_face  # noqa: E402


def test_cross_ten_unguided_recovers_overlapping_strokes() -> None:
    """A fused '+' (十) splits into 2 unbroken overlapping strokes with high deletion IoU."""
    horiz = sbox(100, 460, 900, 540)
    vert = sbox(460, 100, 540, 900)
    ink = unary_union([horiz, vert])

    res = st.extract_strokes_unguided(ink, raster_size=256)
    assert len(res.strokes) == 2
    assert res.union_fidelity > 0.99
    assert res.spill_ratio < 1e-4
    assert res.overlap_ratio > 0.03

    metrics = st.one_to_one_stroke_metrics([s.polygon for s in res.strokes], [horiz, vert])
    assert metrics["mean_stroke_iou"] > 0.95
    assert metrics["mean_deletion_iou"] > 0.95


def test_t_junction_preserves_host_and_extends_abutment() -> None:
    """A fused 'T' (丁) keeps the horizontal unbroken and extends the vertical into the join."""
    top = sbox(100, 760, 900, 840)
    stem = sbox(460, 100, 540, 800)
    ink = unary_union([top, stem])

    res = st.extract_strokes_unguided(ink, raster_size=256)
    assert len(res.strokes) == 2
    assert res.union_fidelity > 0.99
    assert res.overlap_ratio > 0.01

    metrics = st.one_to_one_stroke_metrics([s.polygon for s in res.strokes], [top, stem])
    assert metrics["mean_stroke_iou"] > 0.95
    assert metrics["mean_deletion_iou"] > 0.95


def test_mountain_guided_beats_disjoint_at_joins() -> None:
    """A fused 山 (㇑㇄㇑) guided by 3 centerlines keeps overlapping joins intact."""
    center_v = sbox(460, 200, 540, 880)
    left_v = sbox(160, 160, 240, 680)
    bottom_h = sbox(160, 160, 840, 240)
    right_v = sbox(760, 120, 840, 680)
    ref_elbow = unary_union([left_v, bottom_h])
    ink = unary_union([center_v, ref_elbow, right_v])

    guides = [
        np.array([[500.0, 880.0], [500.0, 200.0]]),
        np.array([[200.0, 680.0], [200.0, 200.0], [800.0, 200.0]]),
        np.array([[800.0, 680.0], [800.0, 120.0]]),
    ]
    res = st.extract_strokes_guided(ink, guides, raster_size=256)
    assert len(res.strokes) == 3
    assert res.union_fidelity > 0.99
    assert res.overlap_ratio > 0.02

    metrics = st.one_to_one_stroke_metrics([s.polygon for s in res.strokes], [center_v, ref_elbow, right_v])
    assert metrics["mean_stroke_iou"] > 0.95
    assert metrics["mean_deletion_iou"] > 0.95


def test_path_to_shapely_and_shapely_to_contours_preserve_counters() -> None:
    """Converting a real font 口 (U+53E3) pathops.Path to Shapely and back to Schema 2.0 contours
    preserves both the outer boundary and inner counter."""
    drawing = Drawing(pinned_face(FONT))
    kou = drawing.glyph("U+53E3")
    assert kou is not None

    geom = st.path_to_shapely(kou.outline)
    assert not geom.is_empty
    assert abs(geom.area - abs(kou.outline.area)) < 0.02 * abs(kou.outline.area)

    contours = st.shapely_to_contours(geom)
    assert len(contours) == 2, "口 must serialize as 1 outer shell + 1 inner counter"
    roundtrip = contours_to_path(contours)
    assert abs(abs(roundtrip.area) - abs(kou.outline.area)) < 0.02 * abs(kou.outline.area)


def test_extract_glyph_strokes_subtract_and_schema_validation() -> None:
    """Real Noto Sans 十 (U+5341) decomposes into 2 overlapping strokes, cleanly subtracts the
    vertical stem to leave an unbroken horizontal bar, and serializes to a valid Schema 2.0
    `strokes@2.0` file."""
    drawing = Drawing(pinned_face(FONT))
    shi = drawing.glyph("U+5341")
    assert shi is not None

    res = st.extract_glyph_strokes(shi, raster_size=256)
    assert len(res.strokes) == 2
    assert res.union_fidelity > 0.98
    assert res.overlap_ratio > 0.02

    # Drop the taller (vertical) stroke; the surviving horizontal stroke must remain wide and unbroken.
    vert_idx = max(res.strokes, key=lambda s: s.polygon.bounds[3] - s.polygon.bounds[1]).index
    remaining = st.subtract_strokes(res, [vert_idx])
    assert len(remaining) == 1
    rem_path = contours_to_path(remaining)
    x0, y0, x1, y1 = rem_path.bounds
    assert (x1 - x0) > 600.0 and (y1 - y0) < 160.0

    cut_id = I.cut_id(I.glyph_id(FONT, "U+5341"), [I.step("十", "deal", ())])
    entry = st.stroke_record(
        cut_id,
        list(range(len(shi.contours))),
        res,
        stroke_types=["一", "丨"],
        contour_paths=list(shi.paths),
    )
    strokes_file: Json = {
        "format": "han-decompose/strokes@2.0",
        "font": FONT,
        "licence": "OFL-1.1",
        "copyright": "Copyright 2014-2021 Adobe",
        "glyphs": {"U+5341": [entry]},
    }
    assert problems("strokes", strokes_file) == []

    # Disjoint 二 (U+4E8C) assigns each bar only its own source contour index.
    er = drawing.glyph("U+4E8C")
    assert er is not None and len(er.contours) == 2
    er_res = st.extract_glyph_strokes(er, raster_size=256)
    er_cut_id = I.cut_id(I.glyph_id(FONT, "U+4E8C"), [I.step("二", "deal", ())])
    er_entry = st.stroke_record(er_cut_id, [0, 1], er_res, contour_paths=list(er.paths))
    er_strokes = er_entry["strokes"]
    assert isinstance(er_strokes, list) and len(er_strokes) == 2
    assert sorted(s["contours"] for s in er_strokes) == [[0], [1]]

    # Empty stroke records are rejected instead of emitting schema-invalid empty arrays.
    empty_res = st.ExtractionResult(
        strokes=[], junctions=[], branches=[], union_fidelity=0.0, overlap_ratio=0.0, spill_ratio=0.0
    )
    with pytest.raises(ValueError):
        st.stroke_record(cut_id, [0], empty_res)


def test_mask_to_polygon_preserves_nested_island_and_isolated_dot() -> None:
    """Nested foreground islands (like 回's inner square) survive `mask_to_polygon`, and an
    isolated dot beside a tall bar stays its own stroke instead of merging into the bar."""
    outer = sbox(100, 100, 900, 900).difference(sbox(240, 240, 760, 760))
    island = sbox(380, 380, 620, 620)
    nested = unary_union([outer, island])
    b = nested.bounds
    scale = 256.0 / 800.0
    mask, pad = st.rasterise_polygon(nested, b, scale)
    recovered = st.mask_to_polygon(mask, b, scale, pad)
    assert st.polygon_iou(recovered, nested) > 0.96

    bar = sbox(200, 100, 280, 900)
    dot = sbox(600, 450, 700, 550)
    res = st.extract_strokes_unguided(unary_union([bar, dot]), raster_size=256)
    assert len(res.strokes) == 2
