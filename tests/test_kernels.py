"""The Rust kernels against the same arithmetic written in NumPy, to the last bit."""

import han_decompose_kernels as kernels
import numpy as np
import pytest

from han_decompose import geometry as G
from han_decompose.gates import skeleton

BOX = (0.0, 0.0, 100.0, 80.0)


def closed(points: np.ndarray) -> G.Array:
    """The edges of one ring."""
    return np.column_stack([points, np.roll(points, -1, axis=0)]).astype(np.float64)


def outlines(seed: int) -> G.Array:
    """Overlapping rings, with some points on the sampling grid so that edges pass through samples."""
    rng = np.random.default_rng(seed)
    rings = [rng.uniform(-10, 110, (int(rng.integers(3, 30)), 2)) for _ in range(3)]
    rings.append(rng.integers(0, 33, (12, 2)) * np.array([100 / 32, 80 / 32]))
    return np.vstack([closed(ring) for ring in rings])


def sampled(edges: G.Array, xs: G.Array, ys: G.Array, side: str, winding: bool) -> G.Array:
    x0, y0, x1, y1 = edges[edges[:, 1] != edges[:, 3]].T
    slope = (x1 - x0) / (y1 - y0)
    out = np.zeros((len(ys), len(xs)))
    for row, y in enumerate(ys):
        hit = (y0 > y) != (y1 > y)
        crossings = x0[hit] + slope[hit] * (y - y0[hit])
        order = np.argsort(crossings)
        steps = np.where(y1 > y0, 1, -1)[hit][order]
        found = np.searchsorted(crossings[order], xs, side=side)  # type: ignore[call-overload]
        out[row] = np.concatenate(([0], np.cumsum(steps)))[found] != 0 if winding else found % 2
    return out


@pytest.mark.parametrize("seed", range(40))
@pytest.mark.parametrize("winding", [False, True])
def test_coverage(seed: int, winding: bool) -> None:
    edges, side, sub = outlines(seed), 16, 2 + seed % 3
    x0, y0, x1, y1 = BOX
    at = np.arange(side * sub) + 0.5
    grid = sampled(edges, x0 + (x1 - x0) * at / (side * sub), y0 + (y1 - y0) * at / (side * sub), "left", winding)
    expected = grid.reshape(side, sub, side, sub).sum(axis=(1, 3)) / (sub * sub)
    np.testing.assert_array_equal(G.coverage(edges, BOX, side, sub, winding=winding), expected)


@pytest.mark.parametrize("seed", range(40))
def test_raster(seed: int) -> None:
    edges, side, sub = outlines(seed), 16, 2
    unit = np.column_stack([edges[:, 0] / 100, edges[:, 1] / 80, edges[:, 2] / 100, edges[:, 3] / 80])
    at = (np.arange(side * sub) + 0.5) / (side * sub)
    expected = sampled(unit, at, at, "right", False).reshape(side, sub, side, sub).mean(axis=(1, 3))
    np.testing.assert_array_equal(kernels.raster(edges, BOX, side, sub), expected)


def thinned(mask: np.ndarray, rounds: int) -> np.ndarray:
    current = mask.copy()
    for _ in range(rounds):
        before = current
        for step in (0, 1):
            a = np.pad(current, 1)
            p = [a[:-2, 1:-1], a[:-2, 2:], a[1:-1, 2:], a[2:, 2:], a[2:, 1:-1], a[2:, :-2], a[1:-1, :-2], a[:-2, :-2]]
            count = np.sum(p, axis=0)
            turns = np.sum([~p[i] & p[(i + 1) % 8] for i in range(8)], axis=0)
            n, e, s, w = p[0], p[2], p[4], p[6]
            free = ~(n & e & s) & ~(e & s & w) if step == 0 else ~(n & e & w) & ~(n & s & w)
            current = current & ~((count >= 2) & (count <= 6) & (turns == 1) & free)
        if (before == current).all():
            break
    return current


@pytest.mark.parametrize("seed", range(40))
def test_thin(seed: int) -> None:
    noise = np.random.default_rng(seed).random((40, 33))
    solid = G.coverage(outlines(seed), BOX, 48, 1) > 0.5
    for mask in (noise > 0.3, solid):
        for rounds in (1, skeleton.ROUNDS):
            np.testing.assert_array_equal(kernels.thin(mask, rounds), thinned(mask, rounds))


@pytest.mark.parametrize("seed", range(20))
def test_away(seed: int) -> None:
    rng = np.random.default_rng(seed)
    cut, reference = rng.random((int(rng.integers(1, 300)), 2)), rng.random((int(rng.integers(1, 300)), 2))
    dx, dy = cut[:, 0:1] - reference[:, 0], cut[:, 1:2] - reference[:, 1]
    assert skeleton.away(cut, reference) == float(np.mean(np.sqrt((dx * dx + dy * dy).min(axis=1))))


def test_shapes_refused() -> None:
    with pytest.raises(ValueError, match="expected 4 columns"):
        kernels.coverage(np.zeros((3, 2)), BOX, 4, 2, False)
    with pytest.raises(ValueError, match="positive"):
        kernels.raster(np.zeros((3, 4)), BOX, 0, 2)
    for broken in (np.nan, np.inf):
        edge = np.array([[0.0, 0.0, 0.0, broken]])
        with pytest.raises(ValueError, match="finite"):
            kernels.coverage(edge, BOX, 4, 2, False)
        with pytest.raises(ValueError, match="finite"):
            kernels.raster(np.zeros((1, 4)), (0.0, 0.0, 1.0, broken), 4, 2)
        with pytest.raises(ValueError, match="finite"):
            kernels.nearest(np.zeros((1, 2)), edge[:, 2:])
    assert not G.coverage(G.edges_from_rings([]), BOX, 4, 2).any()
