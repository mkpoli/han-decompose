"""Unit tests for clean-room overlapping stroke reconstruction."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from shapely.geometry import box
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parent))
import overlap_cut as oc  # noqa: E402


def test_cross_ten_unguided_recovers_overlapping_strokes() -> None:
    """A fused '+' (十) splits into 2 unbroken overlapping strokes with high deletion IoU."""
    horiz = box(100, 460, 900, 540)
    vert = box(460, 100, 540, 900)
    ink = unary_union([horiz, vert])

    res = oc.extract_strokes_unguided(ink, raster_size=256)
    assert len(res.strokes) == 2
    assert res.union_fidelity > 0.99
    assert res.spill_ratio < 1e-4
    assert res.overlap_ratio > 0.03  # shared center square is preserved!

    metrics = oc.one_to_one_stroke_metrics([s.polygon for s in res.strokes], [horiz, vert])
    assert metrics["mean_stroke_iou"] > 0.95
    assert metrics["mean_deletion_iou"] > 0.95


def test_t_junction_preserves_host_and_extends_abutment() -> None:
    """A fused 'T' (丁) keeps the horizontal unbroken and extends the vertical into the join."""
    top = box(100, 760, 900, 840)
    stem = box(460, 100, 540, 800)  # overlaps halfway into top bar
    ink = unary_union([top, stem])

    res = oc.extract_strokes_unguided(ink, raster_size=256)
    assert len(res.strokes) == 2
    assert res.union_fidelity > 0.99
    assert res.overlap_ratio > 0.01

    metrics = oc.one_to_one_stroke_metrics([s.polygon for s in res.strokes], [top, stem])
    assert metrics["mean_stroke_iou"] > 0.95
    assert metrics["mean_deletion_iou"] > 0.95


def test_mountain_guided_beats_disjoint_at_joins() -> None:
    """A fused 山 (㇑㇄㇑) guided by 3 centerlines keeps overlapping joins intact."""
    center_v = box(460, 200, 540, 880)
    left_v = box(160, 160, 240, 680)
    bottom_h = box(160, 160, 840, 240)
    right_v = box(760, 120, 840, 680)
    # Reference 3 strokes: center ㇑, left+bottom ㇄, right ㇑
    ref_center = center_v
    ref_elbow = unary_union([left_v, bottom_h])
    ref_right = right_v
    ink = unary_union([ref_center, ref_elbow, ref_right])

    guides = [
        np.array([[500.0, 880.0], [500.0, 200.0]]),
        np.array([[200.0, 680.0], [200.0, 200.0], [800.0, 200.0]]),
        np.array([[800.0, 680.0], [800.0, 120.0]]),
    ]
    res = oc.extract_strokes_guided(ink, guides, raster_size=256)
    assert len(res.strokes) == 3
    assert res.union_fidelity > 0.99
    assert res.overlap_ratio > 0.02

    metrics = oc.one_to_one_stroke_metrics(
        [s.polygon for s in res.strokes], [ref_center, ref_elbow, ref_right]
    )
    assert metrics["mean_stroke_iou"] > 0.95
    assert metrics["mean_deletion_iou"] > 0.95


def test_mask_to_polygon_preserves_annulus_counter() -> None:
    """An annular ring (e.g. fused 口 counter) must not be misclassified as a hole."""
    outer = box(100, 100, 900, 900)
    hole = box(260, 260, 740, 740)
    annulus = outer.difference(hole)
    b = annulus.bounds
    scale = 256.0 / 800.0
    mask, pad = oc.rasterise_polygon(annulus, b, scale)
    recovered = oc.mask_to_polygon(mask, b, scale, pad)
    assert not recovered.is_empty
    assert oc.polygon_iou(recovered, annulus) > 0.98


def test_find_notch_cuts_rejects_crossing_diagonals() -> None:
    """A '+' crossing has 4 side cuts around the center and zero diagonal chords."""
    horiz = box(100, 460, 900, 540)
    vert = box(460, 100, 540, 900)
    ink = unary_union([horiz, vert])
    cuts = oc.find_notch_cuts(ink, stroke_width=80.0)
    assert len(cuts) == 4
    for pa, pb in cuts:
        # Every accepted cut is an ~80-unit side, never a ~113-unit diagonal.
        assert abs(float(np.hypot(*(pb - pa))) - 80.0) < 5.0


