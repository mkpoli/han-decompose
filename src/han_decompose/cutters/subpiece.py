"""Sub-piece neck cutting for fused glyphs in static fonts.

Static fonts merge overlapping strokes of adjacent components into a single closed outline, so
piece-grain and contour-grain dealing cannot separate them. This module detects concave notches on
a fused piece's outer boundary, pairs candidate neck chords that stay strictly inside the ink, and
splits the piece along a chord with watertight `skia-pathops` boolean operations (exact Bezier
curves preserved everywhere except the straight neck seam).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pathops
from fontTools.pens.recordingPen import RecordingPen

from .. import geometry as G
from ..outline import Contour, Q, commands
from ..pieces import pieces_of

#: Minimum reflex turn angle (radians) to qualify as a concave notch.
MIN_NOTCH_TURN = math.radians(20.0)
#: Minimum reflex turn angle (radians) for single-notch T-junction raycasting.
MIN_RAY_TURN = math.radians(25.0)
#: Local arc window (em-units) for smoothing incoming/outgoing tangents at a boundary vertex.
TANGENT_WINDOW = 18.0
#: Maximum arc distance (em-units) within which adjacent reflex vertices merge into one notch.
NOTCH_CLUSTER_ARC = 24.0
#: Minimum and default maximum neck chord length (em-units).
MIN_NECK_LENGTH = 6.0
MAX_NECK_LENGTH = 220.0
#: Minimum boundary arc length (em-units) on each side of a valid neck cut.
MIN_ARC_SEPARATION = 55.0
#: Half-width (em-units) of the temporary cutting slit before watertight sliver reattachment.
SLIT_HALF_WIDTH = 0.25
#: Extension (em-units) past each chord endpoint so the slit cleanly severs the outer boundary.
SLIT_EXTEND = 1.5


@dataclass(frozen=True)
class Notch:
    """A concave corner on an outer contour ring, with its inward bisector unit vector."""

    point: tuple[float, float]
    index: int
    arc: float
    turn: float
    bisector: tuple[float, float]


@dataclass(frozen=True)
class Neck:
    """A candidate cutting chord inside a fused piece, ranked by `score` (lower is better)."""

    p0: tuple[float, float]
    p1: tuple[float, float]
    length: float
    score: float


@dataclass(frozen=True)
class SubPieceSplit:
    """One watertight split of a fused piece along `chord` into two or more sub-pieces."""

    chord: tuple[tuple[float, float], tuple[float, float]]
    parts: list[G.Path]


def _ring_array(ring: Sequence[tuple[float, float]]) -> G.Array:
    """Closed polyline without the duplicate closing vertex, as an `(N, 2)` float64 array."""
    pts = np.asarray(ring, dtype=np.float64)
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    return pts


def _signed_area(pts: G.Array) -> float:
    """Signed area of a closed polygon (`> 0` for CCW in y-up coordinates)."""
    if len(pts) < 3:
        return 0.0
    nxt = np.roll(pts, -1, axis=0)
    return float(0.5 * np.sum(pts[:, 0] * nxt[:, 1] - nxt[:, 0] * pts[:, 1]))


def _arc_lengths(pts: G.Array) -> tuple[G.Array, float]:
    """Cumulative arc length at each vertex and total perimeter of a closed polygon."""
    nxt = np.roll(pts, -1, axis=0)
    seg = np.hypot(nxt[:, 0] - pts[:, 0], nxt[:, 1] - pts[:, 1])
    cum = np.concatenate(([0.0], np.cumsum(seg[:-1])))
    return cum, float(seg.sum())


def _sample_at_arc(pts: G.Array, cum: G.Array, perim: float, target: float) -> tuple[float, float]:
    """Point along the closed polyline at wrapped arc distance `target`."""
    s = target % perim
    idx = int(np.searchsorted(cum, s, side="right")) - 1
    idx = max(0, min(idx, len(pts) - 1))
    nxt = (idx + 1) % len(pts)
    s0 = float(cum[idx])
    s1 = float(cum[nxt]) if nxt > 0 else perim
    span = max(s1 - s0, 1e-9)
    t = (s - s0) / span
    p0, p1 = pts[idx], pts[nxt]
    return (float(p0[0] + (p1[0] - p0[0]) * t), float(p0[1] + (p1[1] - p0[1]) * t))


def _sample_at_arcs(pts: G.Array, cum: G.Array, perim: float, targets: G.Array) -> G.Array:
    """Vectorized points along the closed polyline at wrapped arc distances `targets`."""
    n = len(pts)
    s = np.mod(targets, perim)
    idx = np.clip(np.searchsorted(cum, s, side="right") - 1, 0, n - 1)
    nxt = (idx + 1) % n
    s0 = cum[idx]
    s1 = np.where(nxt > 0, cum[nxt], perim)
    span = np.maximum(s1 - s0, 1e-9)
    t = (s - s0) / span
    return np.asarray(pts[idx] + (pts[nxt] - pts[idx]) * t[:, None], dtype=np.float64)


def find_notches(
    ring: Sequence[tuple[float, float]],
    *,
    min_turn: float = MIN_NOTCH_TURN,
    window: float = TANGENT_WINDOW,
) -> list[Notch]:
    """Detect concave (reflex) notch apexes on a closed outer ring."""
    pts = _ring_array(ring)
    if len(pts) < 4:
        return []
    if _signed_area(pts) < 0:
        pts = pts[::-1].copy()
    cum, perim = _arc_lengths(pts)
    if perim < 4.0 * window:
        return []

    back = _sample_at_arcs(pts, cum, perim, cum - window)
    fwd = _sample_at_arcs(pts, cum, perim, cum + window)
    vin = pts - back
    vout = fwd - pts
    lin = np.hypot(vin[:, 0], vin[:, 1])
    lout = np.hypot(vout[:, 0], vout[:, 1])
    valid = (lin >= 1e-6) & (lout >= 1e-6)
    if not valid.any():
        return []
    vin_u = np.zeros_like(vin)
    vout_u = np.zeros_like(vout)
    vin_u[valid] = vin[valid] / lin[valid, None]
    vout_u[valid] = vout[valid] / lout[valid, None]
    cross = vin_u[:, 0] * vout_u[:, 1] - vin_u[:, 1] * vout_u[:, 0]
    reflex = valid & (cross < 0.0)
    if not reflex.any():
        return []
    idxs = np.nonzero(reflex)[0]
    dot = np.clip(vin_u[idxs, 0] * vout_u[idxs, 0] + vin_u[idxs, 1] * vout_u[idxs, 1], -1.0, 1.0)
    turns = np.arctan2(-cross[idxs], dot)
    keep = turns >= min_turn
    if not keep.any():
        return []
    idxs = idxs[keep]
    turns = turns[keep]
    bis = vin_u[idxs] - vout_u[idxs]
    blen = np.hypot(bis[:, 0], bis[:, 1])

    raw: list[Notch] = []
    for k in range(len(idxs)):
        bl = float(blen[k])
        if bl < 1e-6:
            continue
        i = int(idxs[k])
        raw.append(
            Notch(
                (float(pts[i, 0]), float(pts[i, 1])),
                i,
                float(cum[i]),
                float(turns[k]),
                (float(bis[k, 0]) / bl, float(bis[k, 1]) / bl),
            )
        )

    if not raw:
        return []

    # Merge contiguous reflex vertices within NOTCH_CLUSTER_ARC into one peak notch.
    clusters: list[list[Notch]] = [[raw[0]]]
    for notch in raw[1:]:
        if notch.arc - clusters[-1][-1].arc <= NOTCH_CLUSTER_ARC:
            clusters[-1].append(notch)
        else:
            clusters.append([notch])
    if len(clusters) > 1 and (perim - clusters[-1][-1].arc) + clusters[0][0].arc <= NOTCH_CLUSTER_ARC:
        clusters[0] = clusters[-1] + clusters[0]
        clusters.pop()

    return [max(cluster, key=lambda n: n.turn) for cluster in clusters]


class _EdgeIndex:
    """Precomputed edge arrays for fast repeated chord/point tests on a single piece."""

    __slots__ = (
        "edges",
        "dx",
        "dy",
        "bounds",
        "nh_x0",
        "nh_y0",
        "nh_y1",
        "nh_ymin",
        "nh_ymax",
        "nh_slope",
    )

    def __init__(self, edges: G.Array) -> None:
        self.edges = edges
        x0, y0, x1, y1 = edges[:, 0], edges[:, 1], edges[:, 2], edges[:, 3]
        self.dx = x1 - x0
        self.dy = y1 - y0
        self.bounds = (
            np.minimum(x0, x1),
            np.maximum(x0, x1),
            np.minimum(y0, y1),
            np.maximum(y0, y1),
        )
        nh = self.dy != 0.0
        self.nh_x0 = x0[nh]
        self.nh_y0 = y0[nh]
        self.nh_y1 = y1[nh]
        self.nh_ymin = self.bounds[2][nh]
        self.nh_ymax = self.bounds[3][nh]
        self.nh_slope = self.dx[nh] / self.dy[nh]


def _point_in_index(x: float, y: float, idx: _EdgeIndex) -> bool:
    if not len(idx.nh_y0):
        return False
    hit = (idx.nh_y0 > y) != (idx.nh_y1 > y)
    if not hit.any():
        return False
    xh = idx.nh_x0[hit] + idx.nh_slope[hit] * (y - idx.nh_y0[hit])
    return bool(int(np.count_nonzero(xh > x)) & 1)


def _points_in_index(xs: G.Array, ys: G.Array, idx: _EdgeIndex) -> np.ndarray:
    n = len(xs)
    if not len(idx.nh_y0) or not n:
        return np.zeros(n, dtype=np.bool_)
    y_lo = float(ys.min())
    y_hi = float(ys.max())
    span = (idx.nh_ymax >= y_lo) & (idx.nh_ymin <= y_hi)
    if not span.any():
        return np.zeros(n, dtype=np.bool_)
    sx0 = idx.nh_x0[span]
    sy0 = idx.nh_y0[span]
    sy1 = idx.nh_y1[span]
    sslope = idx.nh_slope[span]
    yv = ys[:, None]
    hit = (sy0 > yv) != (sy1 > yv)
    xh = sx0 + sslope * (yv - sy0)
    counts = np.count_nonzero(hit & (xh > xs[:, None]), axis=1)
    return np.asarray(counts & 1, dtype=np.bool_)


def _chord_inside_index(
    p0: tuple[float, float],
    p1: tuple[float, float],
    idx: _EdgeIndex,
    samples: int = 9,
) -> bool:
    if not _point_in_index(0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]), idx):
        return False
    if _chord_crosses_edges(p0, p1, idx.edges, edge_dx=idx.dx, edge_dy=idx.dy, edge_bounds=idx.bounds):
        return False
    ts = _CHORD_TS if samples == 9 else np.linspace(0.1, 0.9, samples)
    xs = p0[0] + (p1[0] - p0[0]) * ts
    ys = p0[1] + (p1[1] - p0[1]) * ts
    return bool(np.all(_points_in_index(xs, ys, idx)))


def _point_in_edges(x: float, y: float, edges: G.Array) -> bool:
    """Scalar even-odd point-in-polygon test against `(M, 4)` flattened edges."""
    if not len(edges):
        return False
    y0, y1 = edges[:, 1], edges[:, 3]
    hit = (y0 > y) != (y1 > y)
    if not hit.any():
        return False
    x0, x1 = edges[hit, 0], edges[hit, 2]
    yh0, yh1 = y0[hit], y1[hit]
    xh = x0 + (x1 - x0) * (y - yh0) / (yh1 - yh0)
    return bool(int(np.count_nonzero(xh > x)) & 1)


def _points_in_edges(xs: G.Array, ys: G.Array, edges: G.Array) -> np.ndarray:
    """Vectorized even-odd point-in-polygon test against `(M, 4)` flattened edges."""
    n = len(xs)
    if not len(edges) or not n:
        return np.zeros(n, dtype=np.bool_)
    x0, y0, x1, y1 = edges[:, 0], edges[:, 1], edges[:, 2], edges[:, 3]
    if n == 1:
        y = float(ys[0])
        hit = (y0 > y) != (y1 > y)
        if not hit.any():
            return np.zeros(1, dtype=np.bool_)
        xh = x0[hit] + (x1[hit] - x0[hit]) * (y - y0[hit]) / (y1[hit] - y0[hit])
        return np.asarray([bool(int(np.count_nonzero(xh > float(xs[0]))) & 1)], dtype=np.bool_)
    # Filter edges to the query Y span first, then broadcast (N, K) in NumPy.
    y_lo = float(ys.min())
    y_hi = float(ys.max())
    span = (np.maximum(y0, y1) >= y_lo) & (np.minimum(y0, y1) <= y_hi)
    if not span.any():
        return np.zeros(n, dtype=np.bool_)
    sx0, sy0, sx1, sy1 = x0[span], y0[span], x1[span], y1[span]
    yv = ys[:, None]
    hit = (sy0 > yv) != (sy1 > yv)
    dy = sy1 - sy0
    safe_dy = np.where(hit, dy, 1.0)
    xh = sx0 + (sx1 - sx0) * (yv - sy0) / safe_dy
    counts = np.count_nonzero(hit & (xh > xs[:, None]), axis=1)
    return np.asarray(counts & 1, dtype=np.bool_)


def _chord_crosses_edges(
    p0: tuple[float, float],
    p1: tuple[float, float],
    edges: G.Array,
    *,
    edge_dx: G.Array | None = None,
    edge_dy: G.Array | None = None,
    edge_bounds: tuple[G.Array, G.Array, G.Array, G.Array] | None = None,
) -> bool:
    """Whether the open interior of segment `(p0, p1)` properly crosses any boundary edge."""
    if not len(edges):
        return False
    ax, ay = p0
    bx, by = p1
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return True
    # Shrink chord slightly from endpoints so touching the boundary at p0/p1 is not flagged.
    pad = min(2.0 / length, 0.15)
    t_lo, t_hi = pad, 1.0 - pad
    if edge_bounds is not None:
        emin_x, emax_x, emin_y, emax_y = edge_bounds
        cmin_x, cmax_x = (ax, bx) if ax <= bx else (bx, ax)
        cmin_y, cmax_y = (ay, by) if ay <= by else (by, ay)
        near = (emax_x >= cmin_x) & (emin_x <= cmax_x) & (emax_y >= cmin_y) & (emin_y <= cmax_y)
        if not near.any():
            return False
        cx, cy = edges[near, 0], edges[near, 1]
        ex = (edges[near, 2] - cx) if edge_dx is None else edge_dx[near]
        ey = (edges[near, 3] - cy) if edge_dy is None else edge_dy[near]
    else:
        cx, cy = edges[:, 0], edges[:, 1]
        ex = (edges[:, 2] - cx) if edge_dx is None else edge_dx
        ey = (edges[:, 3] - cy) if edge_dy is None else edge_dy
    denom = dx * ey - dy * ex
    valid = np.abs(denom) > 1e-9
    if not valid.any():
        return False
    qpx = cx[valid] - ax
    qpy = cy[valid] - ay
    d_v = denom[valid]
    t = (qpx * ey[valid] - qpy * ex[valid]) / d_v
    u = (qpx * dy - qpy * dx) / d_v
    return bool(np.any((t > t_lo) & (t < t_hi) & (u > 1e-4) & (u < 1.0 - 1e-4)))


_CHORD_TS = np.linspace(0.1, 0.9, 9)


def _chord_inside_piece(
    p0: tuple[float, float],
    p1: tuple[float, float],
    edges: G.Array,
    samples: int = 9,
    *,
    edge_dx: G.Array | None = None,
    edge_dy: G.Array | None = None,
    edge_bounds: tuple[G.Array, G.Array, G.Array, G.Array] | None = None,
) -> bool:
    """Whether segment `(p0, p1)` stays strictly inside the piece's ink without crossing any edge."""
    # Cheap midpoint test rejects most exterior chords before testing all samples or edge crossings.
    if not _point_in_edges(0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]), edges):
        return False
    if _chord_crosses_edges(p0, p1, edges, edge_dx=edge_dx, edge_dy=edge_dy, edge_bounds=edge_bounds):
        return False
    ts = _CHORD_TS if samples == 9 else np.linspace(0.1, 0.9, samples)
    xs = p0[0] + (p1[0] - p0[0]) * ts
    ys = p0[1] + (p1[1] - p0[1]) * ts
    return bool(np.all(_points_in_edges(xs, ys, edges)))


def _arc_distance(a: float, b: float, perim: float) -> float:
    diff = abs(a - b) % perim
    return min(diff, perim - diff)


def _ray_hit_ring(
    origin: tuple[float, float],
    direction: tuple[float, float],
    pts: G.Array,
    cum: G.Array,
    perim: float,
    origin_arc: float,
    max_length: float,
    min_arc: float,
    *,
    ex: G.Array | None = None,
    ey: G.Array | None = None,
    seg_lens: G.Array | None = None,
) -> tuple[tuple[float, float], float] | None:
    """Nearest intersection of a ray from `origin` along `direction` with the closed ring `pts`."""
    ox, oy = origin
    dx, dy = direction
    if ex is None or ey is None:
        nxt = np.roll(pts, -1, axis=0)
        ex = nxt[:, 0] - pts[:, 0]
        ey = nxt[:, 1] - pts[:, 1]
    denom = dx * ey - dy * ex
    valid = np.abs(denom) > 1e-9
    if not valid.any():
        return None
    qpx = pts[valid, 0] - ox
    qpy = pts[valid, 1] - oy
    d_v = denom[valid]
    t = (qpx * ey[valid] - qpy * ex[valid]) / d_v
    u = (qpx * dy - qpy * dx) / d_v
    mask = (t >= MIN_NECK_LENGTH) & (t <= max_length) & (u >= 0.0) & (u <= 1.0)
    if not mask.any():
        return None
    idxs = np.nonzero(valid)[0][mask]
    ts = t[mask]
    us = u[mask]
    order = np.argsort(ts)
    for k in order:
        seg_idx = int(idxs[k])
        dist = float(ts[k])
        u_val = float(us[k])
        seg_len = float(np.hypot(ex[seg_idx], ey[seg_idx])) if seg_lens is None else float(seg_lens[seg_idx])
        hit_arc = float(cum[seg_idx]) + u_val * seg_len
        if _arc_distance(origin_arc, hit_arc, perim) < min_arc:
            continue
        return ((ox + dx * dist, oy + dy * dist), dist)
    return None


def candidate_necks(
    piece: G.Path,
    *,
    max_length: float = MAX_NECK_LENGTH,
    min_arc: float = MIN_ARC_SEPARATION,
) -> list[Neck]:
    """Find and rank candidate cutting chords inside `piece` from its concave notches."""
    rings = G.rings_of(piece)
    if not rings:
        return []
    edges = G.edges_from_rings(rings)
    if not len(edges):
        return []
    edge_index = _EdgeIndex(edges)

    # Pick outer ring(s): the ring with largest absolute area is the piece's outer boundary.
    ring_arrays = [_ring_array(r) for r in rings]
    areas = [abs(_signed_area(a)) for a in ring_arrays]
    outer_idx = int(np.argmax(areas))
    outer = ring_arrays[outer_idx]
    if _signed_area(outer) < 0:
        outer = outer[::-1].copy()
    cum, perim = _arc_lengths(outer)
    notches = find_notches(outer.tolist())
    if not notches:
        return []
    outer_nxt = np.roll(outer, -1, axis=0)
    outer_ex = outer_nxt[:, 0] - outer[:, 0]
    outer_ey = outer_nxt[:, 1] - outer[:, 1]
    outer_seg_lens = np.hypot(outer_ex, outer_ey)
    outer_xmin = np.minimum(outer[:, 0], outer_nxt[:, 0])
    outer_xmax = np.maximum(outer[:, 0], outer_nxt[:, 0])
    outer_ymin = np.minimum(outer[:, 1], outer_nxt[:, 1])
    outer_ymax = np.maximum(outer[:, 1], outer_nxt[:, 1])

    raw: list[Neck] = []
    # 1. Notch-to-notch pairs on the outer boundary.
    for i in range(len(notches)):
        ni = notches[i]
        for j in range(i + 1, len(notches)):
            nj = notches[j]
            if _arc_distance(ni.arc, nj.arc, perim) < min_arc:
                continue
            dx = nj.point[0] - ni.point[0]
            dy = nj.point[1] - ni.point[1]
            dist = math.hypot(dx, dy)
            if dist < MIN_NECK_LENGTH or dist > max_length:
                continue
            ux, uy = dx / dist, dy / dist
            align_i = ni.bisector[0] * ux + ni.bisector[1] * uy
            align_j = -(nj.bisector[0] * ux + nj.bisector[1] * uy)
            if align_i < 0.05 or align_j < 0.05:
                continue
            if not _chord_inside_index(ni.point, nj.point, edge_index):
                continue
            score = dist / (0.65 + 0.35 * 0.5 * (align_i + align_j))
            raw.append(Neck(ni.point, nj.point, dist, score))

    # 2. Single-notch to opposite-wall chords for T-junctions.
    fan_angles = tuple(
        (math.cos(math.radians(deg)), math.sin(math.radians(deg)), max(0.5, math.cos(math.radians(deg))))
        for deg in (0.0, -12.0, 12.0, -24.0, 24.0, -35.0, 35.0)
    )
    for ni in notches:
        if ni.turn < MIN_RAY_TURN:
            continue
        ox, oy = ni.point
        near = (
            (outer_xmax >= ox - max_length)
            & (outer_xmin <= ox + max_length)
            & (outer_ymax >= oy - max_length)
            & (outer_ymin <= oy + max_length)
        )
        if not near.any():
            continue
        near_pts = outer[near]
        near_ex = outer_ex[near]
        near_ey = outer_ey[near]
        near_lens = outer_seg_lens[near]
        near_cum = cum[near]
        bx, by = ni.bisector
        best_hit: Neck | None = None
        for c, s, cos_w in fan_angles:
            rx, ry = bx * c - by * s, bx * s + by * c
            hit = _ray_hit_ring(
                ni.point,
                (rx, ry),
                near_pts,
                near_cum,
                perim,
                ni.arc,
                max_length,
                min_arc,
                ex=near_ex,
                ey=near_ey,
                seg_lens=near_lens,
            )
            if hit is None:
                continue
            pt, dist = hit
            if not _chord_inside_index(ni.point, pt, edge_index):
                continue
            # Slight penalty vs true notch-to-notch pairs so double-notch necks rank first.
            score = (dist * 1.15) / cos_w
            if best_hit is None or score < best_hit.score:
                best_hit = Neck(ni.point, pt, dist, score)
        if best_hit is not None:
            raw.append(best_hit)

    raw.sort(key=lambda n: n.score)
    kept: list[Neck] = []
    for neck in raw:
        duplicate = False
        for other in kept:
            d_same = max(
                math.hypot(neck.p0[0] - other.p0[0], neck.p0[1] - other.p0[1]),
                math.hypot(neck.p1[0] - other.p1[0], neck.p1[1] - other.p1[1]),
            )
            d_flip = max(
                math.hypot(neck.p0[0] - other.p1[0], neck.p0[1] - other.p1[1]),
                math.hypot(neck.p1[0] - other.p0[0], neck.p1[1] - other.p0[1]),
            )
            if min(d_same, d_flip) < 18.0:
                duplicate = True
                break
        if not duplicate:
            kept.append(neck)
    return kept


def _quad_path(points: Sequence[tuple[float, float]]) -> G.Path:
    path = pathops.Path()
    pen = path.getPen()
    pen.moveTo(points[0])
    for pt in points[1:]:
        pen.lineTo(pt)
    pen.closePath()
    return path


def split_at_chord(
    piece: G.Path,
    p0: tuple[float, float],
    p1: tuple[float, float],
    *,
    min_part_area: float = G.EPS_AREA,
) -> list[G.Path] | None:
    """Split `piece` watertightly along segment `(p0, p1)` using `skia-pathops`.

    Returns `None` if the chord does not disconnect `piece` into at least two valid sub-pieces.
    """
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return None
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux

    ax, ay = p0[0] - SLIT_EXTEND * ux, p0[1] - SLIT_EXTEND * uy
    bx, by = p1[0] + SLIT_EXTEND * ux, p1[1] + SLIT_EXTEND * uy
    hw = SLIT_HALF_WIDTH
    slit = _quad_path(
        [
            (ax - hw * nx, ay - hw * ny),
            (bx - hw * nx, by - hw * ny),
            (bx + hw * nx, by + hw * ny),
            (ax + hw * nx, ay + hw * ny),
        ]
    )

    try:
        diff = pathops.op(piece, slit, pathops.PathOp.DIFFERENCE)
        diff.simplify()
        parts = [p for p in pieces_of(diff) if abs(p.area) >= min_part_area]
    except pathops.PathOpsError:
        return None
    if len(parts) < 2:
        return None

    # Reattach the two half-slivers to their respective sides so the split is watertight.
    try:
        sliver = pathops.op(piece, slit, pathops.PathOp.INTERSECTION)
        sliver.simplify()
    except pathops.PathOpsError:
        return sorted(parts, key=G.piece_order)

    if abs(sliver.area) > 1e-3:
        pos_strip = _quad_path([(ax, ay), (bx, by), (bx + hw * nx, by + hw * ny), (ax + hw * nx, ay + hw * ny)])
        neg_strip = _quad_path([(ax - hw * nx, ay - hw * ny), (bx - hw * nx, by - hw * ny), (bx, by), (ax, ay)])
        mx, my = 0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1])
        part_bounds = [p.bounds for p in parts]
        part_edges: list[G.Array | None] = [None] * len(parts)

        for sign, strip in ((1.0, pos_strip), (-1.0, neg_strip)):
            try:
                half = pathops.op(sliver, strip, pathops.PathOp.INTERSECTION)
                half.simplify()
            except pathops.PathOpsError:
                continue
            if abs(half.area) <= 1e-3:
                continue
            px = mx + sign * (hw + 0.6) * nx
            py = my + sign * (hw + 0.6) * ny
            owner: int | None = None
            for idx, b in enumerate(part_bounds):
                if b is None or px < b[0] or px > b[2] or py < b[1] or py > b[3]:
                    continue
                edges = part_edges[idx]
                if edges is None:
                    edges = G.edges_of(parts[idx])
                    part_edges[idx] = edges
                if _point_in_edges(px, py, edges):
                    owner = idx
                    break
            if owner is None:
                # Fallback: pick the part with largest bounding overlap with a nudged strip.
                nudged = _quad_path(
                    [
                        (ax + sign * hw * nx, ay + sign * hw * ny),
                        (bx + sign * hw * nx, by + sign * hw * ny),
                        (bx + sign * (hw + 1.0) * nx, by + sign * (hw + 1.0) * ny),
                        (ax + sign * (hw + 1.0) * nx, ay + sign * (hw + 1.0) * ny),
                    ]
                )
                overlaps = []
                for p in parts:
                    try:
                        ov = abs(pathops.op(p, nudged, pathops.PathOp.INTERSECTION).area)
                    except pathops.PathOpsError:
                        ov = 0.0
                    overlaps.append(ov)
                if max(overlaps) > 0:
                    owner = overlaps.index(max(overlaps))
            if owner is not None:
                try:
                    merged = G.union_of([parts[owner], half])
                    if abs(merged.area) >= abs(parts[owner].area):
                        parts[owner] = merged
                except pathops.PathOpsError:
                    pass

    # Verify watertight reconstruction: no filled counters, no lost ink, and no overlapping parts.
    orig_area = abs(piece.area)
    tol = max(0.015 * orig_area, G.EPS_AREA)
    sum_area = sum(abs(p.area) for p in parts)
    if abs(sum_area - orig_area) > tol:
        return None
    try:
        reconstructed = G.union_of(parts)
        if abs(abs(reconstructed.area) - orig_area) > tol:
            return None
        xor = pathops.op(reconstructed, piece, pathops.PathOp.XOR)
        xor.simplify()
        if abs(xor.area) > max(0.02 * orig_area, G.EPS_AREA):
            return None
    except pathops.PathOpsError:
        return None

    return sorted(parts, key=G.piece_order)


def subpiece_candidates(
    piece: G.Path,
    *,
    max_splits: int = 8,
    max_length: float = MAX_NECK_LENGTH,
) -> list[SubPieceSplit]:
    """Generate up to `max_splits` distinct watertight sub-piece splits of a fused `piece`."""
    necks = candidate_necks(piece, max_length=max_length)
    out: list[SubPieceSplit] = []
    seen_sigs: set[tuple[tuple[int, ...], ...]] = set()
    for neck in necks:
        parts = split_at_chord(piece, neck.p0, neck.p1)
        if parts is None:
            continue
        sig = tuple(tuple(int(round(v / 10.0)) for v in p.bounds) for p in parts)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        out.append(SubPieceSplit((neck.p0, neck.p1), parts))
        if len(out) >= max_splits:
            break
    return out


def split_at_chords(
    piece: G.Path,
    chords: Sequence[tuple[tuple[float, float], tuple[float, float]]],
    *,
    min_part_area: float = G.EPS_AREA,
) -> list[G.Path] | None:
    """Split `piece` watertightly along multiple simultaneous chords (e.g. two hole-to-outer
    bridges opening a fused counter loop)."""
    slits: list[G.Path] = []
    for p0, p1 in chords:
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        length = math.hypot(dx, dy)
        if length < 1e-6:
            return None
        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux
        ax, ay = p0[0] - SLIT_EXTEND * ux, p0[1] - SLIT_EXTEND * uy
        bx, by = p1[0] + SLIT_EXTEND * ux, p1[1] + SLIT_EXTEND * uy
        hw = SLIT_HALF_WIDTH
        slits.append(
            _quad_path(
                [
                    (ax - hw * nx, ay - hw * ny),
                    (bx - hw * nx, by - hw * ny),
                    (bx + hw * nx, by + hw * ny),
                    (ax + hw * nx, ay + hw * ny),
                ]
            )
        )
    if not slits:
        return None
    try:
        slit_union = G.union_of(slits)
        diff = pathops.op(piece, slit_union, pathops.PathOp.DIFFERENCE)
        diff.simplify()
        parts = [p for p in pieces_of(diff) if abs(p.area) >= min_part_area]
    except pathops.PathOpsError:
        return None
    if len(parts) < 2:
        return None

    # Reattach each chord's two half-slivers so the multi-chord split is watertight.
    part_bounds = [p.bounds for p in parts]
    part_edges: list[G.Array | None] = [None] * len(parts)
    for (p0, p1), slit in zip(chords, slits, strict=True):
        try:
            sliver = pathops.op(piece, slit, pathops.PathOp.INTERSECTION)
            sliver.simplify()
        except pathops.PathOpsError:
            continue
        if abs(sliver.area) <= 1e-3:
            continue
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        length = math.hypot(dx, dy)
        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux
        ax, ay = p0[0] - SLIT_EXTEND * ux, p0[1] - SLIT_EXTEND * uy
        bx, by = p1[0] + SLIT_EXTEND * ux, p1[1] + SLIT_EXTEND * uy
        hw = SLIT_HALF_WIDTH
        pos_strip = _quad_path([(ax, ay), (bx, by), (bx + hw * nx, by + hw * ny), (ax + hw * nx, ay + hw * ny)])
        neg_strip = _quad_path([(ax - hw * nx, ay - hw * ny), (bx - hw * nx, by - hw * ny), (bx, by), (ax, ay)])
        mx, my = 0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1])
        for sign, strip in ((1.0, pos_strip), (-1.0, neg_strip)):
            try:
                half = pathops.op(sliver, strip, pathops.PathOp.INTERSECTION)
                half.simplify()
            except pathops.PathOpsError:
                continue
            if abs(half.area) <= 1e-3:
                continue
            px, py = mx + sign * (hw + 0.6) * nx, my + sign * (hw + 0.6) * ny
            owner: int | None = None
            for idx, b in enumerate(part_bounds):
                if b is None or px < b[0] or px > b[2] or py < b[1] or py > b[3]:
                    continue
                edges = part_edges[idx]
                if edges is None:
                    edges = G.edges_of(parts[idx])
                    part_edges[idx] = edges
                if _point_in_edges(px, py, edges):
                    owner = idx
                    break
            if owner is not None:
                try:
                    merged = G.union_of([parts[owner], half])
                    if abs(merged.area) >= abs(parts[owner].area):
                        parts[owner] = merged
                        part_bounds[owner] = merged.bounds
                        part_edges[owner] = None
                except pathops.PathOpsError:
                    pass

    orig_area = abs(piece.area)
    tol = max(0.02 * orig_area, G.EPS_AREA)
    if abs(sum(abs(p.area) for p in parts) - orig_area) > tol:
        return None
    try:
        reconstructed = G.union_of(parts)
        xor = pathops.op(reconstructed, piece, pathops.PathOp.XOR)
        xor.simplify()
        if abs(xor.area) > max(0.025 * orig_area, G.EPS_AREA):
            return None
    except pathops.PathOpsError:
        return None
    return sorted(parts, key=G.piece_order)


def hole_bridge_candidates(
    piece: G.Path,
    *,
    max_splits: int = 6,
    max_length: float = 140.0,
) -> list[SubPieceSplit]:
    """Generate up to `max_splits` symmetric, outer-notch-anchored 2-chord splits connecting an
    inner hole ring to the outer boundary (separating static-font components fused across a wide
    counter loop such as Plangothic 巻, without slicing through asymmetric half-holes like 善/養)."""
    rings = G.rings_of(piece)
    if len(rings) < 2:
        return []
    edges = G.edges_from_rings(rings)
    if not len(edges):
        return []
    edge_index = _EdgeIndex(edges)
    arrs = [_ring_array(r) for r in rings]
    areas = [abs(_signed_area(a)) for a in arrs]
    outer_idx = int(np.argmax(areas))
    outer = arrs[outer_idx]
    notches = find_notches(outer.tolist())
    if len(notches) < 2:
        return []
    notch_pts = np.array([n.point for n in notches], dtype=np.float64)
    notch_bis = np.array([n.bisector for n in notches], dtype=np.float64)
    orig_area = abs(piece.area)

    scored: list[tuple[float, SubPieceSplit]] = []
    seen_sigs: set[tuple[tuple[int, ...], ...]] = set()
    for hi, hring in enumerate(arrs):
        if hi == outer_idx or len(hring) < 4:
            continue
        h_step = max(1, len(hring) // 48)
        h_pts = hring[::h_step]
        chords: list[tuple[float, tuple[float, float], tuple[float, float]]] = []
        for ni in range(len(notches)):
            np_pt = notch_pts[ni]
            nb = notch_bis[ni]
            dists = np.hypot(h_pts[:, 0] - np_pt[0], h_pts[:, 1] - np_pt[1])
            j = int(np.argmin(dists))
            dist = float(dists[j])
            if not (MIN_NECK_LENGTH <= dist <= max_length):
                continue
            dx = float(h_pts[j, 0] - np_pt[0])
            dy = float(h_pts[j, 1] - np_pt[1])
            align = (dx * float(nb[0]) + dy * float(nb[1])) / dist
            if align < 0.25:
                continue
            p0 = (float(np_pt[0]), float(np_pt[1]))
            p1 = (float(h_pts[j, 0]), float(h_pts[j, 1]))
            if _chord_inside_index(p0, p1, edge_index):
                chords.append((dist / (0.6 + 0.4 * align), p0, p1))
        chords.sort(key=lambda item: item[0])
        kept: list[tuple[float, tuple[float, float], tuple[float, float]]] = []
        for sc, p0, p1 in chords:
            if all(math.hypot(p1[0] - k[2][0], p1[1] - k[2][1]) > 50.0 for k in kept):
                kept.append((sc, p0, p1))
            if len(kept) >= 6:
                break
        for a in range(len(kept)):
            for b in range(a + 1, len(kept)):
                _, a0, a1 = kept[a]
                _, b0, b1 = kept[b]
                # Require a wide, roughly collinear pair (horizontal or vertical band) so asymmetric
                # half-holes (善) and diagonal stroke-chopping pairs (養) are rejected.
                amx, amy = 0.5 * (a0[0] + a1[0]), 0.5 * (a0[1] + a1[1])
                bmx, bmy = 0.5 * (b0[0] + b1[0]), 0.5 * (b0[1] + b1[1])
                horiz_pair = abs(a1[0] - b1[0]) >= 220.0 and abs(amy - bmy) <= 40.0
                vert_pair = abs(a1[1] - b1[1]) >= 220.0 and abs(amx - bmx) <= 40.0
                if not (horiz_pair or vert_pair):
                    continue
                parts = split_at_chords(piece, [(a0, a1), (b0, b1)])
                if parts is None or min(abs(p.area) for p in parts) < 0.04 * orig_area:
                    continue
                sig = tuple(tuple(int(round(v / 10.0)) for v in p.bounds) for p in parts)
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                scored.append((kept[a][0] + kept[b][0], SubPieceSplit((a0, a1), parts)))
    scored.sort(key=lambda item: item[0])
    return [split for _, split in scored[:max_splits]]


def path_to_contours(path: G.Path) -> list[Contour]:
    """Serialize a `pathops.Path` on the 1000-unit em to Schema 2.0 `[commands, points]` contours
    quantized in hundredths of a unit (`Q = 100`)."""
    pen = RecordingPen()
    path.draw(pen)
    return commands(pen.value, float(Q))


def contours_to_path(contours: Sequence[Sequence[object]]) -> G.Path:
    """Reconstruct a `pathops.Path` on the 1000-unit em from Schema 2.0 `[commands, points]`."""
    import re

    path = pathops.Path()
    pen = path.getPen()
    token_re = re.compile(r"M|L|C|Q([1-9][0-9]*)(\*?)")
    scale = 1.0 / Q
    for contour in contours:
        cmd_str = str(contour[0])
        raw_pts = contour[1]
        assert isinstance(raw_pts, Sequence)
        pts = [(float(raw_pts[i]) * scale, float(raw_pts[i + 1]) * scale) for i in range(0, len(raw_pts), 2)]
        cursor = 0
        for match in token_re.finditer(cmd_str):
            tok = match.group(0)
            if tok == "M":
                pen.moveTo(pts[cursor])
                cursor += 1
            elif tok == "L":
                pen.lineTo(pts[cursor])
                cursor += 1
            elif tok == "C":
                pen.curveTo(pts[cursor], pts[cursor + 1], pts[cursor + 2])
                cursor += 3
            else:
                count = int(match.group(1))
                off_only = match.group(2) == "*"
                group = pts[cursor : cursor + count]
                cursor += count
                if off_only:
                    pen.qCurveTo(*group, None)
                else:
                    pen.qCurveTo(*group)
        pen.closePath()
    path.simplify()
    return path
