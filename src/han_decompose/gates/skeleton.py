"""The skeleton check: how far a cut's centre line runs from the centre line of its component
drawn alone, counting only what the cut adds.

Both shapes are stretched to a 128 × 128 grid and thinned to one-pixel lines (Zhang-Suen, no
pruning). The reading is the mean distance from each pixel of the cut's line to the nearest pixel
of the component's, in widths of the grid. It is one-sided on purpose: a cut that swallows a
neighbour grows a branch, and that is what the check charges for. A cut that misses part of its
component is the filled check's business.
"""

import han_decompose_kernels as kernels
import numpy as np
import numpy.typing as npt

from .. import geometry as G
from . import filled

LIMIT = 0.0499
SIDE = 128
#: A stroke this grid can hold needs at most half as many peels; the rest is slack for a mask that
#: oscillates.
ROUNDS = 64

Mask = npt.NDArray[np.bool_]


def thin(mask: Mask) -> Mask:
    """Zhang-Suen thinning of a mask to a one-pixel centre line."""
    return kernels.thin(mask, ROUNDS)


def line_from_rings(found: list[G.Array]) -> G.Array:
    """The centre line of already-flattened rings, as pixel centres in widths of the grid."""
    mask = filled.raster(found, SIDE) > 0.5
    lines = thin(mask)
    ys, xs = np.nonzero(lines)
    return np.column_stack([(xs + 0.5) / SIDE, (ys + 0.5) / SIDE])


def line(ink: G.Path) -> G.Array:
    """The centre line of a shape, as the centres of its pixels in widths of the grid."""
    return line_from_rings(filled.rings(G.commands_of(ink)))


def away(cut: G.Array, reference: G.Array) -> float:
    """The mean distance from each point of the cut's line to the nearest point of the
    reference's."""
    if len(cut) == 0 or len(reference) == 0:
        return float("nan")
    return float(np.mean(kernels.nearest(cut, reference)))
