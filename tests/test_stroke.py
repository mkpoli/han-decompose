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
    entry = st.stroke_record(cut_id, list(range(len(shi.contours))), res, stroke_types=["一", "丨"])
    strokes_file: Json = {
        "format": "han-decompose/strokes@2.0",
        "font": FONT,
        "licence": "OFL-1.1",
        "copyright": "Copyright 2014-2021 Adobe",
        "glyphs": {"U+5341": [entry]},
    }
    assert problems("strokes", strokes_file) == []
