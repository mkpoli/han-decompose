"""Unit tests for clean-room overlapping stroke reconstruction."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon, box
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

    metrics = oc.one_to_one_stroke_metrics([s.polygon for s in res.strokes], [ref_center, ref_elbow, ref_right])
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


def test_t_join_has_exact_host_edge_and_flat_cap_at_different_scales() -> None:
    bar = box(54.25, 121.5, 894.5, 193.75)
    stem = box(381.5, 155, 453.25, 660)
    ink = bar.union(stem)
    guides = [np.array([[80, 155], [856, 155]]), np.array([[417, 155], [417, 650]])]
    for size in (171, 384):
        res = oc.extract_strokes_guided(ink, guides, raster_size=size)
        host, end = (s.polygon for s in res.strokes)
        assert bar.equals(host)
        assert end.equals(box(*end.bounds))
        assert 121.5 < end.bounds[1] < 193.75
        assert host.union(end).equals(ink)


def test_oblique_stem_deletion_restores_curved_host() -> None:
    """A straight chord across the missing curve would leave a two-unit dent."""
    y = np.arange(0, 801, 5)
    x = 400 + 0.001 * (y - 400) ** 2
    left = np.column_stack([x, y])
    host = Polygon(np.vstack([left, left[::-1] + [80, 0]]))
    stem = Polygon([(100, 130), (440, 385), (440, 475), (100, 220)])
    guides = [left + [40, 0], np.array([[100, 175], [440, 430]])]
    ink = host.union(stem)
    assert len(oc.find_notch_cuts(ink, 80)) == 1
    res = oc.extract_strokes_guided(ink, guides)
    spine, arm = (s.polygon for s in res.strokes)
    assert spine.boundary.hausdorff_distance(host.boundary) < 0.25
    assert spine.intersection(arm).area > 1000
    assert spine.union(arm).symmetric_difference(ink).area < 1e-7


def test_multiple_crossings_share_only_their_own_intersection() -> None:
    bar = box(0, 370, 920, 430)
    posts = [box(x, 0, x + 80, 800) for x in (190, 650)]
    ref = [bar, *posts]
    res = oc.extract_strokes_unguided(unary_union(ref))
    assert len(res.strokes) == 3
    assert all(any(s.polygon.equals(p) for s in res.strokes) for p in ref)


def test_multiway_pairing_ignores_nearby_medial_axis_bends() -> None:
    """Short inward bends can make a straight pair look like two diagonals."""
    branches = []
    junction = oc.Junction(0, np.zeros(2), 20)
    for bend, direction in [
        ((-4, -8), (0, -1)),
        ((-4, 8), (0, 1)),
        ((-8, 0), (-1, 0)),
        ((8, 0), (1, 0)),
        ((4, 8), (1, 1)),
        ((4, -8), (1, -1)),
    ]:
        i = len(branches)
        coords = np.vstack([np.linspace([0, 0], bend, 9), bend + np.arange(1, 50)[:, None] * direction])
        branches.append(oc.Branch(i, coords, np.full(len(coords), 10.0)))
        junction.incidences.append((i, 0))
    oc.classify_junctions(branches, [junction])
    assert set(junction.continuations) == {(0, 1), (2, 3)}


def test_short_hook_and_pruned_t_are_distinct() -> None:
    base = box(0, 0, 900, 70)
    terminal = box(0, 0, 70, 200)
    elbow = base.union(terminal)
    assert len(oc.extract_strokes_unguided(elbow).strokes) == 1
    post = box(0, -45, 70, 200)
    res = oc.extract_strokes_unguided(base.union(post))
    assert len(res.strokes) == 2
    assert any(s.polygon.equals(post) for s in res.strokes)


def test_offset_arms_at_a_crossing_do_not_form_a_through_stroke() -> None:
    # Two arms bend into a wide junction from separate parallel tracks.
    junction = oc.Junction(0, np.zeros(2), 20)
    branches = []
    for i, (offset, direction) in enumerate(
        [
            ((-8, 0), (0, -1)),
            ((8, 0), (0, 1)),
            ((0, 0), (-1, 0)),
            ((0, 0), (1, 0)),
        ]
    ):
        coords = np.arange(50)[:, None] * direction + np.minimum(np.arange(50)[:, None] / 10, 1) * offset
        branches.append(oc.Branch(i, coords, np.full(len(coords), 10.0)))
        junction.incidences.append((i, 0))
    oc.classify_junctions(branches, [junction])
    assert junction.continuations == [(2, 3)]
