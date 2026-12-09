"""Sealie `seal-centerline-1` SVG parsing, stroke-piece grouping, topology, and Schema 2.0 outlines."""

from __future__ import annotations

import collections
import re
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from ..schema import Json

SEALIE_UPEM = 1024
TARGET_EM = 1000
QUANT = 100

_PATH_RE = re.compile(r'<path[^>]*\bd="([^"]+)"')
_COORD_RE = re.compile(r"(-?[\d.]+(?:[eE][-+]?\d+)?)[ ,](-?[\d.]+(?:[eE][-+]?\d+)?)")

FloatArray = NDArray[np.float32]


def parse_svg_strokes(svg_text: str) -> list[FloatArray]:
    """Parse `<path d="...">` polylines from a Sealie `seal-centerline-1` SVG into `(N, 2)` float32 arrays."""
    strokes: list[FloatArray] = []
    for d_attr in _PATH_RE.findall(svg_text):
        coords = [(float(a), float(b)) for a, b in _COORD_RE.findall(d_attr)]
        if len(coords) < 2:
            continue
        pts = np.asarray(coords, dtype=np.float32)
        if d_attr.strip().endswith("Z"):
            pts = np.vstack([pts, pts[:1]])
        strokes.append(pts)
    return strokes


def resample_stroke(pts: FloatArray, step: float = 12.0) -> FloatArray:
    """Resample a polyline to approximately uniform arc-length spacing `step` (in font units)."""
    if len(pts) < 2:
        return pts
    diffs = np.diff(pts, axis=0)
    lens = np.linalg.norm(diffs, axis=1)
    cum = np.concatenate(([0.0], np.cumsum(lens)))
    total = float(cum[-1])
    if total < 1e-3:
        return pts[:1]
    n = max(2, int(total / step) + 1)
    t = np.linspace(0.0, total, n)
    xs = np.interp(t, cum, pts[:, 0])
    ys = np.interp(t, cum, pts[:, 1])
    return np.stack([xs, ys], axis=1).astype(np.float32)


def connected_pieces(
    strokes: Sequence[FloatArray],
    indices: Sequence[int] | None = None,
    thresh: float = 24.0,
) -> list[list[int]]:
    """Group stroke indices into connected ink pieces (centerlines coming within `thresh` units)."""
    idx_list = list(range(len(strokes))) if indices is None else list(indices)
    n = len(idx_list)
    if n == 0:
        return []
    if n == 1:
        return [[idx_list[0]]]

    pts_list = [resample_stroke(strokes[i]) for i in idx_list]
    lo = [p.min(axis=0) for p in pts_list]
    hi = [p.max(axis=0) for p in pts_list]
    par = list(range(n))

    def find(x: int) -> int:
        while par[x] != x:
            par[x] = par[par[x]]
            x = par[x]
        return x

    t2 = thresh * thresh
    for i in range(n):
        for j in range(i):
            ri, rj = find(i), find(j)
            if ri == rj:
                continue
            if bool((lo[i] - thresh > hi[j]).any() or (lo[j] - thresh > hi[i]).any()):
                continue
            diff = pts_list[i][:, None, :] - pts_list[j][None, :, :]
            if float((diff * diff).sum(axis=2).min()) < t2:
                par[ri] = rj

    groups: dict[int, list[int]] = collections.defaultdict(list)
    for local_i, stroke_i in enumerate(idx_list):
        groups[find(local_i)].append(stroke_i)
    return sorted((sorted(v) for v in groups.values()), key=lambda piece: piece[0])


def stroke_bbox(strokes: Sequence[FloatArray], indices: Sequence[int]) -> tuple[float, float, float, float]:
    """Axis-aligned bounding box `(x0, y0, x1, y1)` of the selected strokes."""
    arr = np.vstack([strokes[i] for i in indices])
    return (
        float(arr[:, 0].min()),
        float(arr[:, 1].min()),
        float(arr[:, 0].max()),
        float(arr[:, 1].max()),
    )


def stroke_topology(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    touch_thresh: float = 22.0,
    loop_thresh: float = 15.0,
) -> tuple[int, int, int, int]:
    """Return `(n_strokes, free_ends, junctions, loops)` for a stroke subset."""
    pts_list = [resample_stroke(strokes[i], step=8.0) for i in indices]
    n = len(pts_list)
    free_ends = 0
    junctions = 0
    loops = 0
    for i, p in enumerate(pts_list):
        if len(p) >= 3 and float(np.linalg.norm(p[0] - p[-1])) < loop_thresh:
            loops += 1
            continue
        for end_pt in (p[0], p[-1]):
            touched = False
            for j, q in enumerate(pts_list):
                if i == j:
                    continue
                if float(np.linalg.norm(q - end_pt, axis=1).min()) < touch_thresh:
                    touched = True
                    break
            if touched:
                junctions += 1
            else:
                free_ends += 1
    return (n, free_ends, junctions, loops)


def svg_to_outline_glyph(
    strokes: Sequence[FloatArray],
    upem: int = SEALIE_UPEM,
    advance: float = SEALIE_UPEM,
    piece_thresh: float = 24.0,
) -> Json:
    """Convert Sealie centerline strokes into a Schema 2.0 `glyph` record on the 1000-unit em (`q=100`)."""
    if not strokes:
        raise ValueError("A Sealie glyph must have at least one stroke.")
    scale = (TARGET_EM * QUANT) / float(upem)
    contours: list[list[object]] = []
    all_x: list[int] = []
    all_y: list[int] = []
    for pts in strokes:
        commands = "M" + "L" * (len(pts) - 1)
        flat: list[int] = []
        for x, y in pts:
            qx = round(float(x) * scale)
            qy = round(float(y) * scale)
            flat.append(qx)
            flat.append(qy)
            all_x.append(qx)
            all_y.append(qy)
        contours.append([commands, flat])

    pieces = connected_pieces(strokes, thresh=piece_thresh)
    box = [min(all_x) / QUANT, min(all_y) / QUANT, max(all_x) / QUANT, max(all_y) / QUANT]
    return {
        "contours": contours,
        "pieces": pieces,
        "box": box,
        "advance": round(float(advance) * TARGET_EM / float(upem), 2),
    }
