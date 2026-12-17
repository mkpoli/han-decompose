"""Clean-room overlapping stroke reconstruction from fused glyph outlines.

Inspired by the geometric concepts in Berio et al. (2022), "StrokeStyles:
Stroke-Based Segmentation and Stylization of Fonts" (ACM TOG), without using
any GPL code or CGAL dependencies.

The medial axis supplies branch directions and stroke labels. Polygonizing the
outline with notch cuts retains the original ink edges. At T and Y junctions
a tangent-matched seam restores the host while the stem projects into it.
At crossings each through stroke bridges its opposite cut edges.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.optimize import linear_sum_assignment
from scipy.spatial import cKDTree
from shapely import contains_xy
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import polygonize, split, unary_union
from skimage.measure import find_contours
from skimage.morphology import medial_axis

_find_contours: Any = find_contours
_medial_axis: Any = medial_axis

JunctionKind = Literal["X", "T", "L", "Y", "multi"]


@dataclass
class Branch:
    """One degree-2 chain of the medial-axis skeleton between endpoints/junctions."""

    id: int
    coords: np.ndarray  # (N, 2) pixel (row, col)
    radii: np.ndarray  # (N,) EDT radius in pixels
    start_junction: int = -1
    end_junction: int = -1
    piece_id: int = 0

    @property
    def length(self) -> float:
        if len(self.coords) < 2:
            return 0.0
        return float(np.hypot(*np.diff(self.coords, axis=0).T).sum())

    def endpoint(self, end: int) -> np.ndarray:
        return np.asarray(self.coords[0] if end == 0 else self.coords[-1])

    def approach(self, end: int, span: int) -> tuple[np.ndarray, np.ndarray, float]:
        """Sample position, inward tangent and radius outside the junction flare."""
        points = self.coords if end == 0 else self.coords[::-1]
        radii = self.radii if end == 0 else self.radii[::-1]
        # Skip the first third of the window where the medial axis bends
        # toward the center of a widened junction.
        start = min(span // 3, len(points) // 3)
        delta = points[start] - points[min(span, len(points) - 1)]
        unit = delta / max(np.linalg.norm(delta), 1e-9)
        return points[start], unit, float(np.median(radii[start:span]))

    def end_radius(self, end: int, span: int = 6) -> float:
        if len(self.radii) == 0:
            return 1.0
        k = min(span, len(self.radii))
        vals = self.radii[:k] if end == 0 else self.radii[-k:]
        return float(np.median(vals))


@dataclass
class Junction:
    """A junction cluster where >=2 skeleton branches meet."""

    id: int
    center: np.ndarray  # (row, col)
    radius: float  # local EDT radius in pixels
    incidences: list[tuple[int, int]] = field(default_factory=list)
    kind: JunctionKind = "multi"
    continuations: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class ReconstructedStroke:
    """One reconstructed stroke with its overlapping polygon and medial spine."""

    index: int
    polygon: BaseGeometry
    spine: np.ndarray  # (N, 2) glyph coordinates (x, y)
    widths: np.ndarray  # (N,) full stroke width in glyph units
    branch_ids: list[int] = field(default_factory=list)


@dataclass
class ExtractionResult:
    """Full output of overlapping stroke reconstruction."""

    strokes: list[ReconstructedStroke]
    junctions: list[Junction]
    branches: list[Branch]
    union_fidelity: float
    overlap_ratio: float
    spill_ratio: float


# ------------------------------------------------------------ raster & geometry


def rasterise_polygon(
    ink: BaseGeometry,
    box: tuple[float, float, float, float],
    scale: float,
    pad: int = 4,
) -> tuple[np.ndarray, int]:
    """Rasterise a Shapely Polygon/MultiPolygon into a boolean mask with padding."""
    minx, miny, maxx, maxy = box
    width = max(1, int(math.ceil((maxx - minx) * scale))) + 2 * pad
    height = max(1, int(math.ceil((maxy - miny) * scale))) + 2 * pad

    def to_px(coords: np.ndarray) -> list[tuple[float, float]]:
        xs = (coords[:, 0] - minx) * scale + pad
        ys = (maxy - coords[:, 1]) * scale + pad
        return list(zip(xs.tolist(), ys.tolist(), strict=False))

    polys = [ink] if ink.geom_type == "Polygon" else list(getattr(ink, "geoms", []))
    mask = np.zeros((height, width), dtype=bool)
    for poly in polys:
        if poly.geom_type != "Polygon" or poly.is_empty:
            continue
        comp = Image.new("L", (width, height), 0)
        cdraw = ImageDraw.Draw(comp)
        cdraw.polygon(to_px(np.asarray(poly.exterior.coords)), fill=1)
        for hole in poly.interiors:
            cdraw.polygon(to_px(np.asarray(hole.coords)), fill=0)
        mask |= np.asarray(comp, dtype=bool)
    return mask, pad


def px_to_glyph(
    rc: np.ndarray,
    box: tuple[float, float, float, float],
    scale: float,
    pad: int,
) -> np.ndarray:
    """Convert (row, col) pixel coordinates to (x, y) glyph coordinates."""
    if len(rc) == 0:
        return np.zeros((0, 2), dtype=float)
    minx, _, _, maxy = box
    x = (rc[:, 1] - pad) / scale + minx
    y = maxy - (rc[:, 0] - pad) / scale
    return np.column_stack([x, y])


def glyph_to_px(
    xy: np.ndarray,
    box: tuple[float, float, float, float],
    scale: float,
    pad: int,
) -> np.ndarray:
    """Convert (x, y) glyph coordinates to (row, col) pixel coordinates."""
    if len(xy) == 0:
        return np.zeros((0, 2), dtype=float)
    minx, _, _, maxy = box
    col = (xy[:, 0] - minx) * scale + pad
    row = (maxy - xy[:, 1]) * scale + pad
    return np.column_stack([row, col])


def mask_to_polygon(
    mask: np.ndarray,
    box: tuple[float, float, float, float],
    scale: float,
    pad: int,
) -> BaseGeometry:
    """Convert a boolean raster mask back into a valid Shapely geometry.

    Classifies outer vs hole rings by nesting depth (even depth = foreground,
    odd depth = hole) rather than sampling a single representative point, so
    annular rings around glyph counters are preserved accurately.
    """
    if not mask.any():
        return Polygon()
    padded = np.pad(mask.astype(np.uint8), 1, mode="constant", constant_values=0)
    contours = _find_contours(padded, 0.5)
    rings: list[Polygon] = []
    for contour in contours:
        if len(contour) < 4:
            continue
        rc = contour - 1.0
        xy = px_to_glyph(rc, box, scale, pad)
        poly = Polygon(xy)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty or poly.area <= 0.0:
            continue
        if poly.geom_type == "Polygon":
            rings.append(poly)
        else:
            for g in getattr(poly, "geoms", []):
                if g.geom_type == "Polygon" and g.area > 0.0:
                    rings.append(g)
    if not rings:
        return Polygon()
    rings.sort(key=lambda p: p.area, reverse=True)
    depths = [0] * len(rings)
    for i, ring in enumerate(rings):
        pt = ring.representative_point()
        depths[i] = sum(1 for j in range(i) if rings[j].contains(pt))
    shells: list[BaseGeometry] = []
    for i, shell in enumerate(rings):
        if depths[i] % 2 != 0:
            continue
        child_holes = [
            list(rings[j].exterior.coords)
            for j in range(i + 1, len(rings))
            if depths[j] == depths[i] + 1 and shell.contains(rings[j].representative_point())
        ]
        built = Polygon(shell.exterior.coords, child_holes)
        if not built.is_valid:
            built = built.buffer(0)
        if not built.is_empty:
            shells.append(built)
    if not shells:
        return Polygon()
    return unary_union(shells).buffer(0)


def _resample_polyline(
    pts: np.ndarray,
    step: float = 2.0,
) -> np.ndarray:
    """Densely resample a 2D polyline at arc-length intervals of `step`.

    Rows containing NaN act as explicit pen-up chain separators so multi-branch
    guides (e.g. a contour around a counter) never interpolate across gaps.
    """
    if len(pts) < 2:
        return pts[~np.isnan(pts[:, 0])] if len(pts) else pts
    bad = np.isnan(pts[:, 0]) | np.isnan(pts[:, 1])
    if np.any(bad):
        # Split on NaN separator rows and keep NaN markers between resampled runs.
        runs: list[np.ndarray] = []
        start = 0
        for idx in range(len(pts) + 1):
            if idx == len(pts) or bad[idx]:
                if idx > start:
                    runs.append(_resample_polyline(pts[start:idx], step=step))
                start = idx + 1
        if not runs:
            return np.zeros((0, 2), dtype=float)
        out: list[np.ndarray] = []
        for i, r in enumerate(runs):
            if i > 0:
                out.append(np.array([[np.nan, np.nan]]))
            out.append(r)
        return np.vstack(out)
    diffs = np.diff(pts, axis=0)
    seg_lens = np.hypot(diffs[:, 0], diffs[:, 1])
    total = float(seg_lens.sum())
    if total < 1e-6:
        return pts[:1]
    along = np.concatenate([[0.0], np.cumsum(seg_lens)])
    n_samples = max(2, int(math.ceil(total / step)) + 1)
    s = np.linspace(0.0, total, n_samples)
    return np.column_stack([np.interp(s, along, pts[:, 0]), np.interp(s, along, pts[:, 1])])


def _polyline_tangents(pts: np.ndarray) -> np.ndarray:
    """Compute unit tangent vectors at each non-NaN point of a 2D polyline."""
    n = len(pts)
    if n < 2:
        return np.zeros((n, 2), dtype=float)
    bad = np.isnan(pts[:, 0]) | np.isnan(pts[:, 1])
    if np.any(bad):
        out = np.zeros((n, 2), dtype=float)
        start = 0
        for idx in range(n + 1):
            if idx == n or bad[idx]:
                if idx > start:
                    out[start:idx] = _polyline_tangents(pts[start:idx])
                start = idx + 1
        return out
    grads = np.zeros_like(pts, dtype=float)
    grads[0] = pts[1] - pts[0]
    grads[-1] = pts[-1] - pts[-2]
    if n > 2:
        grads[1:-1] = pts[2:] - pts[:-2]
    norms = np.hypot(grads[:, 0], grads[:, 1])
    safe = np.where(norms > 1e-6, norms, 1.0)
    return grads / safe[:, None]


# ------------------------------------------- concavity detection & neck bridges


def _segments_strictly_cross(a0: np.ndarray, a1: np.ndarray, b0: np.ndarray, b1: np.ndarray) -> bool:
    """True iff segments (a0, a1) and (b0, b1) properly cross in their interiors."""
    # Shared endpoint is not a crossing.
    for pa in (a0, a1):
        for pb in (b0, b1):
            if math.hypot(pa[0] - pb[0], pa[1] - pb[1]) < 1e-3:
                return False

    def cross(o: np.ndarray, u: np.ndarray, v: np.ndarray) -> float:
        return float((u[0] - o[0]) * (v[1] - o[1]) - (u[1] - o[1]) * (v[0] - o[0]))

    d1 = cross(a0, a1, b0)
    d2 = cross(a0, a1, b1)
    d3 = cross(b0, b1, a0)
    d4 = cross(b0, b1, a1)
    return (d1 * d2 < -1e-6) and (d3 * d4 < -1e-6)


def _corners(ink: BaseGeometry) -> dict[tuple[float, float], np.ndarray]:
    """Collect inward turns and their unit edge rays, accounting for hole winding."""
    corners = {}
    polys = [ink] if ink.geom_type == "Polygon" else list(getattr(ink, "geoms", []))
    for poly in polys:
        if poly.geom_type != "Polygon" or poly.is_empty:
            continue
        for idx, ring in enumerate([poly.exterior, *poly.interiors]):
            coords = np.asarray(ring.coords)[:-1]
            if len(coords) < 4:
                continue
            edges = coords - np.roll(coords, 1, axis=0)
            angles = np.arctan2(edges[:, 1], edges[:, 0])
            turns = (np.roll(angles, -1) - angles + np.pi) % (2 * np.pi) - np.pi
            if ring.is_ccw == (idx == 0):
                turns = -turns
            for i in np.flatnonzero(turns > math.radians(15)):
                rays = np.array([-edges[i], edges[(i + 1) % len(edges)]])
                if np.all(np.linalg.norm(rays, axis=1) > 0):
                    corners[tuple(coords[i])] = rays / np.linalg.norm(rays, axis=1)[:, None]
    return corners


@dataclass
class _Neck:
    """A chord across the ink and the two outline rays at each endpoint."""

    a: np.ndarray
    b: np.ndarray
    flank_a: np.ndarray
    flank_b: np.ndarray
    side_a: np.ndarray
    side_b: np.ndarray
    smooth: bool

    def seam(self, ink: BaseGeometry) -> LineString:
        """Restore the hidden edge from its two tangents when they agree."""
        chord = LineString([self.a, self.b])
        if not self.smooth or self.flank_a @ self.flank_b < -1 + 1e-10:
            return chord
        handle = chord.length / 3
        t = np.linspace(0, 1, 13)[:, None]
        curve = LineString(
            (1 - t) ** 3 * self.a
            + 3 * t * (1 - t) ** 2 * (self.a - self.flank_a * handle)
            + 3 * t**2 * (1 - t) * (self.b - self.flank_b * handle)
            + t**3 * self.b
        )
        return curve if ink.covers(curve) else chord

    def extension(self, seam: LineString, depth: float) -> BaseGeometry:
        """Project the stem along its sides to a flat cap inside the host."""
        direction = -(self.side_a + self.side_b)
        norm = np.linalg.norm(direction)
        if norm < 1e-8 or depth <= 0:
            return Polygon()
        direction /= norm
        # At an acute junction the farther corner can already lie beyond
        # the nominal cap. Advance the cap so the sides never fold back.
        offset = (self.b - self.a) @ direction / 2
        reach = max(depth, abs(offset))
        return Polygon(
            [
                *seam.coords,
                self.b + direction * (reach - offset),
                self.a + direction * (reach + offset),
            ]
        ).buffer(0)


def _necks(ink: BaseGeometry, stroke_width: float) -> list[_Neck]:
    """Prefer short chords with parallel stem sides and a continuous host edge."""
    corners = _corners(ink)
    if len(corners) < 2:
        return []
    pts = np.asarray(list(corners))
    candidates = []
    # Oblique joins may span more than twice the median width.
    for i, j in sorted(cKDTree(pts).query_pairs(2.6 * stroke_width)):
        a, b = pts[i], pts[j]
        length = np.linalg.norm(b - a)
        if length < 1e-8 or not ink.contains(LineString([a, b])):
            continue
        d = (b - a) / length
        left, right = corners[tuple(a)], corners[tuple(b)]
        u, s = left[np.argsort(left @ d)]
        v, t = right[np.argsort(-right @ d)]
        smooth = min(-u @ d, v @ d) > 0.94 and -u @ v > 0.9
        priority = 0.8 * length if smooth and s @ t > 0.7 else length
        candidates.append((priority, i, j, _Neck(a, b, u, v, s, t, smooth)))

    # Reserve short edges before testing diagonals. A two-edge path already
    # closes a corner, so its hypotenuse would cut off an extra triangular tab.
    adj: dict[int, set[int]] = {}
    accepted: list[_Neck] = []
    for _, i, j, neck in sorted(candidates, key=lambda item: item[0]):
        if adj.get(i, set()) & adj.get(j, set()):
            continue
        if any(_segments_strictly_cross(neck.a, neck.b, n.a, n.b) for n in accepted):
            continue
        adj.setdefault(i, set()).add(j)
        adj.setdefault(j, set()).add(i)
        accepted.append(neck)

    # Opposing rays usually run along the spine between two separate joins.
    return [n for n in accepted if n.side_a @ n.side_b >= 0 or np.linalg.norm(n.b - n.a) <= 0.8 * stroke_width]


def find_notch_cuts(ink: BaseGeometry, stroke_width: float) -> list[tuple[np.ndarray, np.ndarray]]:
    """Return the endpoints of the non-crossing neck cuts in glyph coordinates."""
    return [(n.a, n.b) for n in _necks(ink, stroke_width)]


# --------------------------------------------------- skeleton graph extraction


def _trace_chain(
    start: tuple[int, int],
    pixels: set[tuple[int, int]],
    visited: set[tuple[int, int]],
) -> list[tuple[int, int]]:
    chain = [start]
    visited.add(start)
    curr = start
    while True:
        r, c = curr
        nexts = [
            (r + dr, c + dc)
            for dr in (-1, 0, 1)
            for dc in (-1, 0, 1)
            if (dr != 0 or dc != 0) and (r + dr, c + dc) in pixels and (r + dr, c + dc) not in visited
        ]
        if not nexts:
            break
        nexts.sort(key=lambda p: abs(p[0] - r) + abs(p[1] - c))
        curr = nexts[0]
        visited.add(curr)
        chain.append(curr)
    return chain


def extract_skeleton_graph(
    mask: np.ndarray,
    edt: np.ndarray,
    prune_spur_ratio: float = 1.35,
    *,
    skeleton: np.ndarray | None = None,
) -> tuple[list[Branch], list[Junction]]:
    """Extract medial-axis branches and junctions, merging split-T crossings."""
    if skeleton is None:
        skeleton = _medial_axis(mask, rng=0)
    if not skeleton.any():
        return [], []

    kernel = np.ones((3, 3), dtype=np.uint8)
    deg = ndimage.convolve(skeleton.astype(np.uint8), kernel, mode="constant") - skeleton.astype(np.uint8)
    junc_mask = skeleton & (deg >= 3)
    junc_zone = ndimage.binary_dilation(junc_mask, kernel) & skeleton

    junc_labels, n_junc = ndimage.label(junc_zone, structure=kernel)
    junctions: list[Junction] = []
    for jid in range(1, n_junc + 1):
        rr, cc = np.nonzero(junc_labels == jid)
        junctions.append(
            Junction(
                id=jid - 1,
                center=np.array([float(rr.mean()), float(cc.mean())]),
                radius=float(np.max(edt[rr, cc])),
            )
        )

    branch_mask = skeleton & ~junc_zone
    br_labels, n_br = ndimage.label(branch_mask, structure=kernel)
    piece_labels, _ = ndimage.label(mask, structure=kernel)

    branches: list[Branch] = []
    for bid in range(1, n_br + 1):
        rr, cc = np.nonzero(br_labels == bid)
        if len(rr) < 2:
            continue
        px_set = set(zip(rr.tolist(), cc.tolist(), strict=False))
        ends = [
            (r, c)
            for r, c in px_set
            if sum(1 for dr in (-1, 0, 1) for dc in (-1, 0, 1) if (dr != 0 or dc != 0) and (r + dr, c + dc) in px_set)
            <= 1
        ]
        start_px = ends[0] if ends else (int(rr[0]), int(cc[0]))
        ordered = _trace_chain(start_px, px_set, set())
        coords = np.asarray(ordered, dtype=float)
        radii = edt[coords[:, 0].astype(int), coords[:, 1].astype(int)]

        pid = int(piece_labels[int(coords[0, 0]), int(coords[0, 1])])

        def touching_junction(pt: np.ndarray, piece_id: int = pid) -> int:
            r0, c0 = int(pt[0]), int(pt[1])
            best_j = -1
            for dr in (-2, -1, 0, 1, 2):
                for dc in (-2, -1, 0, 1, 2):
                    nr, nc = r0 + dr, c0 + dc
                    if 0 <= nr < junc_labels.shape[0] and 0 <= nc < junc_labels.shape[1]:
                        if int(piece_labels[nr, nc]) != piece_id:
                            continue
                        jl = int(junc_labels[nr, nc])
                        if jl > 0:
                            best_j = jl - 1
                            if abs(dr) <= 1 and abs(dc) <= 1:
                                return best_j
            return best_j

        sj = touching_junction(coords[0])
        ej = touching_junction(coords[-1])
        branches.append(
            Branch(
                id=len(branches),
                coords=coords,
                radii=radii,
                start_junction=sj,
                end_junction=ej,
                piece_id=pid,
            )
        )

    # Merge split-T crossings (e.g. thin horizontal crossing a thick Serif vertical).
    j_parent = list(range(len(junctions)))

    def j_find(x: int) -> int:
        while j_parent[x] != x:
            j_parent[x] = j_parent[j_parent[x]]
            x = j_parent[x]
        return x

    merged_internal: set[int] = set()
    for idx, br in enumerate(branches):
        if br.start_junction != -1 and br.end_junction != -1 and br.start_junction != br.end_junction:
            j1, j2 = junctions[br.start_junction], junctions[br.end_junction]
            if br.length < 1.25 * max(j1.radius, j2.radius, 2.0):
                r1, r2 = j_find(br.start_junction), j_find(br.end_junction)
                if r1 != r2:
                    j_parent[r2] = r1
                merged_internal.add(idx)

    root_to_new: dict[int, int] = {}
    new_junctions: list[Junction] = []
    for old_id, junc in enumerate(junctions):
        root = j_find(old_id)
        if root not in root_to_new:
            root_to_new[root] = len(new_junctions)
            new_junctions.append(Junction(id=len(new_junctions), center=junc.center.copy(), radius=junc.radius))
        else:
            nj = new_junctions[root_to_new[root]]
            nj.center = 0.5 * (nj.center + junc.center)
            nj.radius = max(nj.radius, junc.radius)

    remapped: list[Branch] = []
    for idx, br in enumerate(branches):
        if idx in merged_internal:
            continue
        if br.start_junction != -1:
            br.start_junction = root_to_new[j_find(br.start_junction)]
        if br.end_junction != -1:
            br.end_junction = root_to_new[j_find(br.end_junction)]
        if br.start_junction != -1 and br.start_junction == br.end_junction:
            continue
        remapped.append(br)
    junctions = new_junctions

    # Precompute max sibling branch length at each junction for serif-spur pruning.
    max_len_at_junc: dict[int, float] = {}
    for br in remapped:
        blen = br.length
        if br.start_junction != -1:
            max_len_at_junc[br.start_junction] = max(max_len_at_junc.get(br.start_junction, 0.0), blen)
        if br.end_junction != -1:
            max_len_at_junc[br.end_junction] = max(max_len_at_junc.get(br.end_junction, 0.0), blen)

    kept: list[Branch] = []
    for br in remapped:
        is_terminal = (br.start_junction == -1) != (br.end_junction == -1)
        if is_terminal:
            jid = br.start_junction if br.start_junction != -1 else br.end_junction
            jrad = max(junctions[jid].radius, 2.0)
            blen = br.length
            if blen < prune_spur_ratio * jrad:
                continue
            # Prune Mincho triangular terminal serifs (ウロコ): short rapidly-tapering
            # spurs at the end of a much longer stroke.
            free_end = 1 if br.start_junction != -1 else 0
            tip_rad = float(br.radii[0] if free_end == 0 else br.radii[-1])
            if blen < 2.8 * jrad and tip_rad < 0.35 * jrad and blen < 0.25 * max_len_at_junc.get(jid, 0.0):
                continue
        kept.append(br)

    for idx, br in enumerate(kept):
        br.id = idx
        if br.start_junction != -1:
            junctions[br.start_junction].incidences.append((idx, 0))
        if br.end_junction != -1:
            junctions[br.end_junction].incidences.append((idx, 1))

    return kept, junctions


# -------------------------------------------- junction classification & pairing


def _continuation_score(
    b1: Branch, e1: int, b2: Branch, e2: int, jrad: float, center: np.ndarray | None = None
) -> float:
    # Near a crossing the medial axis veers towards the widest part of the
    # junction. Sample over a full diameter to recover the incoming direction.
    span = max(8, round(2 * jrad))

    a, t1, radius_a = b1.approach(e1, span)
    b, t2, radius_b = b2.approach(e2, span)
    cos_straight = float(-np.dot(t1, t2))
    if cos_straight < math.cos(math.radians(55.0)):
        return 0.0
    ang_score = max(0.0, (cos_straight - 0.5) / 0.5)

    if center is not None:
        # In crowded crossings even unrelated arms meet at the same medial
        # pixel. Compare their extrapolated axes at the junction instead.
        # Opposite tangents give opposite signs to the same lateral offset.
        normal_a = np.array([-t1[1], t1[0]])
        normal_b = np.array([-t2[1], t2[0]])
        miss = abs((a - center) @ normal_a + (b - center) @ normal_b)
        if miss > min(radius_a, radius_b):
            return 0.0
        offset_score = math.exp(-0.5 * (miss / min(radius_a, radius_b)) ** 2)
    else:
        chord = b2.endpoint(e2) - b1.endpoint(e1)
        axis = (t1 - t2) / np.linalg.norm(t1 - t2)
        perp = abs(chord[0] * axis[1] - chord[1] * axis[0])
        offset_score = math.exp(-0.5 * (perp / max(jrad, 2.0)) ** 2)

    r1, r2 = b1.end_radius(e1), b2.end_radius(e2)
    width_ratio = min(r1, r2) / max(r1, r2, 1e-6)
    return float(0.50 * ang_score + 0.30 * offset_score + 0.20 * width_ratio)


def classify_junctions(
    branches: list[Branch],
    junctions: list[Junction],
    continuation_thresh: float = 0.48,
) -> None:
    for junc in junctions:
        inc = junc.incidences
        k = len(inc)
        junc.continuations = []
        if k < 2:
            junc.kind = "multi"
            continue
        scored: list[tuple[float, int, int]] = []
        for a in range(k):
            for b in range(a + 1, k):
                ba, ea = inc[a]
                bb, eb = inc[b]
                if ba == bb:
                    continue
                s = _continuation_score(
                    branches[ba], ea, branches[bb], eb, junc.radius, junc.center if k >= 4 else None
                )
                if s >= continuation_thresh:
                    scored.append((s, a, b))
        scored.sort(reverse=True)
        used: set[int] = set()
        for _, a, b in scored:
            if a in used or b in used:
                continue
            junc.continuations.append((a, b))
            used.add(a)
            used.add(b)
        n_cont = len(junc.continuations)
        if k == 2:
            junc.kind = "T" if n_cont == 1 else "L"
        elif k == 3:
            junc.kind = "T" if n_cont == 1 else "Y"
        elif n_cont >= 2:
            junc.kind = "X"
        elif n_cont == 1:
            junc.kind = "T"
        else:
            junc.kind = "multi"


# ----------------------------------------- overlapping stroke area synthesis


def _split_elbows(
    face: Polygon, coords: np.ndarray, owners: np.ndarray, totals: np.ndarray, width: float, depth: float
) -> list[tuple[int, BaseGeometry]]:
    """Continue an inner edge to the opposite outline at an unpaired elbow."""
    votes = np.bincount(owners, minlength=len(totals))
    present = np.flatnonzero(votes >= np.maximum(1, 0.3 * totals))
    if len(present) <= 1:
        return [(int(present[0]) if len(present) else int(votes.argmax()), face)]
    best_gain = 0
    best = None
    # Keep the cut that most increases correctly assigned pixel votes.
    for a, rays in _corners(face).items():
        for along, across in [rays, rays[::-1]]:
            ray = LineString([a, a - along * 3 * width])
            clipped = ray.intersection(face)
            for segment in getattr(clipped, "geoms", [clipped]):
                if segment.geom_type != "LineString" or not segment.length or segment.distance(Point(a)) > 1e-6:
                    continue
                # Extend slightly beyond the boundary so split nodes the outer edge.
                line = LineString([a, a - along * (segment.length + width * 1e-5)])
                pair = list(split(face, line).geoms)
                if len(pair) != 2:
                    continue
                left = contains_xy(pair[0], *coords.T)
                sub = np.bincount(owners[left], minlength=len(totals))
                gain = sub.max() + (votes - sub).max() - votes.max()
                if gain > best_gain:
                    best_gain = gain
                    best = pair, left, across
    if best is None:
        return [(int(votes.argmax()), face)]
    pair, left, across = best
    # Take the shared edge from the split itself. Re-intersecting the ray can
    # shift its far endpoint by a fraction of a unit and disconnect the cap.
    seam = pair[0].boundary.intersection(pair[1].boundary)
    pieces = []
    for region, mask in zip(pair, [left, ~left], strict=True):
        pieces.extend(_split_elbows(region, coords[mask], owners[mask], totals, width, depth))
    if seam.geom_type != "LineString" or seam.is_empty or depth <= 0:
        return pieces
    a, b = np.asarray(seam.coords)[[0, -1]]
    ext = Polygon([a, b, b - across * depth, a - across * depth]).intersection(face)
    return [(idx, p.union(ext) if p.intersection(seam).length > 0.9 * seam.length else p) for idx, p in pieces]


def _vector_parts(
    ink: BaseGeometry, coords: np.ndarray, owners: np.ndarray, count: int, width: float, depth: float
) -> list[list[BaseGeometry]]:
    """Partition the original vector outline. Raster samples vote only on ownership."""
    necks = _necks(ink, width)
    lines = [neck.seam(ink) for neck in necks]
    extensions = [neck.extension(line, depth) for neck, line in zip(necks, lines, strict=True)]

    parts: list[list[BaseGeometry]] = [[] for _ in range(count)]
    cores = []
    sides: list[list[tuple[int, BaseGeometry]]] = [[] for _ in lines]
    totals = np.bincount(owners, minlength=count)
    for face in polygonize(unary_union([ink.boundary, *lines])):
        if not ink.contains(face.representative_point()):
            continue
        if face.boundary.intersection(ink.boundary).length < 1e-7:
            cores.append(face)
            continue
        inside = contains_xy(face, *coords.T)
        if inside.any():
            pieces = _split_elbows(face, coords[inside], owners[inside], totals, width, depth)
        else:
            c = face.centroid
            nearest = np.argmin(np.linalg.norm(coords - [c.x, c.y], axis=1))
            pieces = [(owners[nearest], face)]
        for idx, part in pieces:
            parts[idx].append(part)
        for k, line in enumerate(lines):
            if face.intersection(line).length > line.length * 0.9:
                sides[k].append(max(pieces, key=lambda item: item[1].intersection(line).length))

    # Only the ending stroke receives the part of its cap inside the other face.
    for adj, ext in zip(sides, extensions, strict=True):
        if len(adj) == 2:
            (i, f), (j, g) = adj
            if i == j:
                continue
            ef, eg = ext.intersection(f), ext.intersection(g)
            if ef.area > eg.area:
                parts[j].append(ef)
            else:
                parts[i].append(eg)

    # A crossing has an interior face bounded entirely by cuts. Connect
    # through strokes between their two sections, preserving the full crossing
    # for each. Confine terminating arms to their own projected caps.
    merged = unary_union(cores)
    for core in getattr(merged, "geoms", [merged]):
        joins: dict[int, list[int]] = {}
        for k, (line, adj) in enumerate(zip(lines, sides, strict=True)):
            if len(adj) == 1 and core.intersection(line).length > 0.9 * line.length:
                joins.setdefault(adj[0][0], []).append(k)
        filled = []
        for idx, edges in joins.items():
            if len(edges) > 1:
                patch = unary_union([lines[k] for k in edges]).convex_hull
            else:
                patch = extensions[edges[0]]
            patch = patch.intersection(core)
            filled.append(patch)
            parts[idx].append(patch)
        leftover = core.difference(unary_union(filled))
        if leftover.area > 0:
            # Assign uncovered corners to the stroke with the longest common edge.
            for fragment in getattr(leftover, "geoms", [leftover]):
                if fragment.area > 0:
                    winner = max(range(count), key=lambda i: sum(p.intersection(fragment).length for p in parts[i]))
                    parts[winner].append(fragment)
    return parts


# ----------------------------------------- public entry points (guided & free)


def extract_strokes_unguided(
    ink: BaseGeometry,
    raster_size: int = 384,
    join_elbows: bool = False,
    overlap_depth_factor: float = 0.52,
) -> ExtractionResult:
    """Template-free overlapping stroke reconstruction from a glyph silhouette."""
    ink = ink.buffer(0)
    if ink.is_empty or ink.area <= 0:
        return ExtractionResult([], [], [], 0.0, 0.0, 0.0)

    box = ink.bounds
    span = max(box[2] - box[0], box[3] - box[1], 1e-3)
    scale = raster_size / span
    mask, pad = rasterise_polygon(ink, box, scale)
    edt = ndimage.distance_transform_edt(mask)
    skel_all = _medial_axis(mask, rng=0)
    stroke_width = float(2.0 * np.median(edt[skel_all]) / scale) if skel_all.any() else 60.0

    branches, junctions = extract_skeleton_graph(mask, edt, skeleton=skel_all)
    # Preserve disconnected ink components (e.g., isolated dots) whose short skeleton was pruned.
    comp_labels, n_comps = ndimage.label(mask)
    if n_comps > 1:
        covered_comps: set[int] = set()
        for br in branches:
            if len(br.coords):
                r0 = int(np.clip(round(float(br.coords[0, 0])), 0, mask.shape[0] - 1))
                c0 = int(np.clip(round(float(br.coords[0, 1])), 0, mask.shape[1] - 1))
                lbl = int(comp_labels[r0, c0])
                if lbl > 0:
                    covered_comps.add(lbl)
        next_piece = (max((b.piece_id for b in branches), default=-1) + 1)
        for comp_id in range(1, n_comps + 1):
            if comp_id in covered_comps:
                continue
            ys, xs = np.nonzero(comp_labels == comp_id)
            if len(ys) < 9:
                continue
            # Use the component's skeleton pixels if any, else its centroid.
            s_mask = skel_all & (comp_labels == comp_id)
            sy, sx = np.nonzero(s_mask)
            if len(sy) >= 2:
                pts = np.column_stack([sy.astype(np.float64), sx.astype(np.float64)])
                rads = edt[sy, sx].astype(np.float64)
            else:
                cy, cx = float(ys.mean()), float(xs.mean())
                rad = float(edt[int(round(cy)), int(round(cx))])
                pts = np.array([[cy, cx], [cy + 0.5, cx + 0.5]], dtype=np.float64)
                rads = np.array([rad, rad], dtype=np.float64)
            branches.append(
                Branch(
                    id=len(branches),
                    coords=pts,
                    radii=rads,
                    piece_id=next_piece,
                )
            )
            next_piece += 1
    if not branches:
        c = ink.centroid
        return ExtractionResult(
            strokes=[
                ReconstructedStroke(
                    index=0,
                    polygon=ink,
                    spine=np.array([[c.x, c.y]]),
                    widths=np.array([stroke_width]),
                )
            ],
            junctions=[],
            branches=[],
            union_fidelity=1.0,
            overlap_ratio=0.0,
            spill_ratio=0.0,
        )

    classify_junctions(branches, junctions)

    parent = list(range(len(branches)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for junc in junctions:
        for a, b in junc.continuations:
            union(junc.incidences[a][0], junc.incidences[b][0])

    # Measure the whole continuation before deciding whether an end is a hook.
    lengths = np.zeros(len(branches))
    for br in branches:
        lengths[find(br.id)] += br.length
    lengths = lengths[[find(br.id) for br in branches]]
    corners = glyph_to_px(np.asarray(list(_corners(ink))), box, scale, pad)
    for junc in junctions:
        if junc.kind != "L":
            continue
        # A short terminal taper at the end of a long stroke belongs to its
        # parent even if the serif or hook makes an abrupt turn.
        tip, body = sorted((branches[i] for i, _ in junc.incidences), key=lambda arm: lengths[arm.id])
        opposite = tip.end_junction if tip.start_junction == junc.id else tip.start_junction
        terminal = opposite == -1 or len(junctions[opposite].incidences) <= 1
        # A pruned third arm can make a T look like a hook. Its two inner
        # corners still bracket the neck, even on a short overhang.
        nearby = np.linalg.norm(corners - junc.center, axis=1) < 2 * junc.radius
        hook = terminal and lengths[tip.id] < min(4 * junc.radius, 0.5 * lengths[body.id]) and nearby.sum() < 2
        if join_elbows or hook:
            union(junc.incidences[0][0], junc.incidences[1][0])

    groups: dict[int, list[Branch]] = {}
    for br in branches:
        groups.setdefault(find(br.id), []).append(br)

    return _assemble_overlapping_strokes(
        ink=ink,
        mask=mask,
        stroke_width=stroke_width,
        box=box,
        scale=scale,
        pad=pad,
        branches=branches,
        junctions=junctions,
        stroke_groups=list(groups.values()),
        overlap_depth_factor=overlap_depth_factor,
    )


def extract_strokes_guided(
    ink: BaseGeometry,
    guides: list[np.ndarray],
    raster_size: int = 384,
    overlap_depth_factor: float = 0.52,
) -> ExtractionResult:
    """Overlapping stroke reconstruction guided by reference centerlines."""
    ink = ink.buffer(0)
    if ink.is_empty or ink.area <= 0 or not guides:
        return ExtractionResult([], [], [], 0.0, 0.0, 0.0)

    box = ink.bounds
    span = max(box[2] - box[0], box[3] - box[1], 1e-3)
    scale = raster_size / span
    mask, pad = rasterise_polygon(ink, box, scale)
    edt = ndimage.distance_transform_edt(mask)
    skel_all = _medial_axis(mask, rng=0)
    stroke_width = float(2.0 * np.median(edt[skel_all]) / scale) if skel_all.any() else 60.0

    branches, junctions = extract_skeleton_graph(mask, edt, skeleton=skel_all)
    # Preserve disconnected ink components (e.g., isolated dots) whose short skeleton was pruned.
    comp_labels, n_comps = ndimage.label(mask)
    if n_comps > 1:
        covered_comps: set[int] = set()
        for br in branches:
            if len(br.coords):
                r0 = int(np.clip(round(float(br.coords[0, 0])), 0, mask.shape[0] - 1))
                c0 = int(np.clip(round(float(br.coords[0, 1])), 0, mask.shape[1] - 1))
                lbl = int(comp_labels[r0, c0])
                if lbl > 0:
                    covered_comps.add(lbl)
        next_piece = (max((b.piece_id for b in branches), default=-1) + 1)
        for comp_id in range(1, n_comps + 1):
            if comp_id in covered_comps:
                continue
            ys, xs = np.nonzero(comp_labels == comp_id)
            if len(ys) < 9:
                continue
            # Use the component's skeleton pixels if any, else its centroid.
            s_mask = skel_all & (comp_labels == comp_id)
            sy, sx = np.nonzero(s_mask)
            if len(sy) >= 2:
                pts = np.column_stack([sy.astype(np.float64), sx.astype(np.float64)])
                rads = edt[sy, sx].astype(np.float64)
            else:
                cy, cx = float(ys.mean()), float(xs.mean())
                rad = float(edt[int(round(cy)), int(round(cx))])
                pts = np.array([[cy, cx], [cy + 0.5, cx + 0.5]], dtype=np.float64)
                rads = np.array([rad, rad], dtype=np.float64)
            branches.append(
                Branch(
                    id=len(branches),
                    coords=pts,
                    radii=rads,
                    piece_id=next_piece,
                )
            )
            next_piece += 1
    classify_junctions(branches, junctions)

    raw_guide_px = [_resample_polyline(glyph_to_px(g, box, scale, pad), step=1.5) for g in guides]
    raw_guide_tangs = [_polyline_tangents(g) for g in raw_guide_px]
    # Strip NaN separator rows before building KD-trees while keeping aligned tangents.
    guide_px: list[np.ndarray] = []
    guide_tangs: list[np.ndarray] = []
    for g, t in zip(raw_guide_px, raw_guide_tangs, strict=False):
        if len(g) == 0:
            guide_px.append(g)
            guide_tangs.append(t)
        else:
            ok = ~np.isnan(g[:, 0])
            guide_px.append(g[ok])
            guide_tangs.append(t[ok])
    valid_guides = [i for i, g in enumerate(guide_px) if len(g) > 0]
    guide_trees = {i: cKDTree(guide_px[i]) for i in valid_guides}
    med_w_px = max(stroke_width * scale, 4.0)

    stroke_groups: list[list[Branch]] = [[] for _ in range(len(guides))]
    if valid_guides:
        for br in branches:
            br_tangs = _polyline_tangents(br.coords)
            best_s = valid_guides[0]
            best_cost = float("inf")
            for s_idx in valid_guides:
                dists, idxs = guide_trees[s_idx].query(br.coords)
                dist_cost = float(np.mean(dists))
                if len(guide_tangs[s_idx]) > 0 and len(br_tangs) > 0:
                    gt = guide_tangs[s_idx][idxs]
                    cos_align = np.abs(np.sum(br_tangs * gt, axis=1))
                    ang_cost = 1.6 * med_w_px * float(np.mean(1.0 - cos_align))
                else:
                    ang_cost = 0.0
                cost = dist_cost + ang_cost
                if cost < best_cost:
                    best_cost = cost
                    best_s = s_idx
            stroke_groups[best_s].append(br)

    return _assemble_overlapping_strokes(
        ink=ink,
        mask=mask,
        stroke_width=stroke_width,
        box=box,
        scale=scale,
        pad=pad,
        branches=branches,
        junctions=junctions,
        stroke_groups=stroke_groups,
        overlap_depth_factor=overlap_depth_factor,
        guide_px=guide_px,
    )


def _assemble_overlapping_strokes(
    ink: BaseGeometry,
    mask: np.ndarray,
    stroke_width: float,
    box: tuple[float, float, float, float],
    scale: float,
    pad: int,
    branches: list[Branch],
    junctions: list[Junction],
    stroke_groups: list[list[Branch]],
    overlap_depth_factor: float,
    guide_px: list[np.ndarray] | None = None,
) -> ExtractionResult:
    """Sever ink at notch-pair neck cuts, label clean pieces, then bridge/extend joins."""
    n_strokes = len(stroke_groups)

    # Build a lookup from stroke spines (or guides) to assign each severed piece cleanly.
    seed_pts_list: list[np.ndarray] = []
    seed_owners_list: list[np.ndarray] = []
    for s_idx, group in enumerate(stroke_groups):
        if guide_px is not None and len(guide_px[s_idx]) > 0:
            pts = guide_px[s_idx]
        elif group:
            pts = np.vstack([b.coords for b in group])
        else:
            continue
        seed_pts_list.append(pts)
        seed_owners_list.append(np.full(len(pts), s_idx, dtype=np.int32))

    if not seed_pts_list:
        return ExtractionResult([], junctions, branches, 0.0, 0.0, 0.0)

    tree = cKDTree(np.vstack(seed_pts_list))
    owner_arr = np.concatenate(seed_owners_list)

    rr, cc = np.nonzero(mask)
    pixels = np.column_stack([rr, cc])
    _, nearest = tree.query(pixels)
    owners = owner_arr[nearest]
    coords = px_to_glyph(pixels, box, scale, pad)
    parts = _vector_parts(ink, coords, owners, n_strokes, stroke_width, stroke_width * overlap_depth_factor)

    if guide_px is None:
        # A pruned skeleton may leave an isolated tip in the same undivided
        # face as its parent. Keep its spine with the stroke owning that face.
        for idx, group in enumerate(stroke_groups):
            if not parts[idx]:
                point = Point(px_to_glyph(group[0].coords[:1], box, scale, pad)[0])
                owner = min(
                    (i for i, p in enumerate(parts) if p), key=lambda i: min(p.distance(point) for p in parts[i])
                )
                stroke_groups[owner].extend(group)

    strokes: list[ReconstructedStroke] = []
    for s_idx, group in enumerate(stroke_groups):
        if guide_px is None and not parts[s_idx]:
            continue
        clipped = unary_union(parts[s_idx]).buffer(0)

        if group:
            all_rc = np.vstack([b.coords for b in group])
            all_w = np.concatenate([b.radii for b in group]) * (2.0 / scale)
            spine_xy = px_to_glyph(all_rc, box, scale, pad)
        elif guide_px is not None and len(guide_px[s_idx]) > 0:
            spine_xy = px_to_glyph(guide_px[s_idx], box, scale, pad)
            all_w = np.full(len(spine_xy), stroke_width)
        else:
            spine_xy = np.zeros((0, 2), dtype=float)
            all_w = np.zeros((0,), dtype=float)

        strokes.append(
            ReconstructedStroke(
                index=len(strokes),
                polygon=clipped,
                spine=spine_xy,
                widths=all_w,
                branch_ids=[b.id for b in group],
            )
        )

    live = [s.polygon for s in strokes if not s.polygon.is_empty and s.polygon.area > 0]
    union_poly = unary_union(live).buffer(0) if live else Polygon()
    ink_area = max(ink.area, 1e-9)
    total_area = sum(p.area for p in live)
    union_fidelity = float(union_poly.intersection(ink).area / ink_area) if live else 0.0
    overlap_ratio = float(max(0.0, total_area - union_poly.area) / ink_area) if live else 0.0
    spill_ratio = float(union_poly.difference(ink).area / ink_area) if live else 0.0

    return ExtractionResult(
        strokes=strokes,
        junctions=junctions,
        branches=branches,
        union_fidelity=union_fidelity,
        overlap_ratio=overlap_ratio,
        spill_ratio=spill_ratio,
    )


# --------------------------------------------------------- evaluation metrics


def polygon_iou(a: BaseGeometry, b: BaseGeometry) -> float:
    if a.is_empty and b.is_empty:
        return 1.0
    if a.is_empty or b.is_empty:
        return 0.0
    inter = a.intersection(b).area
    union = a.area + b.area - inter
    return float(inter / union) if union > 1e-9 else 0.0


def one_to_one_stroke_metrics(
    predicted: list[BaseGeometry],
    reference: list[BaseGeometry],
) -> dict[str, float]:
    """Strict one-to-one Hungarian matching between predicted and reference strokes."""
    # Strip empty prediction slots so deletion IoU is invariant to empty placeholders.
    live_pred = [p for p in predicted if p is not None and not p.is_empty and p.area > 0]
    n_pred = len(live_pred)
    n_ref = len(reference)
    if n_pred == 0 or n_ref == 0:
        return {
            "mean_stroke_iou": 0.0,
            "matched_stroke_iou": 0.0,
            "mean_deletion_iou": 0.0,
            "matched": 0.0,
            "pred_count": float(n_pred),
            "ref_count": float(n_ref),
        }

    iou_mat = np.zeros((n_pred, n_ref), dtype=float)
    for i, p in enumerate(live_pred):
        for j, r in enumerate(reference):
            iou_mat[i, j] = polygon_iou(p, r)

    row_ind, col_ind = linear_sum_assignment(-iou_mat)
    matched_ious = [float(iou_mat[i, j]) for i, j in zip(row_ind, col_ind, strict=False)]

    del_ious: list[float] = []
    if n_ref > 1:
        ref_to_pred = {j: i for i, j in zip(row_ind, col_ind, strict=False)}
        for j in range(n_ref):
            drop_i = ref_to_pred.get(j, -1)
            rem_pred = [p for k, p in enumerate(live_pred) if k != drop_i]
            rem_ref = [r for k, r in enumerate(reference) if k != j and not r.is_empty]
            u_pred = unary_union(rem_pred).buffer(0) if rem_pred else Polygon()
            u_ref = unary_union(rem_ref).buffer(0) if rem_ref else Polygon()
            del_ious.append(polygon_iou(u_pred, u_ref))

    padded_ious = matched_ious + [0.0] * max(0, max(n_pred, n_ref) - len(matched_ious))
    return {
        "mean_stroke_iou": float(np.mean(padded_ious)),
        "matched_stroke_iou": float(np.mean(matched_ious)) if matched_ious else 0.0,
        "mean_deletion_iou": float(np.mean(del_ious)) if del_ious else 0.0,
        "matched": float(len(matched_ious)),
        "pred_count": float(n_pred),
        "ref_count": float(n_ref),
    }


# ------------------------------------------------------------ han-decompose & Schema 2.0 bridges


def path_to_shapely(path: object) -> BaseGeometry:
    """Convert a `han-decompose` `pathops.Path` (1000-unit em, y-up) into a valid Shapely geometry
    preserving outer boundaries and counters. Normalizes overlapping same-winding contours first."""
    from .. import geometry as G

    normalized = G.ink_of([path])
    rings = G.rings_of(normalized)
    if not rings:
        return Polygon()

    polys: list[Polygon] = []
    for ring in rings:
        if len(ring) < 4:
            continue
        poly: BaseGeometry = Polygon(ring)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            continue
        if poly.geom_type == "Polygon":
            if poly.area >= G.EPS_AREA:
                polys.append(poly)
        else:
            for sub in getattr(poly, "geoms", []):
                if sub.geom_type == "Polygon" and sub.area >= G.EPS_AREA:
                    polys.append(sub)
    if not polys:
        return Polygon()

    # Sort largest-first; determine nesting depth so odd-depth rings become holes (counters).
    polys.sort(key=lambda p: -p.area)
    depths = [0] * len(polys)
    for i, inner in enumerate(polys):
        pt = inner.representative_point()
        depths[i] = sum(1 for j, outer in enumerate(polys) if j != i and outer.area > inner.area and outer.contains(pt))

    shells: list[BaseGeometry] = []
    for i, shell in enumerate(polys):
        if depths[i] % 2 != 0:
            continue
        holes = [
            list(other.exterior.coords)
            for j, other in enumerate(polys)
            if depths[j] == depths[i] + 1 and shell.contains(other.representative_point())
        ]
        built = Polygon(shell.exterior.coords, holes)
        if not built.is_valid:
            built = built.buffer(0)
        if not built.is_empty:
            shells.append(built)
    return unary_union(shells) if shells else Polygon()


def _ring_to_contour(coords: object, *, ccw: bool) -> tuple[str, list[int]] | None:
    """Encode a Shapely linear ring into a Schema 2.0 `[commands, flat_points]` contour at `Q=100`."""
    from ..outline import Q

    pts = list(coords)  # type: ignore[call-overload]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    if len(pts) < 3:
        return None
    # Signed area in y-up coordinates: >0 is CCW, <0 is CW.
    area2 = sum(
        pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
        for i in range(len(pts))
    )
    if (area2 > 0) != ccw:
        pts.reverse()
    cmds = "M" + "L" * (len(pts) - 1)
    flat: list[int] = []
    for x, y in pts:
        flat.append(int(round(float(x) * Q)))
        flat.append(int(round(float(y) * Q)))
    return (cmds, flat)


def shapely_to_contours(geom: BaseGeometry) -> list[tuple[str, list[int]]]:
    """Serialize a Shapely Polygon/MultiPolygon on the 1000-unit em into Schema 2.0 contours
    quantized in hundredths of a unit (`Q = 100`). Outer shells are CCW; holes are CW."""
    if geom.is_empty:
        return []
    polys: list[Polygon] = []
    if geom.geom_type == "Polygon":
        polys.append(geom)
    elif geom.geom_type in ("MultiPolygon", "GeometryCollection"):
        for sub in geom.geoms:
            if sub.geom_type == "Polygon" and not sub.is_empty:
                polys.append(sub)
    out: list[tuple[str, list[int]]] = []
    for poly in polys:
        shell = _ring_to_contour(poly.exterior.coords, ccw=True)
        if shell is not None:
            out.append(shell)
        for interior in poly.interiors:
            hole = _ring_to_contour(interior.coords, ccw=False)
            if hole is not None:
                out.append(hole)
    return out


def extract_glyph_strokes(
    glyph: object,
    guides: list[np.ndarray] | None = None,
    *,
    raster_size: int = 256,
) -> ExtractionResult:
    """Reconstruct overlapping strokes directly from a `han_decompose.pieces.Glyph`."""
    ink = path_to_shapely(glyph.outline)  # type: ignore[attr-defined]
    if guides is not None:
        return extract_strokes_guided(ink, guides, raster_size=raster_size)
    return extract_strokes_unguided(ink, raster_size=raster_size)


def subtract_strokes(
    result: ExtractionResult, drop: list[int] | set[int] | tuple[int, ...]
) -> list[tuple[str, list[int]]]:
    """Subtract stroke indices in `drop` from `result` by uniting surviving overlapping strokes,
    returning Schema 2.0 contours (`Q = 100`)."""
    dropped = set(drop)
    surviving = [s.polygon for s in result.strokes if s.index not in dropped and not s.polygon.is_empty]
    if not surviving:
        return []
    merged = unary_union(surviving)
    if not merged.is_valid:
        merged = merged.buffer(0)
    return shapely_to_contours(merged)


def stroke_record(
    cut_id: str,
    contours: list[int],
    result: ExtractionResult,
    *,
    stroke_types: list[str] | None = None,
    tier: Literal["machine", "reviewed"] = "machine",
    contour_paths: list[object] | None = None,
) -> dict[str, object]:
    """Serialize an `ExtractionResult` into a Schema 2.0 `strokesFile` glyph entry.

    When `contour_paths` (matching `contours`, e.g. `[glyph.paths[i] for i in contours]`) is
    supplied, each stroke receives only the contour indices it actually overlaps.
    """
    from .. import geometry as G

    indices = sorted(set(contours))
    if not indices:
        raise ValueError("stroke_record requires at least one source contour index.")

    contour_geoms: list[tuple[int, BaseGeometry]] = []
    if contour_paths is not None:
        if len(contour_paths) != len(contours):
            raise ValueError("contour_paths must match contours in length.")
        for c_idx, c_path in sorted(zip(contours, contour_paths, strict=True), key=lambda p: p[0]):
            contour_geoms.append((c_idx, path_to_shapely(c_path)))

    strokes_out: list[dict[str, object]] = []
    outline_out: dict[str, list[list[object]]] = {}
    for pos, stroke in enumerate(result.strokes):
        encoded = shapely_to_contours(stroke.polygon)
        if not encoded:
            continue
        if contour_geoms:
            owned = [
                c_idx
                for c_idx, c_geom in contour_geoms
                if not c_geom.is_empty and stroke.polygon.intersection(c_geom).area > G.EPS_AREA
            ]
            stroke_contours = owned or indices
        else:
            stroke_contours = indices
        stype = stroke_types[pos] if stroke_types and pos < len(stroke_types) else "unknown"
        idx = len(strokes_out)
        strokes_out.append({"type": stype, "method": "neck", "contours": stroke_contours, "tier": tier})
        outline_out[str(idx)] = [[cmds, pts] for cmds, pts in encoded]
    if not strokes_out:
        raise ValueError("stroke_record requires at least one encodable reconstructed stroke.")
    out: dict[str, object] = {"cut": cut_id, "strokes": strokes_out}
    if outline_out:
        out["outline"] = outline_out
    return out
