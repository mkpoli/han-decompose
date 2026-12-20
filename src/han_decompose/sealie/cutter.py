"""Recursive stroke-grain part cutter, SQLite index, and Schema 2.0 exporter for Sealie."""

from __future__ import annotations

import collections
import hashlib
import io
import json
import sqlite3
import subprocess
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations_with_replacement
from pathlib import Path
from typing import Any

import numpy as np
from numpy.typing import NDArray

from .. import __version__, tsv
from .. import identifiers as I
from ..descriptions import name_components
from ..ids import ARITY, place, tokens
from ..schema import Json, validate
from .centerline import (
    SEALIE_UPEM,
    TARGET_EM,
    FloatArray,
    connected_pieces,
    parse_svg_strokes,
    stroke_bbox,
    svg_to_outline_glyph,
)
from .cluster import _gaussian_blur, rasterize_polylines

DEFAULT_SEALSOURCES_SUBPATH = Path("cache/ucd/SealSources.txt")

SLOT_LABELS: dict[str, tuple[str, ...]] = {
    "⿰": ("L", "R"),
    "⿱": ("T", "B"),
    "⿲": ("L", "M", "R"),
    "⿳": ("T", "M", "B"),
    "⿴": ("O", "I"),
    "⿵": ("O", "I"),
    "⿶": ("O", "I"),
    "⿷": ("O", "I"),
    "⿸": ("TL", "BR"),
    "⿹": ("TR", "BL"),
    "⿺": ("BL", "TR"),
    "⿻": ("A", "B"),
}

CANON: dict[str, str] = {
    "氵": "水", "扌": "手", "忄": "心", "⺖": "心", "亻": "人", "訁": "言", "釒": "金",
    "糹": "糸", "⺰": "糸", "飠": "食", "𩙿": "食", "⻠": "食", "⻊": "足", "𧾷": "足", "艹": "艸", "⺿": "艸",
    "⺾": "艸", "⺮": "竹", "𥫗": "竹", "礻": "示", "衤": "衣", "犭": "犬", "灬": "火",
    "刂": "刀", "辶": "辵", "⻌": "辵", "⻍": "辵", "阝": "阜", "⻖": "阜", "⻏": "邑", "𤣩": "玉",
    "王": "玉", "牜": "牛", "爫": "爪", "罒": "网", "⺲": "网", "⺫": "网", "𦍌": "羊", "攵": "攴",
    "耂": "老", "⻗": "雨", "⺼": "肉", "月": "肉", "𠂇": "又", "𣥂": "止", "𤴓": "疋",
    "⺇": "几", "𠘨": "几", "⺜": "冃",
}

_RASTER_SIZE = 48
_REVIEW_FILE = Path(__file__).with_name("pu_review.json")


def raster_vec(strokes: Sequence[FloatArray], indices: Sequence[int]) -> NDArray[np.float32]:
    """48x48 blurred centerline L2-normalized descriptor (aspect-normalized)."""
    if not indices:
        return np.zeros(_RASTER_SIZE * _RASTER_SIZE, dtype=np.float32)
    im = rasterize_polylines(strokes, indices, size=_RASTER_SIZE, margin=10, min_span=60.0)
    blurred = _gaussian_blur(im, sigma=1.6)
    vec = blurred.ravel()
    norm = float(np.linalg.norm(vec))
    return (vec / (norm + 1e-9)).astype(np.float32)


def load_seal_sources(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    """Parse UCD `SealSources.txt` into `(cp -> modern_han, cp -> radical)`."""
    modern: dict[str, str] = {}
    rad: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3 or not parts[0].startswith("U+"):
            continue
        cp = parts[0][2:]
        if parts[1] == "kSEAL_MCJK":
            val = parts[2].split()[0].removeprefix("U+")
            try:
                modern[cp] = chr(int(val, 16))
            except ValueError:
                continue
        elif parts[1] == "kSEAL_Rad":
            rad[cp] = parts[2]
    return modern, rad


def load_ids_table(path: Path) -> dict[str, list[str]]:
    """Load an IDS TSV (`han-ids.tsv` or BabelStone `IDS.TXT`) into `char -> [ids_expr, ...]`."""
    ids: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        ch = parts[1]
        exprs: list[str] = []
        for field in parts[2:]:
            for tok in field.split(" "):
                cleaned = tok.split("(")[0].split("[")[0].lstrip("^").rstrip("$")
                if cleaned:
                    exprs.append(cleaned)
        if exprs:
            ids[ch] = exprs
    return ids


IdsNode = str | tuple[str, list["IdsNode"]]


def parse_ids_expr(expr: str) -> IdsNode | None:
    """Parse a single IDS expression string into nested `(operator, children)` tuples."""
    try:
        toks = tokens(expr)
    except ValueError:
        return None
    if not toks:
        return None

    def rec(i: int) -> tuple[IdsNode, int]:
        c = toks[i]
        arity = ARITY.get(c)
        if arity is not None:
            kids: list[IdsNode] = []
            j = i + 1
            for _ in range(arity):
                node, j = rec(j)
                kids.append(node)
            return (c, kids), j
        return c, i + 1

    try:
        node, end = rec(0)
        return node if end == len(toks) else None
    except IndexError:
        return None


def _node_label(node: IdsNode, canonical: bool = True) -> str:
    if isinstance(node, str):
        return CANON.get(node, node) if canonical else node
    op, kids = node
    return op + "".join(_node_label(k, canonical=canonical) for k in kids)


def _normalize_export_text(expr: str) -> str | None:
    """Normalize an IDS expression or operand for Schema 2.0 export, or return None if unexportable."""
    try:
        toks = tokens(expr)
    except ValueError:
        return None
    out: list[str] = []
    for tok in toks:
        if tok in ARITY:
            out.append(tok)
            continue
        try:
            I.component_of(tok)
            out.append(tok)
            continue
        except ValueError:
            pass
        norm, unnamed = name_components(tok)
        if unnamed is not None:
            return None
        try:
            I.component_of(norm)
        except ValueError:
            return None
        out.append(norm)
    return "".join(out)


def _is_exportable_tree(expr: str, node: IdsNode) -> bool:
    if _normalize_export_text(expr) is None:
        return False
    if isinstance(node, tuple):
        for child in node[1]:
            if _normalize_export_text(_node_label(child, canonical=False)) is None:
                return False
    return True


def _first_tree(ch: str, ids_map: Mapping[str, Sequence[str]]) -> tuple[str | None, IdsNode | None]:
    for expr in ids_map.get(ch, ()):
        parsed = parse_ids_expr(expr)
        if isinstance(parsed, tuple) and _is_exportable_tree(expr, parsed):
            return expr, parsed
    return None, None


def review_ids_spine(modern: str, path: Sequence[int], ids_map: Mapping[str, Sequence[str]]) -> list[str]:
    """Return the exact IDS at each split leading to a reviewed 攴 occurrence."""
    node: IdsNode = modern
    spine: list[str] = []
    for index in path:
        if isinstance(node, str):
            _, expanded = _first_tree(node, ids_map)
            if expanded is None:
                return []
            node = expanded
        if isinstance(node, str) or not 0 <= index < len(node[1]):
            return []
        spine.append(_node_label(node, canonical=False))
        node = node[1][index]
    return spine if _node_label(node) == "攴" else []


def review_geometry(strokes: Sequence[FloatArray]) -> str:
    """Fingerprint the ordered, parsed centerlines to which review indices refer."""
    digest = hashlib.sha256()
    for points in strokes:
        digest.update(len(points).to_bytes(4, "little"))
        digest.update(points.astype("<f4", copy=False).tobytes())
    return digest.hexdigest()


@dataclass(frozen=True)
class _ReviewedPath:
    path: tuple[int, ...]
    spine: tuple[str, ...]
    strokes: tuple[int, ...] | None


def _reviewed_paths(
    glyph_strokes: Mapping[str, Sequence[FloatArray]],
    modern_by_cp: Mapping[str, str],
    ids_map: Mapping[str, Sequence[str]],
) -> dict[str, _ReviewedPath]:
    records = json.loads(_REVIEW_FILE.read_text(encoding="utf-8"))
    reviews: dict[str, _ReviewedPath] = {}
    for cp, record in records.items():
        if cp not in glyph_strokes:
            continue
        path = tuple(int(i) for i in record["path"].split("."))
        spine = tuple(review_ids_spine(modern_by_cp.get(cp, ""), path, ids_map))
        strokes = glyph_strokes[cp]
        if not spine or list(spine) != record["ids"] or review_geometry(strokes) != record["geometry"]:
            continue
        indices = record["strokes"]
        if indices is not None:
            if not indices or indices != sorted(set(indices)) or indices[0] < 0 or indices[-1] >= len(strokes):
                raise ValueError(f"Invalid reviewed stroke indices for U+{cp}")
            reviews[cp] = _ReviewedPath(path, spine, tuple(indices))
        else:
            reviews[cp] = _ReviewedPath(path, spine, None)
    return reviews


def _candidate_cuts_axis(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    axis: int,
    reverse: bool = False,
) -> list[tuple[list[int], list[int], float]]:
    pcs = connected_pieces(strokes, indices)
    if len(pcs) < 2:
        return []
    lo = [min(float(strokes[i][:, axis].min()) for i in c) for c in pcs]
    hi = [max(float(strokes[i][:, axis].max()) for i in c) for c in pcs]
    mid = [float(np.mean(np.concatenate([strokes[i][:, axis] for i in c]))) for c in pcs]
    order = np.argsort(mid)
    if reverse:
        order = order[::-1]
    out: list[tuple[list[int], list[int], float]] = []
    for k in range(1, len(order)):
        a_pcs = order[:k]
        b_pcs = order[k:]
        gap = (
            min(lo[int(i)] for i in a_pcs) - max(hi[int(i)] for i in b_pcs)
            if reverse
            else min(lo[int(i)] for i in b_pcs) - max(hi[int(i)] for i in a_pcs)
        )
        if gap > -110.0:
            a_idx = sorted(i for c in a_pcs for i in pcs[int(c)])
            b_idx = sorted(i for c in b_pcs for i in pcs[int(c)])
            out.append((a_idx, b_idx, float(gap)))
    return out


def _candidate_cuts_3(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    axis: int,
    reverse: bool = False,
) -> list[tuple[list[int], list[int], list[int], float]]:
    pcs = connected_pieces(strokes, indices)
    if len(pcs) < 3:
        return []
    lo = [min(float(strokes[i][:, axis].min()) for i in c) for c in pcs]
    hi = [max(float(strokes[i][:, axis].max()) for i in c) for c in pcs]
    mid = [float(np.mean(np.concatenate([strokes[i][:, axis] for i in c]))) for c in pcs]
    order = np.argsort(mid)
    if reverse:
        order = order[::-1]
    out: list[tuple[list[int], list[int], list[int], float]] = []
    n = len(order)
    for k1 in range(1, n - 1):
        for k2 in range(k1 + 1, n):
            a_pcs, b_pcs, c_pcs = order[:k1], order[k1:k2], order[k2:]
            if reverse:
                g1 = min(lo[int(i)] for i in a_pcs) - max(hi[int(i)] for i in b_pcs)
                g2 = min(lo[int(i)] for i in b_pcs) - max(hi[int(i)] for i in c_pcs)
            else:
                g1 = min(lo[int(i)] for i in b_pcs) - max(hi[int(i)] for i in a_pcs)
                g2 = min(lo[int(i)] for i in c_pcs) - max(hi[int(i)] for i in b_pcs)
            gap = min(g1, g2)
            if gap > -110.0:
                out.append((
                    sorted(i for c in a_pcs for i in pcs[int(c)]),
                    sorted(i for c in b_pcs for i in pcs[int(c)]),
                    sorted(i for c in c_pcs for i in pcs[int(c)]),
                    float(gap),
                ))
    return out


def _outer_score(box: tuple[float, float, float, float], op: str) -> float:
    x0, y0, x1, y1 = box
    span = (x1 - x0) + (y1 - y0)
    if op == "⿸":
        return -x0 + y1 + 0.3 * span
    if op == "⿹":
        return x1 + y1 + 0.3 * span
    if op == "⿺":
        return -x0 - y0 + 0.3 * span
    return span


def _candidate_cuts_surround(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    op: str,
) -> list[tuple[list[int], list[int], float]]:
    pcs = connected_pieces(strokes, indices)
    if len(pcs) < 2:
        return []
    scores = [_outer_score(stroke_bbox(strokes, c), op) for c in pcs]
    order = np.argsort(scores)[::-1]
    out: list[tuple[list[int], list[int], float]] = []
    for k in range(1, min(len(order), 4)):
        a_pcs = order[:k]
        b_pcs = order[k:]
        out.append((
            sorted(i for c in a_pcs for i in pcs[int(c)]),
            sorted(i for c in b_pcs for i in pcs[int(c)]),
            0.0,
        ))
    return out


def _constrained_partitions(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    op: str,
    child: int,
    mask: frozenset[int],
    extra: int,
    terminal: bool,
) -> list[tuple[list[list[int]], float]]:
    """Reserve the reviewed mask in its IDS branch and partition the remaining strokes in layout order."""
    if not mask.issubset(indices):
        return []
    others = [i for i in indices if i not in mask]
    arity = ARITY[op]
    boxes = {i: stroke_bbox(strokes, [i]) for i in indices}
    axis = 1 if op in ("⿱", "⿳") else 0
    axial = op in ("⿰", "⿲", "⿱", "⿳")
    if axial:
        others.sort(key=lambda i: boxes[i][axis] + boxes[i][axis + 2], reverse=axis == 1)
    else:
        others.sort(key=lambda i: _outer_score(boxes[i], op), reverse=True)
    candidates = []
    for bounds in combinations_with_replacement(range(len(others) + 1), arity - 1):
        edges = (0, *bounds, len(others))
        groups = [others[edges[k]:edges[k + 1]] for k in range(arity)]
        if (terminal and groups[child]) or len(groups[child]) < extra:
            continue
        groups[child].extend(mask)
        if not all(groups):
            continue
        gap = 0.0
        if axial:
            spatial_order = groups[::-1] if axis == 1 else groups
            gap = min(
                min(boxes[i][axis] for i in after) - max(boxes[i][axis + 2] for i in before)
                for before, after in zip(spatial_order, spatial_order[1:], strict=False)
            )
        candidates.append(([sorted(g) for g in groups], gap))
    return candidates


def _pick_best_split(
    strokes: Sequence[FloatArray],
    indices: Sequence[int],
    op: str,
    kids: Sequence[IdsNode],
    protos: Mapping[str, NDArray[np.float32]],
    review: _ReviewedPath | None = None,
    level: int = 0,
) -> tuple[list[list[int]], float, list[float]] | None:
    kid_labels = [_node_label(k) for k in kids]
    cands: list[tuple[list[list[int]], float]] = []
    if op == "⿰":
        cands = [([a, b], g) for a, b, g in _candidate_cuts_axis(strokes, indices, axis=0, reverse=False)]
    elif op == "⿱":
        cands = [([a, b], g) for a, b, g in _candidate_cuts_axis(strokes, indices, axis=1, reverse=True)]
    elif op == "⿲":
        cands = [([a, b, c], g) for a, b, c, g in _candidate_cuts_3(strokes, indices, axis=0, reverse=False)]
    elif op == "⿳":
        cands = [([a, b, c], g) for a, b, c, g in _candidate_cuts_3(strokes, indices, axis=1, reverse=True)]
    elif op in ("⿸", "⿹", "⿺", "⿵", "⿴", "⿶", "⿷"):
        cands = [([a, b], g) for a, b, g in _candidate_cuts_surround(strokes, indices, op)]
    if review is not None and review.strokes is not None:
        # Keep ordinary ink pieces wherever they admit the reviewed boundary.
        mask = frozenset(review.strokes)
        child = review.path[level]
        terminal = level + 1 == len(review.path)
        # Each deeper split needs at least one stroke per sibling of the reviewed branch.
        extra = sum(ARITY[expr[0]] - 1 for expr in review.spine[level + 1:])
        if terminal:
            cands = [(groups, gap) for groups, gap in cands if set(groups[child]) == mask]
        else:
            cands = [
                (groups, gap) for groups, gap in cands
                if mask.issubset(groups[child]) and len(groups[child]) >= len(mask) + extra
            ]
        if not cands:
            cands = _constrained_partitions(strokes, indices, op, child, mask, extra, terminal)
    if not cands:
        return None

    best_score = -1e9
    best: tuple[list[list[int]], float, list[float]] | None = None
    for groups, gap in cands:
        sim_sum = 0.0
        sim_cnt = 0
        sims: list[float] = []
        for g_idx, kl in zip(groups, kid_labels, strict=False):
            proto = protos.get(kl)
            if proto is not None:
                s = float(np.dot(raster_vec(strokes, g_idx), proto))
                sim_sum += s
                sim_cnt += 1
                sims.append(s)
            else:
                sims.append(0.5)
        avg_sim = sim_sum / sim_cnt if sim_cnt else 0.5
        score = avg_sim * 2.2 + min(gap, 40.0) / 100.0
        if score > best_score:
            best_score = score
            best = (groups, gap, sims)
    return best


@dataclass(frozen=True)
class SealieCut:
    """One extracted component cut from a Sealie glyph."""

    cp: str
    modern: str
    ids: str
    part: str
    raw_part: str
    seal_component: str
    path: tuple[int, ...]
    slot: str
    place: str
    depth: int
    parent: str
    ancestors: tuple[str, ...]
    strokes: tuple[int, ...]
    box: tuple[float, float, float, float]
    cut_gap: float
    proto_sim: float
    template_id: str | None
    tier: str  # "editorial" shared template, "reviewed" stroke mask, or "derived" recursive cut


def load_sealie_svgs(sealie_repo: Path, git_ref: str | None = None) -> dict[str, list[FloatArray]]:
    """Load `svg/U*.svg` from a Sealie checkout (or `git archive <git_ref> svg` when `git_ref` is set)."""
    glyph_strokes: dict[str, list[FloatArray]] = {}
    if git_ref is not None:
        raw_tar = subprocess.check_output(["git", "-C", str(sealie_repo), "archive", git_ref, "svg"])
        with tarfile.open(fileobj=io.BytesIO(raw_tar)) as tf:
            for member in tf.getmembers():
                if member.name.startswith("svg/U") and member.name.endswith(".svg"):
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    cp = member.name[5:-4]
                    glyph_strokes[cp] = parse_svg_strokes(extracted.read().decode("utf-8"))
        return glyph_strokes

    for svg_path in sorted((sealie_repo / "svg").glob("U*.svg")):
        cp = svg_path.stem[1:]
        glyph_strokes[cp] = parse_svg_strokes(svg_path.read_text(encoding="utf-8"))
    return glyph_strokes


def load_sealie_templates(sealie_repo: Path, git_ref: str | None = None) -> dict[str, list[tuple[str, list[int]]]]:
    """Load Sealie's curated `components/manifest.json` templates as `cp -> [(template_id, sorted_stroke_indices)]`."""
    if git_ref is not None:
        raw = subprocess.check_output(
            ["git", "-C", str(sealie_repo), "show", f"{git_ref}:components/manifest.json"],
            text=True,
        )
    else:
        manifest_path = sealie_repo / "components/manifest.json"
        if not manifest_path.exists():
            return {}
        raw = manifest_path.read_text(encoding="utf-8")
    data: Json = json.loads(raw)
    reg_by_cp: dict[str, list[tuple[str, list[int]]]] = {}
    for comp in data.get("components", []):
        tid = str(comp["id"])
        for inst in comp.get("instances", []):
            cp = str(inst["codepoint"]).removeprefix("U+")
            reg_by_cp.setdefault(cp, []).append((tid, sorted(int(i) for i in inst["path_indices_zero_based"])))
    return reg_by_cp


def _seal_ref_for(part: str, template_id: str | None, han_to_seal_cp: Mapping[str, str]) -> str:
    """Resolve a seal component identity (`u:3Dxxx` or `seal:<template_id>` or `u:<han>` fallback)."""
    if template_id is not None:
        return I.component("seal", template_id)
    if part in han_to_seal_cp:
        return I.component("u", han_to_seal_cp[part])
    if len(part) == 1:
        return I.component_of(part)
    if part[:1] in I.OPERATORS:
        norm = _normalize_export_text(part)
        return I.component("ids", norm if norm is not None else part)
    return I.component("seal", I.h8(part))


def extract_sealie_cuts(
    glyph_strokes: Mapping[str, Sequence[FloatArray]],
    modern_by_cp: Mapping[str, str],
    ids_map: Mapping[str, Sequence[str]],
    templates_by_cp: Mapping[str, Sequence[tuple[str, list[int]]]] | None = None,
    max_depth: int = 4,
    refinement_passes: int = 1,
) -> list[SealieCut]:
    """Run 2-pass recursive top-down stroke-grain extraction across Sealie glyphs."""
    reg_by_cp = templates_by_cp or {}

    # Build Han -> canonical standalone Seal codepoint map (lowest codepoint for determinism)
    han_to_seal_cp: dict[str, str] = {}
    for cp in sorted(glyph_strokes):
        ch = modern_by_cp.get(cp, "")
        if len(ch) == 1:
            lbl = CANON.get(ch, ch)
            han_to_seal_cp.setdefault(lbl, cp)
            han_to_seal_cp.setdefault(ch, cp)

    # Pass 1: seed prototypes from standalone Sealie glyphs
    proto_sums: dict[str, NDArray[np.float64]] = collections.defaultdict(
        lambda: np.zeros(_RASTER_SIZE * _RASTER_SIZE, dtype=np.float64)
    )
    for cp, st in glyph_strokes.items():
        ch = modern_by_cp.get(cp, "")
        if ch and st:
            lbl = CANON.get(ch, ch)
            proto_sums[lbl] += raster_vec(st, list(range(len(st))))
    protos: dict[str, NDArray[np.float32]] = {
        k: (v / (float(np.linalg.norm(v)) + 1e-9)).astype(np.float32) for k, v in proto_sums.items()
    }

    reviews = _reviewed_paths(glyph_strokes, modern_by_cp, ids_map)

    def run_pass(current_protos: Mapping[str, NDArray[np.float32]], apply_reviews: bool) -> list[SealieCut]:
        cuts: list[SealieCut] = []
        for cp in sorted(glyph_strokes):
            st = glyph_strokes[cp]
            ch = modern_by_cp.get(cp, "")
            if not ch or not st:
                continue
            expr, root_tree = _first_tree(ch, ids_map)
            if expr is None or not isinstance(root_tree, tuple):
                continue

            glyph_review = reviews.get(cp) if apply_reviews else None

            def recurse(
                node: IdsNode,
                indices: list[int],
                path_parts: tuple[int, ...],
                slot_parts: tuple[str, ...],
                ancestors: tuple[str, ...],
                depth: int,
                *,
                _cp: str = cp,
                _ch: str = ch,
                _expr: str = expr,
                _review: _ReviewedPath | None = glyph_review,
                _st: Sequence[FloatArray] = st,
            ) -> None:
                if depth > max_depth or not isinstance(node, tuple) or len(indices) < 2:
                    return
                op, kids = node
                constraint = None
                if (
                    _review is not None and _review.strokes is not None
                    and depth <= len(_review.path) and _review.path[:depth - 1] == path_parts
                ):
                    constraint = _review
                res = _pick_best_split(_st, indices, op, kids, current_protos, constraint, depth - 1)
                if res is None:
                    return
                groups, gap, sims = res
                s_labels = SLOT_LABELS.get(op, tuple(str(i) for i in range(len(kids))))
                for ci, (kid, g_idx, sim) in enumerate(zip(kids, groups, sims, strict=False)):
                    if not g_idx:
                        continue
                    part = _node_label(kid, canonical=True)
                    raw_part = _node_label(kid, canonical=False)
                    new_path = (*path_parts, ci)
                    if _review is not None and _review.strokes is None and _review.path == new_path:
                        continue
                    new_slot = (*slot_parts, s_labels[ci] if ci < len(s_labels) else str(ci))
                    bbox = stroke_bbox(_st, g_idx)

                    tmpl_id: str | None = None
                    for tid, tidx in reg_by_cp.get(_cp, ()):
                        if tidx == g_idx:
                            tmpl_id = tid
                            break

                    tier = "editorial" if tmpl_id is not None else "derived"
                    if constraint is not None and constraint.path == new_path and tmpl_id is None:
                        tier = "reviewed"
                    cuts.append(
                        SealieCut(
                            cp=_cp,
                            modern=_ch,
                            ids=_expr,
                            part=part,
                            raw_part=raw_part,
                            seal_component=_seal_ref_for(part, tmpl_id, han_to_seal_cp),
                            path=new_path,
                            slot="/".join(new_slot),
                            place=place(op, ci),
                            depth=depth,
                            parent=ancestors[-1] if ancestors else _ch,
                            ancestors=ancestors,
                            strokes=tuple(g_idx),
                            box=bbox,
                            cut_gap=round(gap, 2),
                            proto_sim=round(sim, 4),
                            template_id=tmpl_id,
                            tier=tier,
                        )
                    )

                    if depth < max_depth and len(g_idx) >= 2:
                        if isinstance(kid, tuple):
                            recurse(kid, g_idx, new_path, new_slot, (*ancestors, part), depth + 1)
                        elif isinstance(kid, str):
                            _, sub_tree = _first_tree(kid, ids_map)
                            if isinstance(sub_tree, tuple):
                                recurse(sub_tree, g_idx, new_path, new_slot, (*ancestors, part), depth + 1)

            recurse(root_tree, list(range(len(st))), (), (), (ch,), 1)
        return cuts

    cuts = run_pass(protos, apply_reviews=refinement_passes <= 0)
    for pass_index in range(refinement_passes):
        ref_sums: dict[str, NDArray[np.float64]] = collections.defaultdict(
            lambda: np.zeros(_RASTER_SIZE * _RASTER_SIZE, dtype=np.float64)
        )
        for cut in cuts:
            if cut.proto_sim >= 0.55 or cut.template_id is not None:
                weight = 2.0 if cut.template_id is not None else 1.0
                ref_sums[cut.part] += weight * raster_vec(glyph_strokes[cut.cp], cut.strokes)
        refined = dict(protos)
        for k, v in ref_sums.items():
            norm = float(np.linalg.norm(v))
            if norm > 1e-6:
                refined[k] = (v / norm).astype(np.float32)
        cuts = run_pass(refined, apply_reviews=pass_index + 1 == refinement_passes)
    return cuts


def build_sqlite(
    cuts: Sequence[SealieCut],
    db_path: Path,
    wrongness_by_cp: Mapping[str, float] | None = None,
    bold_gap_by_cp: Mapping[str, float] | None = None,
) -> Path:
    """Write extracted Sealie cuts into a queryable SQLite database."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    con = sqlite3.connect(db_path)
    con.execute(
        """
        CREATE TABLE cuts (
            id INTEGER PRIMARY KEY,
            cp TEXT NOT NULL,
            modern TEXT NOT NULL,
            ids TEXT NOT NULL,
            part TEXT NOT NULL,
            raw_part TEXT NOT NULL,
            seal_component TEXT NOT NULL,
            path TEXT NOT NULL,
            slot TEXT NOT NULL,
            place TEXT NOT NULL,
            depth INTEGER NOT NULL,
            parent TEXT NOT NULL,
            ancestors TEXT NOT NULL,
            strokes_json TEXT NOT NULL,
            n_strokes INTEGER NOT NULL,
            x0 REAL NOT NULL, y0 REAL NOT NULL, x1 REAL NOT NULL, y1 REAL NOT NULL,
            w REAL NOT NULL, h REAL NOT NULL, aspect REAL NOT NULL,
            cut_gap REAL NOT NULL,
            proto_sim REAL NOT NULL,
            glyph_wrongness REAL NOT NULL,
            glyph_bold_gap REAL NOT NULL,
            template_id TEXT,
            tier TEXT NOT NULL
        )
        """
    )
    wr = wrongness_by_cp or {}
    bg = bold_gap_by_cp or {}
    con.executemany(
        """
        INSERT INTO cuts (
            cp, modern, ids, part, raw_part, seal_component, path, slot, place, depth,
            parent, ancestors, strokes_json, n_strokes,
            x0, y0, x1, y1, w, h, aspect, cut_gap, proto_sim,
            glyph_wrongness, glyph_bold_gap, template_id, tier
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        [
            (
                c.cp,
                c.modern,
                c.ids,
                c.part,
                c.raw_part,
                c.seal_component,
                ".".join(str(p) for p in c.path),
                c.slot,
                c.place,
                c.depth,
                c.parent,
                "/".join(c.ancestors),
                json.dumps(list(c.strokes)),
                len(c.strokes),
                round(c.box[0], 2),
                round(c.box[1], 2),
                round(c.box[2], 2),
                round(c.box[3], 2),
                round(max(c.box[2] - c.box[0], 1.0), 2),
                round(max(c.box[3] - c.box[1], 1.0), 2),
                round(max(c.box[2] - c.box[0], 1.0) / max(c.box[3] - c.box[1], 1.0), 3),
                c.cut_gap,
                c.proto_sim,
                float(wr.get(c.cp, 0.0)),
                float(bg.get(c.cp, 30.0)),
                c.template_id,
                c.tier,
            )
            for c in cuts
        ],
    )
    con.execute("CREATE INDEX idx_part ON cuts(part)")
    con.execute("CREATE INDEX idx_seal_component ON cuts(seal_component)")
    con.execute("CREATE INDEX idx_cp ON cuts(cp)")
    con.execute("CREATE INDEX idx_tier ON cuts(tier)")
    con.commit()
    con.close()
    return db_path


def find_parts(
    db_path: Path,
    part_raw: str,
    *,
    aspect: float | None = None,
    parent: str | None = None,
    slot: str | None = None,
    tier: str | None = None,
    top: int = 20,
) -> list[dict[str, Any]]:
    """Query best-fitting Sealie component cuts from `sealie_parts.sqlite`."""
    part = CANON.get(part_raw, part_raw)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    clauses = ["part = ?"]
    params: list[object] = [part]
    if parent:
        clauses.append("parent = ?")
        params.append(parent)
    if slot:
        clauses.append("slot = ?")
        params.append(slot)
    if tier:
        clauses.append("tier = ?")
        params.append(tier)
    rows = [dict(r) for r in con.execute(f"SELECT * FROM cuts WHERE {' AND '.join(clauses)}", params).fetchall()]
    con.close()

    def score(row: dict[str, Any]) -> float:
        s = float(row["proto_sim"]) * 2.0
        if row["template_id"]:
            s += 0.35
        if aspect is not None:
            s -= abs(float(row["aspect"]) - aspect) * 0.8
        s -= min(float(row["glyph_wrongness"]), 20.0) * 0.03
        return s

    rows.sort(key=score, reverse=True)
    return rows[:top]


def _scale_box(box: tuple[float, float, float, float], upem: int = SEALIE_UPEM) -> list[float]:
    k = TARGET_EM / float(upem)
    return [round(v * k, 2) for v in box]


def export_han_decompose(
    out_dir: Path,
    glyph_strokes: Mapping[str, Sequence[FloatArray]],
    cuts: Sequence[SealieCut],
    modern_by_cp: Mapping[str, str],
    *,
    font_id: str = "sealie@1.4.0",
    design_id: str = "sealie",
    licence: str = "OFL-1.1",
    copyright_line: str = "Copyright (c) Sealie Contributors (https://github.com/iebb/sealie)",
    validate_output: bool = True,
) -> dict[str, int]:
    """Export Sealie centerlines, depth-1 cuts, and Han<->Seal `corresponds` rows in Schema 2.0."""
    out_dir.mkdir(parents=True, exist_ok=True)
    outlines_by_shard: dict[str, dict[str, Json]] = collections.defaultdict(dict)
    for cp in sorted(glyph_strokes):
        st = glyph_strokes[cp]
        if not st:
            continue
        sel = f"U+{cp}"
        outlines_by_shard[I.shard(sel)][sel] = svg_to_outline_glyph(st)

    # Group depth-1 cuts per glyph (clean non-overlapping partition of the root structure)
    cuts_by_cp: dict[str, list[SealieCut]] = collections.defaultdict(list)
    for cut in cuts:
        if cut.depth == 1:
            cuts_by_cp[cut.cp].append(cut)

    readings_by_shard: dict[str, list[Json]] = collections.defaultdict(list)
    drawn_by_shard: dict[str, dict[str, list[Json]]] = collections.defaultdict(dict)

    for cp, cp_cuts in sorted(cuts_by_cp.items()):
        sel = f"U+{cp}"
        sh = I.shard(sel)
        if sel not in outlines_by_shard[sh]:
            continue
        glyph_ref = I.glyph_id(font_id, sel)
        outline_glyph = outlines_by_shard[sh][sel]
        n_strokes = len(outline_glyph["contours"])
        raw_text = cp_cuts[0].ids
        if not raw_text or raw_text[0] not in I.OPERATORS:
            continue
        text = _normalize_export_text(raw_text)
        if text is None:
            continue
        structure = I.structure_id(text)
        # Split editorial template cuts vs derived recursive cuts cleanly
        all_editorial = all(c.tier == "editorial" for c in cp_cuts)
        method_name = "template" if all_editorial else "deal"

        cut_records: list[Json] = []
        claimed: set[int] = set()
        valid_reading = True
        for c in sorted(cp_cuts, key=lambda x: x.path):
            operand = _normalize_export_text(c.raw_part)
            if operand is None:
                valid_reading = False
                break
            try:
                cls_ref = I.component_of(operand)
            except ValueError:
                valid_reading = False
                break
            contours_sorted = sorted(set(c.strokes))
            if not contours_sorted or contours_sorted[-1] >= n_strokes or (claimed & set(contours_sorted)):
                valid_reading = False
                break
            claimed.update(contours_sorted)
            step = I.step(text, method_name, c.path)
            xs = [x for idx in contours_sorted for x in outline_glyph["contours"][idx][1][0::2]]
            ys = [y for idx in contours_sorted for y in outline_glyph["contours"][idx][1][1::2]]
            cut_box = [min(xs) / 100.0, min(ys) / 100.0, max(xs) / 100.0, max(ys) / 100.0]
            cut_rec: Json = {
                "id": I.cut_id(glyph_ref, [step]),
                "sig": I.sig(cls_ref, contours_sorted),
                "path": list(c.path),
                "place": c.place,
                "class": cls_ref,
                "contours": contours_sorted,
                "box": cut_box,
                "gap": round(c.cut_gap * TARGET_EM / float(SEALIE_UPEM), 2),
                "evidence": {"fit": round(c.proto_sim, 4)},
                "division": "machine" if c.tier == "derived" else c.tier,
                "status": "reviewed-right" if c.tier == "reviewed" else "accepted",
            }
            if c.seal_component != cls_ref:
                cut_rec["style"] = {
                    "member": c.seal_component,
                    "basis": "hand" if c.tier == "editorial" else "match",
                    "likeness": round(c.proto_sim, 4),
                    "tier": "reviewed" if c.tier == "editorial" else "machine",
                }
            cut_records.append(cut_rec)

        if not valid_reading or not cut_records:
            continue

        reading: Json = {
            "glyph": glyph_ref,
            "subject": I.component("u", cp),
            "layer": [],
            "structure": structure,
            "text": text,
            "tree": text,
            "method": {
                "name": method_name,
                "tool": "han-decompose.sealie",
                "version": __version__,
                "grain": "stroke",
            },
            "complete": len(claimed) == n_strokes,
            "chosen": True,
            "cuts": cut_records,
        }
        readings_by_shard[sh].append(reading)
        drawn_by_shard[sh][sel] = [
            {
                "structure": structure,
                "text": text,
                "form": text,
                "readings": [[]],
                "tier": "reviewed" if all_editorial else "machine",
                "first": True,
            }
        ]

    outlines_dir = out_dir / "outlines" / font_id
    cuts_dir = out_dir / "cuts" / font_id
    outlines_dir.mkdir(parents=True, exist_ok=True)
    cuts_dir.mkdir(parents=True, exist_ok=True)

    outline_shards_written = 0
    cut_shards_written = 0
    for sh, glyphs_map in sorted(outlines_by_shard.items()):
        outline_file: Json = {
            "format": "han-decompose/outlines@2.0",
            "font": font_id,
            "licence": licence,
            "copyright": copyright_line,
            "em": TARGET_EM,
            "q": 100,
            "glyphs": glyphs_map,
        }
        if validate_output:
            validate("outlines", outline_file)
        (outlines_dir / f"{sh}.json").write_text(
            json.dumps(outline_file, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        outline_shards_written += 1

        if sh in readings_by_shard:
            cut_file: Json = {
                "format": "han-decompose/cuts@2.0",
                "font": font_id,
                "design": design_id,
                "drawn": drawn_by_shard[sh],
                "readings": readings_by_shard[sh],
                "skipped": [],
            }
            if validate_output:
                validate("cuts", cut_file, outlines=outline_file)
            (cuts_dir / f"{sh}.json").write_text(
                json.dumps(cut_file, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            cut_shards_written += 1

    # Build components.tsv with `corresponds` rows (Seal u:3Dxxx / seal:... <-> Han u:XXXX)
    comp_rows: list[tsv.Row] = []
    seen_edges: set[tuple[str, str, str]] = set()
    # 1) Whole-character Seal <-> Han correspondences from UCD SealSources (tier: source)
    for cp in sorted(glyph_strokes):
        ch = modern_by_cp.get(cp, "")
        if len(ch) != 1:
            continue
        seal_ref = I.component("u", cp)
        han_ref = I.component_of(ch)
        edge = (seal_ref, "corresponds", han_ref)
        if edge not in seen_edges:
            seen_edges.add(edge)
            row: tsv.Row = {
                "component": seal_ref,
                "kind": "character",
                "text": I.written(seal_ref) or "",
                "relation": "corresponds",
                "target": han_ref,
                "basis": "ucd-sealsources-kSEAL_MCJK",
                "tier": "source",
            }
            if validate_output:
                validate("component", row)
            comp_rows.append(row)

    # 2) Component-level Seal <-> Han correspondences from editorial templates & derived recursive cuts
    for cut in cuts:
        if len(cut.part) != 1:
            continue
        han_ref = I.component_of(cut.part)
        if cut.seal_component == han_ref:
            continue
        edge = (cut.seal_component, "corresponds", han_ref)
        if edge in seen_edges:
            continue
        seen_edges.add(edge)
        kind_prefix, _ = I.split_component(cut.seal_component)
        row = {
            "component": cut.seal_component,
            "kind": "seal" if kind_prefix == "seal" else "character",
            "text": I.written(cut.seal_component) or "",
            "relation": "corresponds",
            "target": han_ref,
            "basis": "sealie-shared-template" if cut.tier == "editorial" else "sealie-recursive-cut",
            "tier": "editorial" if cut.tier == "editorial" else "derived",
        }
        if validate_output:
            validate("component", row)
        comp_rows.append(row)

    (out_dir / "components.tsv").write_text(tsv.write_table("components", comp_rows), encoding="utf-8")
    return {
        "glyphs": sum(len(g) for g in outlines_by_shard.values()),
        "outline_shards": outline_shards_written,
        "cut_shards": cut_shards_written,
        "readings": sum(len(r) for r in readings_by_shard.values()),
        "corresponds_rows": len(comp_rows),
    }
