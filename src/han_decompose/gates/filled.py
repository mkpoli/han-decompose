"""The filled check: 1 − IoU between a cut and its component drawn alone, each stretched on its
own to fill a 64 × 64 grid.

On the cuts of 山 judged by eye the right ones reach 0.599 at worst and the wrong ones 0.636 at
best; the limit sits in that gap.
"""

import han_decompose_kernels as kernels
import numpy as np

from .. import geometry as G

LIMIT = 0.6081
#: The grid both shapes are rasterised on. A finer grid is another measure and needs its own limit.
SIDE = 64
SUB = 2
#: Segments per curve when a shape is flattened for the grid.
STEPS = 16
_QUAD_BASIS = tuple(
    ((1.0 - step / STEPS) ** 2, 2.0 * (1.0 - step / STEPS) * (step / STEPS), (step / STEPS) ** 2)
    for step in range(1, STEPS + 1)
)
_CUBIC_BASIS = tuple(
    (
        (1.0 - step / STEPS) ** 3,
        3.0 * ((1.0 - step / STEPS) ** 2) * (step / STEPS),
        3.0 * (1.0 - step / STEPS) * ((step / STEPS) ** 2),
        (step / STEPS) ** 3,
    )
    for step in range(1, STEPS + 1)
)


def rings(commands: list[list[G.Command]]) -> list[G.Array]:
    """Contours of pen commands as closed rings of points."""
    out: list[G.Array] = []
    for contour in commands:
        points: list[tuple[float, float]] = []
        append = points.append
        current = (0.0, 0.0)
        for command in contour:
            op = command[0]
            if op in ("M", "L"):
                current = (command[1], command[2])
                append(current)
            elif op == "Q":
                cx, cy, x, y = command[1:5]
                x0, y0 = current
                for b0, b1, b2 in _QUAD_BASIS:
                    append((b0 * x0 + b1 * cx + b2 * x, b0 * y0 + b1 * cy + b2 * y))
                current = (x, y)
            elif op == "C":
                c1x, c1y, c2x, c2y, x, y = command[1:7]
                x0, y0 = current
                for b0, b1, b2, b3 in _CUBIC_BASIS:
                    append((
                        b0 * x0 + b1 * c1x + b2 * c2x + b3 * x,
                        b0 * y0 + b1 * c1y + b2 * c2y + b3 * y,
                    ))
                current = (x, y)
            elif op == "Z":
                if points and points[0] != points[-1]:
                    points.append(points[0])
        if len(points) >= 3:
            ring = np.asarray(points, dtype=float)
            if tuple(ring[0]) != tuple(ring[-1]):
                ring = np.vstack([ring, ring[:1]])
            out.append(ring)
    return out


def raster(found: list[G.Array], side: int, sub: int = SUB) -> G.Array:
    """Coverage of the ink over a `side` × `side` grid of its own box: the shape is stretched in
    x and y separately to fill the square, even-odd fill, `sub` samples per cell and axis."""
    points = np.vstack(found)
    minx, miny = float(points[:, 0].min()), float(points[:, 1].min())
    maxx, maxy = float(points[:, 0].max()), float(points[:, 1].max())
    edges = np.vstack([np.column_stack([ring[:-1], ring[1:]]) for ring in found])
    return kernels.raster(edges, (minx, miny, maxx, maxy), side, sub)


def mask(ink: G.Path) -> G.Array:
    """A shape on the grid of the filled check."""
    return raster(rings(G.commands_of(ink)), SIDE)


def iou(left: G.Array, right: G.Array) -> float:
    """Intersection over union of two rasters, a cell counting as ink above half coverage."""
    a, b = left > 0.5, right > 0.5
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0
