"""Clean-room overlapping stroke reconstruction from fused glyph outlines.

Inspired by the geometric concepts in Berio et al. (2022), "StrokeStyles:
Stroke-Based Segmentation and Stylization of Fonts" (ACM TOG), without using
any GPL code or CGAL dependencies.

Architecture:
1. Detect outline concavities (reflex notches) and build interior notch-pair
   neck cuts, severing the glyph silhouette into clean stroke segments without
   Voronoi wedge bleeding or circular MAT-ball swelling at joins.
2. Extract the medial-axis skeleton graph, collapse split-T crossings, and
   classify junctions (X, T, L, Y) via tangent/offset/width continuation.
3. Assign severed pieces to strokes (either template-free via junction
   continuations, or guided by reference centerlines with tangent alignment).
4. Reconstruct **overlapping** per-stroke polygons clipped to ``ink``:
   - Strokes continuing across a junction bridge cleanly between their pieces.
   - Strokes abutting a junction extend cleanly across their notch cut into the
     host interior (half-width rectangular/tapered overlap, clipped to ``ink``).
   - Union of all strokes reproduces 100% of ``ink`` with 0 spill, while
     deleting any stroke leaves neighbouring strokes unbroken.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage
from scipy.optimize import linear_sum_assignment
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from skimage.measure import find_contours
from skimage.morphology import medial_axis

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
        return self.coords[0] if end == 0 else self.coords[-1]

    def outward_tangent(self, end: int, span: int = 8) -> np.ndarray:
        """Unit vector pointing *into* the junction (away from the branch body)."""
        n = len(self.coords)
        if n < 2:
            return np.array([0.0, 0.0])
        k = min(span, n - 1)
        vec = (self.coords[0] - self.coords[k]) if end == 0 else (self.coords[-1] - self.coords[-1 - k])
        norm = float(np.hypot(vec[0], vec[1]))
        return vec / norm if norm > 1e-6 else np.array([0.0, 0.0])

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
    contours = find_contours(padded, 0.5)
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
    outers: list[Polygon] = []
    holes: list[Polygon] = []
    for i, ring in enumerate(rings):
        pt = ring.representative_point()
        depth = sum(1 for j in range(i) if rings[j].contains(pt))
        if depth % 2 == 0:
            outers.append(ring)
        else:
            holes.append(ring)
    if not outers:
        return Polygon()
    result = unary_union(outers)
    if holes:
        result = result.difference(unary_union(holes))
    return result.buffer(0)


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


def _segments_strictly_cross(
    a0: np.ndarray, a1: np.ndarray, b0: np.ndarray, b1: np.ndarray
) -> bool:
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


def find_notch_cuts(
    ink: BaseGeometry,
    stroke_width: float,
) -> list[tuple[np.ndarray, np.ndarray]]:
    """Find minimal non-crossing reflex-corner pairs that bridge stroke joins.

    Candidates are sorted by ascending length and filtered to reject:
    1. Diagonal chords that cross a shorter already-accepted cut (e.g. the two
       diagonals across a 4-way X-crossing).
    2. Hypotenuse chords between two notches already connected via a 2-hop path
       of shorter cuts (prevents crooked triangular tabs at Y/multi-way joins).

    Because diagonals are rejected cleanly, the length limit can reach
    ``2.35 * stroke_width`` to capture acute oblique Y-joins (e.g. 豕 ㇒).
    """
    reach = max(4.0, 0.45 * stroke_width)
    limit = 2.35 * stroke_width
    notches: list[tuple[float, float]] = []

    polys = [ink] if ink.geom_type == "Polygon" else list(getattr(ink, "geoms", []))
    for poly in polys:
        if poly.geom_type != "Polygon" or poly.is_empty:
            continue
        for ring in [poly.exterior, *poly.interiors]:
            coords = np.asarray(ring.coords)[:-1]
            if len(coords) < 4:
                continue
            closed = np.vstack([coords, coords[:1]])
            along = np.concatenate([[0.0], np.cumsum(np.hypot(*np.diff(closed, axis=0).T))])
            total = float(along[-1])
            if total <= 4.0 * reach:
                continue

            def at(distance: np.ndarray, along=along, closed=closed, total=total) -> np.ndarray:
                d = np.mod(distance, total)
                return np.column_stack(
                    [np.interp(d, along, closed[:, 0]), np.interp(d, along, closed[:, 1])]
                )

            middle = 0.5 * (at(along[:-1] - reach) + at(along[:-1] + reach))
            outside = np.array(
                [not ink.contains(Point(float(pt[0]), float(pt[1]))) for pt in middle],
                dtype=bool,
            )
            together = 0.35 * reach
            idx = 0
            while idx < len(outside):
                if not outside[idx]:
                    idx += 1
                    continue
                end = idx
                while (
                    end + 1 < len(outside)
                    and outside[end + 1]
                    and (along[end + 1] - along[end]) < together
                ):
                    end += 1
                run = range(idx, end + 1)
                sharp = max(
                    run,
                    key=lambda i: math.hypot(
                        coords[i, 0] - middle[i, 0], coords[i, 1] - middle[i, 1]
                    ),
                )
                notches.append((float(coords[sharp, 0]), float(coords[sharp, 1])))
                idx = end + 1

    if len(notches) < 2:
        return []

    pts = np.asarray(notches, dtype=float)
    tree = cKDTree(pts)
    candidates: list[tuple[float, int, int]] = []
    seen: set[tuple[int, int]] = set()
    for i, pa in enumerate(pts):
        for j in tree.query_ball_point(pa, limit):
            if j <= i:
                continue
            key = (i, j)
            if key in seen:
                continue
            pb = pts[j]
            dist = math.hypot(pb[0] - pa[0], pb[1] - pa[1])
            if dist < 4.0:
                continue
            line = LineString(
                [
                    (pa[0] + 0.03 * (pb[0] - pa[0]), pa[1] + 0.03 * (pb[1] - pa[1])),
                    (pb[0] + 0.03 * (pa[0] - pb[0]), pb[1] + 0.03 * (pa[1] - pb[1])),
                ]
            )
            if not ink.covers(line):
                continue
            seen.add(key)
            candidates.append((dist, i, j))

    # Greedily accept shortest non-crossing, non-hypotenuse cuts.
    candidates.sort(key=lambda item: item[0])
    accepted_idx: list[tuple[int, int]] = []
    adj: dict[int, set[int]] = {}
    cuts: list[tuple[np.ndarray, np.ndarray]] = []
    for _, i, j in candidates:
        pa, pb = pts[i], pts[j]
        # Reject if (i, j) already forms a triangle hypotenuse with two shorter cuts.
        if adj.get(i, set()) & adj.get(j, set()):
            continue
        # Reject if (i, j) strictly crosses any already-accepted shorter cut.
        if any(_segments_strictly_cross(pa, pb, pts[u], pts[v]) for u, v in accepted_idx):
            continue
        accepted_idx.append((i, j))
        adj.setdefault(i, set()).add(j)
        adj.setdefault(j, set()).add(i)
        cuts.append((pa.copy(), pb.copy()))
    return cuts


def sever_mask_at_cuts(
    mask: np.ndarray,
    cuts: list[tuple[np.ndarray, np.ndarray]],
    box: tuple[float, float, float, float],
    scale: float,
    pad: int,
) -> tuple[np.ndarray, int]:
    """Draw notch-pair neck cuts into `mask` to produce cleanly severed pieces."""
    broken = mask.copy()
    if cuts:
        img = Image.new("L", (broken.shape[1], broken.shape[0]), 0)
        draw = ImageDraw.Draw(img)
        for pa, pb in cuts:
            rc = glyph_to_px(np.vstack([pa, pb]), box, scale, pad)
            ra, ca = float(rc[0, 0]), float(rc[0, 1])
            rb, cb = float(rc[1, 0]), float(rc[1, 1])
            dr, dc = rb - ra, cb - ca
            norm = max(1e-6, math.hypot(dr, dc))
            ext = 2.2 / norm
            draw.line(
                [(ca - dc * ext, ra - dr * ext), (cb + dc * ext, rb + dr * ext)],
                fill=1,
                width=3,
            )
        broken &= ~np.asarray(img, dtype=bool)
    return ndimage.label(broken, structure=np.ones((3, 3), dtype=int))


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
            if (dr != 0 or dc != 0)
            and (r + dr, c + dc) in pixels
            and (r + dr, c + dc) not in visited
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
) -> tuple[list[Branch], list[Junction]]:
    """Extract medial-axis branches and junctions, merging split-T crossings."""
    skeleton = medial_axis(mask)
    if not skeleton.any():
        return [], []

    kernel = np.ones((3, 3), dtype=np.uint8)
    deg = ndimage.convolve(skeleton.astype(np.uint8), kernel, mode="constant") - skeleton.astype(
        np.uint8
    )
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
            if sum(
                1
                for dr in (-1, 0, 1)
                for dc in (-1, 0, 1)
                if (dr != 0 or dc != 0) and (r + dr, c + dc) in px_set
            )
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
            new_junctions.append(
                Junction(id=len(new_junctions), center=junc.center.copy(), radius=junc.radius)
            )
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
            if (
                blen < 2.8 * jrad
                and tip_rad < 0.35 * jrad
                and blen < 0.25 * max_len_at_junc.get(jid, 0.0)
            ):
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
    b1: Branch, e1: int, b2: Branch, e2: int, jrad: float
) -> float:
    t1 = b1.outward_tangent(e1)
    t2 = b2.outward_tangent(e2)
    cos_straight = float(-np.dot(t1, t2))
    if cos_straight < math.cos(math.radians(55.0)):
        return 0.0
    ang_score = max(0.0, (cos_straight - 0.5) / 0.5)

    p1, p2 = b1.endpoint(e1), b2.endpoint(e2)
    chord = p2 - p1
    chord_len = float(np.hypot(chord[0], chord[1]))
    if chord_len > 1e-6:
        dir_avg = t1 - t2
        dir_norm = float(np.hypot(dir_avg[0], dir_avg[1]))
        if dir_norm > 1e-6:
            dir_u = dir_avg / dir_norm
            perp = abs(chord[0] * dir_u[1] - chord[1] * dir_u[0])
            offset_score = math.exp(-0.5 * (perp / max(jrad, 2.0)) ** 2)
        else:
            offset_score = 1.0
    else:
        offset_score = 1.0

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
                s = _continuation_score(branches[ba], ea, branches[bb], eb, junc.radius)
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


def _sweep_strip(p0: np.ndarray, p1: np.ndarray, r0: float, r1: float) -> BaseGeometry:
    """Flat-ended tapered quadrilateral connecting cross-sections (p0, r0) and (p1, r1)."""
    vec = p1 - p0
    length = float(np.hypot(vec[0], vec[1]))
    if length < 1e-6:
        return Point(float(p0[0]), float(p0[1])).buffer(max(float(r0), float(r1), 0.5), quad_segs=8)
    n = np.array([-vec[1] / length, vec[0] / length])
    q0 = p0 + n * max(float(r0), 0.5)
    q1 = p1 + n * max(float(r1), 0.5)
    q2 = p1 - n * max(float(r1), 0.5)
    q3 = p0 - n * max(float(r0), 0.5)
    poly = Polygon([tuple(q0), tuple(q1), tuple(q2), tuple(q3)])
    return poly.buffer(0) if not poly.is_valid else poly


def _extend_across_cut(
    pa: np.ndarray,
    pb: np.ndarray,
    stroke_poly: BaseGeometry,
    extend_depth: float,
) -> BaseGeometry:
    """Extend an abutting stroke cleanly across a severed notch cut (pa, pb).

    Only extends when `stroke_poly` *terminates* at the cut (i.e. `pa` and `pb`
    are its left/right edges). If `stroke_poly` continues laterally past `pa`
    or `pb` along the cut line, it is the *host* stroke running alongside the
    cut and must NOT extrude a bump into the abutting stem.
    """
    mid = 0.5 * (pa + pb)
    vec = pb - pa
    length = float(np.hypot(vec[0], vec[1]))
    if length < 1e-6:
        return Polygon()
    t_cut = vec / length
    n1 = np.array([-t_cut[1], t_cut[0]])
    n2 = -n1
    probe = min(extend_depth * 0.5, length * 0.45, 12.0)
    in1 = stroke_poly.contains(Point(float(mid[0] + n1[0] * probe), float(mid[1] + n1[1] * probe)))
    in2 = stroke_poly.contains(Point(float(mid[0] + n2[0] * probe), float(mid[1] + n2[1] * probe)))
    if in1 and in2:
        # Both sides already belong to this stroke — bridge the thin cut seam only.
        return LineString([tuple(pa), tuple(pb)]).buffer(max(3.0, probe * 0.35), cap_style=2)
    if not in1 and not in2:
        return Polygon()
    in_n = n1 if in1 else n2
    out_n = -in_n

    # Host-vs-stem test: probe just behind the cut, laterally outside [pa, pb].
    # If the stroke continues laterally past BOTH endpoints, it is the host bar.
    lat_step = max(6.0, 0.25 * length)
    p_left = pa + in_n * probe - t_cut * lat_step
    p_right = pb + in_n * probe + t_cut * lat_step
    if stroke_poly.contains(Point(float(p_left[0]), float(p_left[1]))) or stroke_poly.contains(
        Point(float(p_right[0]), float(p_right[1]))
    ):
        return Polygon()

    # Slight overlap back into stroke_poly so union has zero hairline seam.
    back = in_n * 2.5
    fwd = out_n * extend_depth
    quad = Polygon(
        [
            tuple(pa + back),
            tuple(pb + back),
            tuple(pb + fwd),
            tuple(pa + fwd),
        ]
    )
    return quad.buffer(0) if not quad.is_valid else quad


def _bridge_junctions_for_stroke(
    stroke_branches: list[Branch],
    junctions: list[Junction],
    box: tuple[float, float, float, float],
    scale: float,
    pad: int,
) -> BaseGeometry:
    """Bridge continuing branch pairs (e.g. X/T hosts) across their junction."""
    br_ids = {b.id for b in stroke_branches}
    br_map = {b.id: b for b in stroke_branches}
    pieces: list[BaseGeometry] = []
    for junc in junctions:
        for a, b in junc.continuations:
            ba, ea = junc.incidences[a]
            bb, eb = junc.incidences[b]
            if ba in br_ids and bb in br_ids:
                p_a = px_to_glyph(br_map[ba].endpoint(ea)[None, :], box, scale, pad)[0]
                p_b = px_to_glyph(br_map[bb].endpoint(eb)[None, :], box, scale, pad)[0]
                # Use exact stem half-width (0.98) so bridges never bulge past the stem edge.
                r_a = br_map[ba].end_radius(ea) / scale * 0.98
                r_b = br_map[bb].end_radius(eb) / scale * 0.98
                pieces.append(_sweep_strip(p_a, p_b, r_a, r_b))
    return unary_union(pieces).buffer(0) if pieces else Polygon()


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
    skel_all = medial_axis(mask)
    stroke_width = (
        float(2.0 * np.median(edt[skel_all]) / scale) if skel_all.any() else 60.0
    )

    branches, junctions = extract_skeleton_graph(mask, edt)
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
        if join_elbows and junc.kind == "L" and len(junc.incidences) == 2:
            union(junc.incidences[0][0], junc.incidences[1][0])

    groups: dict[int, list[Branch]] = {}
    for br in branches:
        groups.setdefault(find(br.id), []).append(br)

    return _assemble_overlapping_strokes(
        ink=ink,
        mask=mask,
        edt=edt,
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
    skel_all = medial_axis(mask)
    stroke_width = (
        float(2.0 * np.median(edt[skel_all]) / scale) if skel_all.any() else 60.0
    )

    branches, junctions = extract_skeleton_graph(mask, edt)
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
        edt=edt,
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
    edt: np.ndarray,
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
    cuts = find_notch_cuts(ink, stroke_width)
    piece_labels, n_pieces = sever_mask_at_cuts(mask, cuts, box, scale, pad)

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
        seed_owners_list.append(np.full(len(pts), s_idx + 1, dtype=np.int32))

    if not seed_pts_list:
        return ExtractionResult([], junctions, branches, 0.0, 0.0, 0.0)

    tree = cKDTree(np.vstack(seed_pts_list))
    owner_arr = np.concatenate(seed_owners_list)

    # Precompute total pixel share per stroke (mirrors lab_donor_strokes.label_neck_cut).
    all_rr, all_cc = np.nonzero(mask)
    _, all_near = tree.query(np.column_stack([all_rr, all_cc]).astype(float))
    whole_counts = np.bincount(owner_arr[all_near], minlength=n_strokes + 1)

    piece_seeds = np.zeros(mask.shape, dtype=np.int32)
    for pid in range(1, n_pieces + 1):
        rr, cc = np.nonzero(piece_labels == pid)
        if len(rr) == 0:
            continue
        pts = np.column_stack([rr, cc]).astype(float)
        _, near = tree.query(pts)
        votes = owner_arr[near]
        counts = np.bincount(votes, minlength=n_strokes + 1)
        share = counts / np.maximum(whole_counts, 1)
        present = [i for i in range(1, n_strokes + 1) if share[i] >= 0.30]
        if len(present) <= 1:
            winner = present[0] if present else int(np.argmax(counts[1:]) + 1)
            piece_seeds[rr, cc] = winner
        else:
            # Multiple strokes still share this un-cut piece: split within the piece.
            sub_pts = []
            sub_own = []
            for s1 in present:
                idx0 = s1 - 1
                sp = (
                    guide_px[idx0]
                    if (guide_px is not None and len(guide_px[idx0]) > 0)
                    else np.vstack([b.coords for b in stroke_groups[idx0]])
                )
                sub_pts.append(sp)
                sub_own.append(np.full(len(sp), s1, dtype=np.int32))
            _, pick = cKDTree(np.vstack(sub_pts)).query(pts)
            piece_seeds[rr, cc] = np.concatenate(sub_own)[pick]

    # Grow labels across the 3-px cut lines back to the full mask.
    _, (nr, nc) = ndimage.distance_transform_edt(piece_seeds == 0, return_indices=True)
    base_labels = piece_seeds[nr, nc]
    base_labels[~mask] = 0

    # Step 1: exact disjoint clean-cut base polygon per stroke.
    base_polys: list[BaseGeometry] = []
    for s_idx in range(n_strokes):
        poly = mask_to_polygon(base_labels == (s_idx + 1), box, scale, pad)
        if not poly.is_empty:
            poly = poly.buffer(0.6 / scale, join_style=2).intersection(ink).buffer(0)
        base_polys.append(poly)

    # Step 2: add overlapping extensions across severed notch cuts + junction bridges!
    extend_depth = overlap_depth_factor * stroke_width
    strokes: list[ReconstructedStroke] = []
    for s_idx, group in enumerate(stroke_groups):
        poly = base_polys[s_idx]
        additions: list[BaseGeometry] = []
        if not poly.is_empty:
            additions.append(poly)
            # Extend across every notch cut touching this stroke's boundary.
            for pa, pb in cuts:
                cut_line = LineString([tuple(pa), tuple(pb)])
                if poly.distance(cut_line) <= max(4.0, 0.12 * stroke_width):
                    ext = _extend_across_cut(pa, pb, poly, extend_depth)
                    if not ext.is_empty:
                        additions.append(ext)
        # Also bridge continuing branches across crossings (X/T hosts).
        bridge = _bridge_junctions_for_stroke(group, junctions, box, scale, pad)
        if not bridge.is_empty:
            additions.append(bridge)

        combined = unary_union(additions).buffer(0) if additions else Polygon()
        clipped = combined.intersection(ink).buffer(0) if not combined.is_empty else Polygon()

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
                index=s_idx,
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
