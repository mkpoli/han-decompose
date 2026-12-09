"""Shape (512-dim HOG) + stroke-topology clustering for Sealie component cuts."""

from __future__ import annotations

import collections
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from .centerline import FloatArray, stroke_topology


def _gaussian_kernel1d(sigma: float, radius: int | None = None) -> NDArray[np.float32]:
    rad = max(1, int(round(3.0 * sigma))) if radius is None else radius
    x = np.arange(-rad, rad + 1, dtype=np.float32)
    k = np.exp(-0.5 * (x / sigma) ** 2)
    return np.asarray(k / k.sum(), dtype=np.float32)


def _gaussian_blur(im: NDArray[np.float32], sigma: float) -> NDArray[np.float32]:
    k = _gaussian_kernel1d(sigma)
    rad = len(k) // 2
    padded = np.pad(im, ((0, 0), (rad, rad)), mode="edge")
    tmp = np.zeros_like(im)
    for i, w in enumerate(k):
        tmp += float(w) * padded[:, i : i + im.shape[1]]
    padded2 = np.pad(tmp, ((rad, rad), (0, 0)), mode="edge")
    out = np.zeros_like(im)
    for i, w in enumerate(k):
        out += float(w) * padded2[i : i + im.shape[0], :]
    return out


def rasterize_polylines(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    size: int = 64,
    margin: int = 12,
    min_span: float = 40.0,
) -> NDArray[np.float32]:
    """Rasterize selected strokes into a `(size, size)` float32 image (aspect-normalized, pure numpy)."""
    im = np.zeros((size, size), dtype=np.float32)
    if not indices:
        return im
    pts_list = [strokes[i] for i in indices]
    all_pts = np.vstack(pts_list)
    lo = all_pts.min(axis=0)
    hi = all_pts.max(axis=0)
    span = np.maximum(hi - lo, min_span)
    ctr = (lo + hi) * 0.5
    scale = float(size - margin) / span
    half = size * 0.5
    for p in pts_list:
        q = (p - ctr) * scale + half
        q[:, 1] = size - q[:, 1]
        # Splat all vertices in one vectorized op
        vx = np.rint(q[:, 0]).astype(np.int32)
        vy = np.rint(q[:, 1]).astype(np.int32)
        vmask = (vx >= 0) & (vx < size) & (vy >= 0) & (vy < size)
        im[vy[vmask], vx[vmask]] = 1.0
        # Interpolate only segments longer than 1 pixel
        diffs = q[1:] - q[:-1]
        seg_lens = np.hypot(diffs[:, 0], diffs[:, 1])
        long_idx = np.flatnonzero(seg_lens > 1.0)
        if len(long_idx):
            for idx_s in long_idx:
                a = q[idx_s]
                b = q[idx_s + 1]
                steps = int(np.ceil(float(seg_lens[idx_s]) * 1.5)) + 1
                t = np.linspace(0.0, 1.0, steps, dtype=np.float32)
                xs = np.rint(a[0] + (b[0] - a[0]) * t).astype(np.int32)
                ys = np.rint(a[1] + (b[1] - a[1]) * t).astype(np.int32)
                mask = (xs >= 0) & (xs < size) & (ys >= 0) & (ys < size)
                im[ys[mask], xs[mask]] = 1.0
    return im


def part_hog(strokes: Sequence[FloatArray], indices: Sequence[int], size: int = 64) -> NDArray[np.float32]:
    """512-dim oriented-gradient descriptor on the component's normalized square box."""
    if size % 8 != 0:
        raise ValueError("HOG size must be a multiple of 8.")
    im = rasterize_polylines(strokes, indices, size=size, margin=12, min_span=40.0)
    f = _gaussian_blur(im, sigma=1.2)
    # 3x3 Sobel gradients (pure numpy)
    p = np.pad(f, 1, mode="edge")
    gx = (
        -p[:-2, :-2]
        + p[:-2, 2:]
        - 2.0 * p[1:-1, :-2]
        + 2.0 * p[1:-1, 2:]
        - p[2:, :-2]
        + p[2:, 2:]
    )
    gy = (
        -p[:-2, :-2]
        - 2.0 * p[:-2, 1:-1]
        - p[:-2, 2:]
        + p[2:, :-2]
        + 2.0 * p[2:, 1:-1]
        + p[2:, 2:]
    )
    mag = np.hypot(gx, gy)
    ang = np.mod(np.arctan2(gy, gx), np.pi)
    bins = np.clip((ang / np.pi * 8.0).astype(np.int32), 0, 7)
    cell = size // 8
    mag_c = mag.reshape(8, cell, 8, cell)
    bin_c = bins.reshape(8, cell, 8, cell)
    hist = np.zeros((8, 8, 8), dtype=np.float32)
    for b in range(8):
        hist[:, :, b] = (mag_c * (bin_c == b)).sum(axis=(1, 3))
    vec = hist.ravel()
    return (vec / (float(np.linalg.norm(vec)) + 1e-9)).astype(np.float32)


def _average_linkage_clusters(dist_mat: NDArray[np.float32], max_dist: float) -> list[list[int]]:
    """Exact agglomerative average-linkage clustering stopping at `max_dist`."""
    n = dist_mat.shape[0]
    if n == 0:
        return []
    if n == 1:
        return [[0]]

    clusters: dict[int, list[int]] = {i: [i] for i in range(n)}
    d = dist_mat.astype(np.float64).copy()
    np.fill_diagonal(d, np.inf)
    active = list(range(n))

    while len(active) > 1:
        sub = d[np.ix_(active, active)]
        flat_idx = int(np.argmin(sub))
        ai, aj = divmod(flat_idx, len(active))
        min_d = float(sub[ai, aj])
        if min_d > max_dist:
            break
        ci, cj = active[ai], active[aj]
        if ci > cj:
            ci, cj = cj, ci
        ni, nj = len(clusters[ci]), len(clusters[cj])
        for ck in active:
            if ck == ci or ck == cj:
                continue
            new_d = (ni * d[ci, ck] + nj * d[cj, ck]) / (ni + nj)
            d[ci, ck] = new_d
            d[ck, ci] = new_d
        clusters[ci].extend(clusters.pop(cj))
        active.remove(cj)

    return sorted((sorted(members) for members in clusters.values()), key=lambda m: (-len(m), m[0]))


@dataclass(frozen=True)
class ClusterSummary:
    """One shape cluster for a component across Sealie glyphs."""

    rank: int
    tag: str
    size: int
    cohesion: float
    medoid_index: int
    topologies: list[tuple[tuple[int, int, int, int], int]]
    member_indices: list[int]


@dataclass(frozen=True)
class ClusterResult:
    """Full shape + topology clustering report for one component."""

    part: str
    total: int
    threshold: float
    dominant_topology: tuple[int, int, int, int]
    dominant_topology_count: int
    clusters: list[ClusterSummary]
    knn_sim: list[float]
    topo_share: list[float]
    topologies: list[tuple[int, int, int, int]]


def analyze_part_clusters(
    part: str,
    items: Sequence[tuple[str, Sequence[int]]],
    svg_map: Mapping[str, Sequence[FloatArray]],
    max_dist: float = 0.42,
) -> ClusterResult:
    """Cluster `(codepoint, stroke_indices)` instances of `part` by 512-dim HOG cosine distance + topology."""
    n = len(items)
    if n == 0:
        raise ValueError(f"No cuts supplied for component {part!r}.")

    vecs = np.zeros((n, 512), dtype=np.float32)
    topos: list[tuple[int, int, int, int]] = []
    for i, (cp, idx) in enumerate(items):
        st = svg_map[cp]
        vecs[i] = part_hog(st, idx)
        topos.append(stroke_topology(st, idx))

    sim_mat = np.clip(vecs @ vecs.T, -1.0, 1.0)
    np.fill_diagonal(sim_mat, 1.0)
    dist_mat = np.maximum(0.0, 1.0 - sim_mat).astype(np.float32)
    np.fill_diagonal(dist_mat, 0.0)

    k_nn = min(6, n)
    sorted_sims = np.sort(sim_mat, axis=1)[:, ::-1]
    knn_sim = (
        [round(float(v), 3) for v in sorted_sims[:, 1:k_nn].mean(axis=1)]
        if n > 1
        else [1.0]
    )

    topo_counts = collections.Counter(topos)
    dom_topo, dom_cnt = topo_counts.most_common(1)[0]
    topo_share = [round(topo_counts[t] / n, 3) for t in topos]

    raw_clusters = _average_linkage_clusters(dist_mat, max_dist=max_dist)
    summaries: list[ClusterSummary] = []
    for rank, idxs in enumerate(raw_clusters, 1):
        sub_sim = sim_mat[np.ix_(idxs, idxs)]
        mean_sim = float(sub_sim.mean())
        medoid_local = int(np.argmax(sub_sim.mean(axis=1)))
        medoid_index = idxs[medoid_local]
        t_cnt = collections.Counter(topos[i] for i in idxs).most_common(2)
        if len(idxs) >= max(8, int(0.08 * n)) and mean_sim >= 0.65:
            tag = "CANONICAL"
        elif len(idxs) >= 3:
            tag = "MINOR/SUSPECT"
        else:
            tag = "OUTLIER"
        summaries.append(
            ClusterSummary(
                rank=rank,
                tag=tag,
                size=len(idxs),
                cohesion=round(mean_sim, 3),
                medoid_index=medoid_index,
                topologies=t_cnt,
                member_indices=idxs,
            )
        )

    return ClusterResult(
        part=part,
        total=n,
        threshold=max_dist,
        dominant_topology=dom_topo,
        dominant_topology_count=dom_cnt,
        clusters=summaries,
        knn_sim=knn_sim,
        topo_share=topo_share,
        topologies=topos,
    )
