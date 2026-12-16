#!/usr/bin/env -S uv run --with scikit-image,shapely,scipy,numpy,pillow,fonttools python
"""Benchmark clean-room overlapping stroke reconstruction across three suites:

1. The 25 archived 山 donors in ``lab/strokes/donor/donor-strokes-lab.json.gz``
   against all 8 archived disjoint methods (strict 1-to-1 stroke IoU and
   deletion IoU against Noto Sans CJK JP 2.004 original contours).
2. Artificially unioned variable Noto Sans & Noto Serif glyphs
   (十 土 木 大 口 日 田 永 豕), comparing disjoint tiling vs overlapping
   reconstruction (unguided and guided).
3. Real fused 豕 across static styles (Zhuque Fangsong, TW-Kai, KureedoFull,
   Nôm Na Tống, Plangothic P1), testing ``㇯`` subtraction of the middle ㇒
   without font-specific contour indices.

Writes JSON results and a self-contained visual SVG comparison report.
"""

from __future__ import annotations

import argparse
import gzip
import html
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from skimage.morphology import medial_axis

ROOT = Path(__file__).resolve().parent
LAB_ROOT = ROOT.parent
REPO_ROOT = LAB_ROOT.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(LAB_ROOT / "donor"))

import cut_donor_strokes as cds  # noqa: E402
import overlap_cut as oc  # noqa: E402

DEFAULT_FONT_DIR = REPO_ROOT.parent / "han-compose" / "cache" / "fonts"
if not DEFAULT_FONT_DIR.exists():
    # Worktree sits under <Area>/worktrees/<repo>-<topic>
    DEFAULT_FONT_DIR = REPO_ROOT.parent.parent / "han-compose" / "cache" / "fonts"

DONOR_LAB_GZ = LAB_ROOT / "donor" / "donor-strokes-lab.json.gz"

STROKE_COLORS = [
    "#e63946",
    "#1d70b8",
    "#2a9d8f",
    "#e9a000",
    "#7b2cbf",
    "#d65a31",
    "#0096c7",
    "#588157",
    "#c9184a",
    "#3a5a40",
    "#6d597a",
    "#b56576",
]


# ----------------------------------------------------------- font outline utils


def _flatten_cubic(
    p0: np.ndarray, p1: np.ndarray, p2: np.ndarray, p3: np.ndarray, steps: int = 12
) -> list[tuple[float, float]]:
    ts = np.linspace(0.0, 1.0, steps + 1)[1:]
    u = 1.0 - ts
    pts = (
        (u**3)[:, None] * p0
        + (3 * u**2 * ts)[:, None] * p1
        + (3 * u * ts**2)[:, None] * p2
        + (ts**3)[:, None] * p3
    )
    return [(float(x), float(y)) for x, y in pts]


def _flatten_quad(
    p0: np.ndarray, p1: np.ndarray, p2: np.ndarray, steps: int = 10
) -> list[tuple[float, float]]:
    ts = np.linspace(0.0, 1.0, steps + 1)[1:]
    u = 1.0 - ts
    pts = (u**2)[:, None] * p0 + (2 * u * ts)[:, None] * p1 + (ts**2)[:, None] * p2
    return [(float(x), float(y)) for x, y in pts]


def glyph_contours_as_polygons(
    font_path: Path,
    char: str,
    wght: float | None = None,
) -> list[Polygon]:
    """Read a glyph's raw contours as Shapely Polygons in 1000-upm coordinates.

    Handles both CFF/cubic and TrueType/quadratic curves, keeping overlapping
    contours separate (the font's own contour grain).
    """
    tt = TTFont(font_path)
    try:
        upem = tt["head"].unitsPerEm
        scale = 1000.0 / upem
        cmap = tt.getBestCmap()
        cp = ord(char)
        if cp not in cmap:
            return []
        gname = cmap[cp]
        loc = {"wght": wght} if (wght is not None and "fvar" in tt) else None
        gset = tt.getGlyphSet(location=loc) if loc else tt.getGlyphSet()
        rec = DecomposingRecordingPen(gset)
        tpen = TransformPen(rec, (scale, 0, 0, scale, 0, 0))
        gset[gname].draw(tpen)
    finally:
        tt.close()

    contours: list[list[tuple[float, float]]] = []
    curr: list[tuple[float, float]] = []
    start: tuple[float, float] | None = None
    last = np.array([0.0, 0.0])

    for cmd, args in rec.value:
        if cmd == "moveTo":
            pt = (float(args[0][0]), float(args[0][1]))
            curr = [pt]
            start = pt
            last = np.array(pt)
        elif cmd == "lineTo":
            pt = (float(args[0][0]), float(args[0][1]))
            curr.append(pt)
            last = np.array(pt)
        elif cmd == "curveTo":
            p1, p2, p3 = (np.array(a, dtype=float) for a in args)
            curr.extend(_flatten_cubic(last, p1, p2, p3))
            last = p3
        elif cmd == "qCurveTo":
            pts = list(args)
            if pts[-1] is None:
                # All off-curve points: close with implied midpoints.
                off = [np.array(p, dtype=float) for p in pts[:-1]]
                first_on = 0.5 * (off[-1] + off[0])
                curr = [(float(first_on[0]), float(first_on[1]))]
                start = curr[0]
                last = first_on
                for i in range(len(off)):
                    p_off = off[i]
                    p_on = 0.5 * (off[i] + off[(i + 1) % len(off)])
                    curr.extend(_flatten_quad(last, p_off, p_on))
                    last = p_on
            else:
                for i in range(len(pts) - 1):
                    p_off = np.array(pts[i], dtype=float)
                    if i == len(pts) - 2:
                        p_on = np.array(pts[-1], dtype=float)
                    else:
                        p_on = 0.5 * (p_off + np.array(pts[i + 1], dtype=float))
                    curr.extend(_flatten_quad(last, p_off, p_on))
                    last = p_on
        elif cmd in ("closePath", "endPath"):
            if start is not None and len(curr) >= 3:
                curr.append(start)
                contours.append(curr)
            curr = []
            start = None

    # Pair counter holes with their enclosing positive contours using signed area.
    # Positive winding depends on CFF vs TrueType, so determine by containment:
    # a ring strictly enclosed by an odd number of larger rings is a hole.
    raw_polys: list[Polygon] = []
    for ring in contours:
        poly = Polygon(ring).buffer(0)
        if not poly.is_empty and poly.area > 1.0:
            if poly.geom_type == "Polygon":
                raw_polys.append(poly)
            else:
                for g in getattr(poly, "geoms", []):
                    if g.geom_type == "Polygon" and g.area > 1.0:
                        raw_polys.append(g)

    # Sort largest area first so enclosing rings precede holes.
    raw_polys.sort(key=lambda p: p.area, reverse=True)
    used_as_hole: set[int] = set()
    final_polys: list[Polygon] = []
    for i, outer in enumerate(raw_polys):
        if i in used_as_hole:
            continue
        # Only subtract immediate holes (nested depth == 1) when an outer contour
        # actually wraps a counter (e.g., fused 口 or static fonts).
        # In variable Noto Sans/Serif, overlapping stroke contours are NOT holes
        # (neither fully encloses the other).
        holes = []
        for j in range(i + 1, len(raw_polys)):
            if j in used_as_hole:
                continue
            cand = raw_polys[j]
            if outer.contains(cand.representative_point()) and outer.intersection(cand).area > 0.98 * cand.area:
                # Check if cand is enclosed by another smaller ring inside outer.
                depth = sum(
                    1
                    for k in range(i + 1, j)
                    if k not in used_as_hole
                    and raw_polys[k].intersection(cand).area > 0.98 * cand.area
                )
                if depth % 2 == 0:
                    holes.append(cand)
                    used_as_hole.add(j)
        if holes:
            cut = outer.difference(unary_union(holes)).buffer(0)
            if cut.geom_type == "Polygon" and not cut.is_empty:
                final_polys.append(cut)
            else:
                for g in getattr(cut, "geoms", []):
                    if g.geom_type == "Polygon" and not g.is_empty:
                        final_polys.append(g)
        else:
            final_polys.append(outer)

    return final_polys


def cmds_to_polygon(contours: list[list[list[Any]]]) -> BaseGeometry:
    """Convert donor-strokes-lab.json command lists to a Shapely geometry."""
    polys: list[Polygon] = []
    for ring in contours:
        pts: list[tuple[float, float]] = []
        for cmd in ring:
            op = cmd[0]
            if op in ("M", "L"):
                pts.append((float(cmd[1]), float(cmd[2])))
            elif op == "C" and len(pts) > 0:
                p0 = np.array(pts[-1], dtype=float)
                p1 = np.array([float(cmd[1]), float(cmd[2])])
                p2 = np.array([float(cmd[3]), float(cmd[4])])
                p3 = np.array([float(cmd[5]), float(cmd[6])])
                pts.extend(_flatten_cubic(p0, p1, p2, p3, steps=8))
            elif op == "Q" and len(pts) > 0:
                p0 = np.array(pts[-1], dtype=float)
                p1 = np.array([float(cmd[1]), float(cmd[2])])
                p2 = np.array([float(cmd[3]), float(cmd[4])])
                pts.extend(_flatten_quad(p0, p1, p2, steps=8))
        if len(pts) >= 3:
            p = Polygon(pts).buffer(0)
            if not p.is_empty and p.area > 0.5:
                polys.append(p)
    if not polys:
        return Polygon()
    # Handle holes via even-odd / containment (same as glyph_contours_as_polygons).
    polys.sort(key=lambda p: p.area, reverse=True)
    result = Polygon()
    for p in polys:
        if result.is_empty:
            result = p
        elif result.intersection(p).area > 0.95 * p.area:
            result = result.difference(p).buffer(0)
        else:
            result = unary_union([result, p]).buffer(0)
    return result


def centerline_of_polygon(poly: BaseGeometry, raster_size: int = 160) -> np.ndarray:
    """Extract ordered connected medial-axis chains of a stroke polygon (glyph coords).

    Traces 8-connected skeleton chains rather than returning raw row-major pixels,
    so multi-sided contours (e.g. Noto Sans 口/日/田) never create false chords
    across empty counters when resampled.
    """
    if poly.is_empty or poly.area <= 0:
        return np.zeros((0, 2), dtype=float)
    box = poly.bounds
    span = max(box[2] - box[0], box[3] - box[1], 1e-3)
    scale = raster_size / span
    mask, pad = oc.rasterise_polygon(poly, box, scale)
    skel = medial_axis(mask, rng=0)
    rr, cc = np.nonzero(skel)
    if len(rr) == 0:
        c = poly.centroid
        return np.array([[c.x, c.y]])
    px_set = set(zip(rr.tolist(), cc.tolist(), strict=False))
    visited: set[tuple[int, int]] = set()
    ordered: list[np.ndarray] = []
    endpoints = [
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
    for start in endpoints + list(px_set):
        if start in visited:
            continue
        chain = oc._trace_chain(start, px_set, visited)
        if ordered:
            ordered.append(np.array([[np.nan, np.nan]]))
        ordered.append(oc.px_to_glyph(np.asarray(chain, dtype=float), box, scale, pad))
    return np.vstack(ordered) if ordered else np.zeros((0, 2), dtype=float)


def disjoint_baseline(ink: BaseGeometry, guides: list[np.ndarray], raster_size: int = 384) -> list[BaseGeometry]:
    """Disjoint Voronoi-to-guide tiling baseline (mirrors lab_donor_strokes.finish)."""
    from scipy.spatial import cKDTree

    ink = ink.buffer(0)
    if ink.is_empty or not guides:
        return []
    box = ink.bounds
    span = max(box[2] - box[0], box[3] - box[1], 1e-3)
    scale = raster_size / span
    mask, pad = oc.rasterise_polygon(ink, box, scale)
    rr, cc = np.nonzero(mask)
    px = np.column_stack([rr, cc]).astype(float)

    g_px = []
    for g in guides:
        rs = oc._resample_polyline(oc.glyph_to_px(g, box, scale, pad), step=1.5)
        g_px.append(rs[~np.isnan(rs[:, 0])] if len(rs) else rs)
    all_pts = np.vstack([g for g in g_px if len(g) > 0])
    owners = np.concatenate([np.full(len(g), i + 1, dtype=np.int32) for i, g in enumerate(g_px) if len(g) > 0])
    _, nearest = cKDTree(all_pts).query(px)
    labels = np.zeros(mask.shape, dtype=np.int32)
    labels[rr, cc] = owners[nearest]

    out: list[BaseGeometry] = []
    taken: BaseGeometry | None = None
    for idx in range(len(guides)):
        reg = oc.mask_to_polygon(labels == (idx + 1), box, scale, pad)
        if not reg.is_empty:
            reg = reg.buffer(1.2 / scale, join_style=2).intersection(ink).buffer(0)
            if taken is not None:
                reg = reg.difference(taken).buffer(0)
            if not reg.is_empty:
                taken = reg if taken is None else unary_union([taken, reg]).buffer(0)
        out.append(reg)
    return out


# ------------------------------------------------------------------ SVG helpers


def poly_to_svg_d(geom: BaseGeometry) -> str:
    """Convert Shapely Polygon/MultiPolygon (y-up) to SVG path `d` (y-down, 0..1000)."""
    if geom.is_empty:
        return ""
    polys = [geom] if geom.geom_type == "Polygon" else list(getattr(geom, "geoms", []))
    parts: list[str] = []
    for p in polys:
        if p.geom_type != "Polygon" or p.is_empty:
            continue
        for ring in [p.exterior, *p.interiors]:
            coords = list(ring.coords)
            if len(coords) < 3:
                continue
            segs = [f"M{coords[0][0]:.1f},{900.0 - coords[0][1]:.1f}"]
            for x, y in coords[1:-1]:
                segs.append(f"L{x:.1f},{900.0 - y:.1f}")
            segs.append("Z")
            parts.append("".join(segs))
    return " ".join(parts)


def render_svg_panel(
    strokes: list[BaseGeometry],
    backdrop: BaseGeometry | None = None,
    viewbox: str = "0 0 1000 1000",
    alpha: float = 0.62,
    size: int = 120,
) -> str:
    """Render overlapping strokes with alpha so shared ink at joins is clearly visible."""
    elems: list[str] = []
    if backdrop is not None and not backdrop.is_empty:
        elems.append(
            f'<path d="{poly_to_svg_d(backdrop)}" fill="#e5e7eb" fill-rule="evenodd" opacity="0.45"/>'
        )
    for idx, poly in enumerate(strokes):
        if poly.is_empty:
            continue
        col = STROKE_COLORS[idx % len(STROKE_COLORS)]
        elems.append(
            f'<path d="{poly_to_svg_d(poly)}" fill="{col}" fill-rule="evenodd" '
            f'fill-opacity="{alpha:.2f}" />'
        )
    return (
        f'<svg viewBox="{viewbox}" width="{size}" height="{size}" '
        'class="glyph">'
        + "".join(elems)
        + "</svg>"
    )


def tight_viewbox(geom: BaseGeometry, pad: float = 40.0) -> str:
    if geom.is_empty:
        return "0 0 1000 1000"
    minx, miny, maxx, maxy = geom.bounds
    y0 = 900.0 - maxy - pad
    x0 = minx - pad
    w = (maxx - minx) + 2 * pad
    h = (maxy - miny) + 2 * pad
    s = max(w, h, 100.0)
    cx = x0 + w / 2
    cy = y0 + h / 2
    return f"{cx - s / 2:.1f} {cy - s / 2:.1f} {s:.1f} {s:.1f}"


# ----------------------------------------------------------- Benchmark 1: 山25


def run_benchmark_donors(font_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compare our 9th method against all 8 archived methods on the 25 山 donors."""
    noto_sans = font_dir / "NotoSansCJKjp-VF-2.004.ttf"
    with gzip.open(DONOR_LAB_GZ, "rt") as f:
        lab = json.load(f)

    # Load KanjiVG 山 stroke centerlines from the tracked archived SVG (offline-safe).
    import xml.etree.ElementTree as ET

    tracked_shan = LAB_ROOT / "donor" / "stroke-paths" / "山.svg"
    if tracked_shan.exists():
        text = tracked_shan.read_text(encoding="utf-8")
        if "xmlns:kvg" not in text.split("<svg", 1)[1].split(">", 1)[0]:
            text = text.replace("<svg ", '<svg xmlns:kvg="http://kanjivg.tagaini.net" ', 1)
        kvg_shan = ET.fromstring(text)
    else:
        kvg_shan = cds.kvg_svg("山")
    shan_guides_raw = [
        cds.sample_stroke(el.attrib["d"])
        for el in kvg_shan.iter("{http://www.w3.org/2000/svg}path")
        if "d" in el.attrib
    ]

    method_keys = [m["key"] for m in lab["methods"]]
    scores: dict[str, list[dict[str, float]]] = {k: [] for k in method_keys}
    scores["overlap_guided"] = []
    scores["overlap_unguided"] = []

    visuals: list[dict[str, Any]] = []
    wins_vs_neckcut_stroke = 0
    wins_vs_neckcut_del = 0

    for entry in lab["entries"]:
        ch = entry["char"]
        # Find the 山 part in the archived entry.
        shan_by_method: dict[str, list[BaseGeometry]] = {}
        for m in entry["methods"]:
            for part in m["parts"]:
                if "山" in part["leaf"]:
                    shan_by_method[m["key"]] = [cmds_to_polygon(st["path"]) for st in part["strokes"]]
                    break
        if "neckcut" not in shan_by_method:
            continue

        # Reconstruct the exact 山 ink silhouette from the archived method union.
        shan_ink = unary_union(shan_by_method["neckcut"]).buffer(0)

        # Ground-truth overlapping contours from Noto Sans CJK JP VF wght=400.
        raw_contours = glyph_contours_as_polygons(noto_sans, ch, wght=400.0)
        shan_contours = [
            c for c in raw_contours if c.intersection(shan_ink).area > 0.70 * c.area
        ]
        # Noto Sans draws 山 as 4 contours (center ㇑, left ㇑, bottom ㇐, right ㇑).
        # Group left ㇑ + bottom ㇐ into the ㇄ stroke to match the 3 KanjiVG strokes (㇑ ㇄ ㇑).
        fitted_guides = cds.fit(shan_guides_raw, shan_ink.bounds)
        gt_groups: list[list[BaseGeometry]] = [[], [], []]
        for c in shan_contours:
            c_line = centerline_of_polygon(c, raster_size=96)
            c_line = c_line[~np.isnan(c_line[:, 0])] if len(c_line) else c_line
            if len(c_line) == 0:
                continue
            best_g = min(
                range(3),
                key=lambda gi: float(
                    np.mean(
                        np.min(
                            np.hypot(
                                c_line[:, None, 0] - fitted_guides[gi][None, :, 0],
                                c_line[:, None, 1] - fitted_guides[gi][None, :, 1],
                            ),
                            axis=1,
                        )
                    )
                ),
            )
            gt_groups[best_g].append(c)
        gt_strokes = [unary_union(g).buffer(0) for g in gt_groups if g]
        if len(gt_strokes) != 3:
            continue

        # Score all 8 archived methods.
        for mk in method_keys:
            m_metrics = oc.one_to_one_stroke_metrics(shan_by_method[mk], gt_strokes)
            scores[mk].append(m_metrics)

        # Score our 9th method: guided & unguided!
        res_guided = oc.extract_strokes_guided(shan_ink, fitted_guides, raster_size=384)
        g_metrics = oc.one_to_one_stroke_metrics([s.polygon for s in res_guided.strokes], gt_strokes)
        g_metrics["union_fidelity"] = res_guided.union_fidelity
        g_metrics["overlap_ratio"] = res_guided.overlap_ratio
        scores["overlap_guided"].append(g_metrics)

        res_unguided = oc.extract_strokes_unguided(shan_ink, raster_size=384, join_elbows=False)
        u_metrics = oc.one_to_one_stroke_metrics([s.polygon for s in res_unguided.strokes], gt_strokes)
        u_metrics["union_fidelity"] = res_unguided.union_fidelity
        u_metrics["overlap_ratio"] = res_unguided.overlap_ratio
        scores["overlap_unguided"].append(u_metrics)

        nc = scores["neckcut"][-1]
        if g_metrics["mean_stroke_iou"] > nc["mean_stroke_iou"]:
            wins_vs_neckcut_stroke += 1
        if g_metrics["mean_deletion_iou"] > nc["mean_deletion_iou"]:
            wins_vs_neckcut_del += 1

        vb = tight_viewbox(shan_ink, pad=30.0)
        visuals.append(
            {
                "char": ch,
                "gt_svg": render_svg_panel(gt_strokes, viewbox=vb),
                "neckcut_svg": render_svg_panel(shan_by_method["neckcut"], viewbox=vb),
                "overlap_svg": render_svg_panel([s.polygon for s in res_guided.strokes], viewbox=vb),
                "neckcut_iou": nc["mean_stroke_iou"],
                "neckcut_del": nc["mean_deletion_iou"],
                "unguided_svg": render_svg_panel([s.polygon for s in res_unguided.strokes], viewbox=vb),
                "unguided_iou": u_metrics["mean_stroke_iou"],
                "unguided_del": u_metrics["mean_deletion_iou"],
                "overlap_iou": g_metrics["mean_stroke_iou"],
                "overlap_del": g_metrics["mean_deletion_iou"],
            }
        )

    summary = {}
    for mk, rows in scores.items():
        if not rows:
            continue
        summary[mk] = {
            "n": len(rows),
            "mean_stroke_iou": round(float(np.mean([r["mean_stroke_iou"] for r in rows])), 4),
            "mean_deletion_iou": round(float(np.mean([r["mean_deletion_iou"] for r in rows])), 4),
            "union_fidelity": round(float(np.mean([r.get("union_fidelity", 1.0) for r in rows])), 4),
            "overlap_ratio": round(float(np.mean([r.get("overlap_ratio", 0.0) for r in rows])), 4),
        }
    summary["_meta"] = {
        "evaluated": len(scores["overlap_guided"]),
        "wins_vs_neckcut_stroke": wins_vs_neckcut_stroke,
        "wins_vs_neckcut_del": wins_vs_neckcut_del,
    }
    return summary, visuals


# ---------------------------------------------- Benchmark 2: Artificially fused


def run_benchmark_fused_noto(font_dir: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Artificially union Noto Sans & Noto Serif contours and recover strokes."""
    chars = list("十土木大口日田永豕")
    faces = [
        ("Noto Sans CJK JP 400", font_dir / "NotoSansCJKjp-VF-2.004.ttf", 400.0),
        ("Noto Serif CJK JP 400", font_dir / "NotoSerifCJKjp-VF-2.003.ttf", 400.0),
    ]
    out: dict[str, Any] = {}
    visuals: list[dict[str, Any]] = []

    for face_name, fpath, wght in faces:
        rows = []
        for ch in chars:
            gt_contours = glyph_contours_as_polygons(fpath, ch, wght=wght)
            if len(gt_contours) < 2:
                continue
            fused_ink = unary_union(gt_contours).buffer(0)
            guides = [centerline_of_polygon(c, raster_size=128) for c in gt_contours]

            disjoint_polys = disjoint_baseline(fused_ink, guides, raster_size=384)
            m_disjoint = oc.one_to_one_stroke_metrics(disjoint_polys, gt_contours)

            res_g = oc.extract_strokes_guided(fused_ink, guides, raster_size=384)
            m_guided = oc.one_to_one_stroke_metrics([s.polygon for s in res_g.strokes], gt_contours)

            res_u = oc.extract_strokes_unguided(fused_ink, raster_size=384, join_elbows=False)
            m_unguided = oc.one_to_one_stroke_metrics([s.polygon for s in res_u.strokes], gt_contours)

            row = {
                "char": ch,
                "gt_count": len(gt_contours),
                "disjoint_iou": round(m_disjoint["mean_stroke_iou"], 4),
                "disjoint_del": round(m_disjoint["mean_deletion_iou"], 4),
                "guided_iou": round(m_guided["mean_stroke_iou"], 4),
                "guided_del": round(m_guided["mean_deletion_iou"], 4),
                "unguided_count": len(res_u.strokes),
                "unguided_iou": round(m_unguided["mean_stroke_iou"], 4),
                "unguided_del": round(m_unguided["mean_deletion_iou"], 4),
                "overlap_ratio": round(res_g.overlap_ratio, 4),
                "union_fidelity": round(res_g.union_fidelity, 4),
            }
            rows.append(row)

            vb = tight_viewbox(fused_ink, pad=40.0)
            visuals.append(
                {
                    "face": face_name,
                    "char": ch,
                    "gt_svg": render_svg_panel(gt_contours, viewbox=vb),
                    "disjoint_svg": render_svg_panel(disjoint_polys, viewbox=vb),
                    "guided_svg": render_svg_panel([s.polygon for s in res_g.strokes], viewbox=vb),
                    "unguided_svg": render_svg_panel([s.polygon for s in res_u.strokes], viewbox=vb),
                    "row": row,
                }
            )

        out[face_name] = {
            "chars": rows,
            "mean_disjoint_iou": round(float(np.mean([r["disjoint_iou"] for r in rows])), 4),
            "mean_disjoint_del": round(float(np.mean([r["disjoint_del"] for r in rows])), 4),
            "mean_guided_iou": round(float(np.mean([r["guided_iou"] for r in rows])), 4),
            "mean_guided_del": round(float(np.mean([r["guided_del"] for r in rows])), 4),
            "mean_unguided_iou": round(float(np.mean([r["unguided_iou"] for r in rows])), 4),
            "mean_unguided_del": round(float(np.mean([r["unguided_del"] for r in rows])), 4),
        }
    return out, visuals


# ----------------------------------------- Benchmark 3: Static fused 豕 (㇯)


def run_benchmark_static_pig(font_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Test 豕 stroke decomposition & middle-㇒ subtraction across static styles."""
    noto_sans = font_dir / "NotoSansCJKjp-VF-2.004.ttf"
    noto_pig = glyph_contours_as_polygons(noto_sans, "豕", wght=400.0)
    noto_ink = unary_union(noto_pig).buffer(0)
    noto_guides = [centerline_of_polygon(c, raster_size=128) for c in noto_pig]

    # Identify the middle ㇒ stroke in Noto 豕: left-sloping stroke in the middle third of y.
    # Specifically, among the 3 left-sweeping strokes (㇒) attached to the curved spine,
    # it is the middle one by centroid y.
    # Let's select strokes whose centroid x < 520 and span > 150, sorted by centroid y descending.
    left_sweeps = [
        (i, c.centroid.y)
        for i, c in enumerate(noto_pig)
        if c.centroid.x < 520 and (c.bounds[2] - c.bounds[0]) > 120 and (c.bounds[3] - c.bounds[1]) > 100
    ]
    left_sweeps.sort(key=lambda t: t[1], reverse=True)
    # 豕 has 3 left sweeps (top, middle, bottom); pick the middle one.
    mid_sweep_idx = left_sweeps[1][0] if len(left_sweeps) >= 2 else 0

    static_faces = [
        ("Zhuque Fangsong", font_dir / "ZhuqueFangsong-v0.212-Regular.ttf"),
        ("TW-Kai (Regular)", font_dir / "TW-Kai.ttf"),
        ("KureedoFull (WenKai)", font_dir / "KureedoFull-Regular.ttf"),
        ("Nôm Na Tống (Woodblock)", font_dir / "NomNaTong-Regular-5.20.ttf"),
        ("Plangothic P1", font_dir / "PlangothicP1-Regular.ttf"),
    ]

    summary: list[dict[str, Any]] = []
    visuals: list[dict[str, Any]] = []
    n_box = noto_ink.bounds

    for name, fpath in static_faces:
        if not fpath.exists():
            continue
        contours = glyph_contours_as_polygons(fpath, "豕", wght=None)
        if not contours:
            continue
        ink = unary_union(contours).buffer(0)
        t_box = ink.bounds

        # Affine-fit Noto 豕 guides into this face's bounding box.
        sx = (t_box[2] - t_box[0]) / max(n_box[2] - n_box[0], 1e-3)
        sy = (t_box[3] - t_box[1]) / max(n_box[3] - n_box[1], 1e-3)
        fitted_guides = [
            np.column_stack([(g[:, 0] - n_box[0]) * sx + t_box[0], (g[:, 1] - n_box[1]) * sy + t_box[1]])
            for g in noto_guides
        ]

        res_g = oc.extract_strokes_guided(ink, fitted_guides, raster_size=384)
        res_u = oc.extract_strokes_unguided(ink, raster_size=384, join_elbows=False)

        # Render the exact surviving union, including any disconnected fragments.
        subtracted = unary_union([s.polygon for s in res_g.strokes if s.index != mid_sweep_idx])

        summary.append(
            {
                "face": name,
                "raw_contours": len(contours),
                "guided_strokes": len(res_g.strokes),
                "unguided_strokes": len(res_u.strokes),
                "union_fidelity": round(res_g.union_fidelity, 4),
                "overlap_ratio": round(res_g.overlap_ratio, 4),
                "removed_area_pct": round(100.0 * (1.0 - subtracted.area / max(ink.area, 1e-9)), 2),
            }
        )

        vb = tight_viewbox(ink, pad=40.0)
        visuals.append(
            {
                "face": name,
                "raw_contours": len(contours),
                "orig_svg": render_svg_panel([ink], viewbox=vb, alpha=0.85),
                "guided_svg": render_svg_panel([s.polygon for s in res_g.strokes], viewbox=vb),
                "unguided_svg": render_svg_panel([s.polygon for s in res_u.strokes], viewbox=vb),
                "sub_svg": render_svg_panel([subtracted], backdrop=ink, viewbox=vb, alpha=0.88),
                "removed_pct": summary[-1]["removed_area_pct"],
            }
        )

    return summary, visuals


# ----------------------------------------------------------- HTML report writer


def write_html_report(
    out_path: Path,
    donor_summary: dict[str, Any],
    donor_visuals: list[dict[str, Any]],
    noto_summary: dict[str, Any],
    noto_visuals: list[dict[str, Any]],
    pig_summary: list[dict[str, Any]],
    pig_visuals: list[dict[str, Any]],
) -> None:
    """Write a self-contained visual comparison report."""
    donor_rows = ""
    for mk, vals in donor_summary.items():
        if mk == "_meta":
            continue
        hi = ' class="highlight"' if mk.startswith("overlap") else ""
        donor_rows += (
            f"<tr{hi}><td>{html.escape(mk)}</td><td>{vals['n']}</td>"
            f"<td>{vals['mean_stroke_iou']:.4f}</td><td>{vals['mean_deletion_iou']:.4f}</td>"
            f"<td>{vals['union_fidelity']:.4f}</td><td>{vals['overlap_ratio']:.4f}</td></tr>"
        )

    def panel(label: str, svg: str, scores: str = "") -> str:
        return f'<div><div class="lbl">{label}</div>{svg}<div class="score">{scores}</div></div>'

    def scored(label: str, v: dict, metrics: dict, key: str) -> str:
        scores = f"{metrics[key + '_iou']:.4f} / {metrics[key + '_del']:.4f}"
        return panel(label, v[key + "_svg"], scores)

    def card(title: str, *panels: str) -> str:
        return (
            f'<article class="card"><h3>{html.escape(title)}</h3>'
            f'<div class="row">{"".join(panels)}</div></article>'
        )

    donor_cards = "".join(
        card(
            f"{v['char']} · 山",
            panel("Noto contours", v["gt_svg"]),
            scored("Neckcut", v, v, "neckcut"),
            scored("Guided", v, v, "overlap"),
            scored("Unguided", v, v, "unguided"),
        )
        for v in donor_visuals
    )
    noto_cards = ""
    for v in noto_visuals:
        r = v["row"]
        noto_cards += card(
            f"{v['face']} · {v['char']} · {r['gt_count']} contours",
            panel("Original", v["gt_svg"]),
            scored("Disjoint", v, r, "disjoint"),
            scored("Guided", v, r, "guided"),
            scored(f"Unguided · {r['unguided_count']}", v, r, "unguided"),
        )

    pig_cards = "".join(
        card(
            f"{v['face']} · 豕 · {v['raw_contours']} raw contour{'s' if v['raw_contours'] != 1 else ''}",
            panel("Original", v["orig_svg"]),
            panel("Guided", v["guided_svg"]),
            panel("Unguided", v["unguided_svg"]),
            panel("Subtract middle ㇒", v["sub_svg"], f"−{v['removed_pct']:.2f}%"),
        )
        for v in pig_visuals
    )

    meta = donor_summary["_meta"]
    wins_s = f"{meta['wins_vs_neckcut_stroke']}/{meta['evaluated']}"
    wins_d = f"{meta['wins_vs_neckcut_del']}/{meta['evaluated']}"
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Overlapping Stroke Reconstruction Lab</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root {{ color-scheme: light dark; --page:#f7f8fa; --ink:#182333; --muted:#475569;
        --line:#d9dfe6; --card:#fff; --highlight:#e3f6ed; }}
@media (prefers-color-scheme: dark) {{
  :root {{ --page:#10151c; --ink:#ecf1fa; --muted:#c3ccdb; --line:#364253;
           --card:#1a2330; --highlight:#173931; }}
}}
body {{ font: 15px/1.45 system-ui, "Noto Sans CJK JP", "Noto Sans CJK SC", sans-serif;
       max-width: 1320px; margin: 24px auto; padding: 0 16px;
       color: var(--ink); background: var(--page); font-variant-numeric: tabular-nums; }}
h1 {{ font-size:clamp(22px,3vw,32px); }}
h2 {{ margin:32px 0 12px; font-size:21px; }}
.table {{ overflow:auto; margin:12px 0 24px; }}
table {{ border-collapse: collapse; width: 100%; background:var(--card); }}
th, td {{ border:1px solid var(--line); padding:7px 10px; text-align:right; font-size:14px; }}
th:first-child, td:first-child {{ text-align:left; }}
.highlight {{ background:var(--highlight); font-weight:600; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(min(540px,100%),1fr)); gap:16px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px;
         padding:12px; min-width:0; }}
h3 {{ margin:0 0 10px; font-size:15px; }}
.row {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; }}
.lbl,.score {{ font-size:12px; color:var(--muted); text-align:center; }}
.glyph {{ display:block; background:#fff; border:1px solid var(--line); border-radius:5px;
          box-sizing:border-box; width:100%; height:auto; margin:5px 0; }}
@media(max-width:560px) {{ .row {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} }}
</style></head><body>
<h1>Overlapping stroke reconstruction · Method 9</h1>
<p>Stroke IoU / deletion IoU</p>
<h2 id="donors">1. Archived 山 donors · {meta['evaluated']}</h2>
<p>Wins vs neckcut · <b>{wins_s}</b> stroke IoU · <b>{wins_d}</b> deletion IoU</p>
<div class="table"><table><thead><tr>
<th>Method</th><th>N</th><th>Mean stroke IoU</th><th>Mean deletion IoU</th>
<th>Union fidelity</th><th>Overlap ratio</th>
</tr></thead>
<tbody>{donor_rows}</tbody></table></div>
<div class="grid">{donor_cards}</div>

<h2 id="noto">2. Fused Noto Sans &amp; Serif contours</h2>
<div class="grid">{noto_cards}</div>

<h2 id="static">3. Static 豕 · Subtract middle ㇒</h2>
<div class="grid">{pig_cards}</div>
</body></html>"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--font-dir", type=Path, default=DEFAULT_FONT_DIR)
    parser.add_argument("--out-dir", type=Path, default=ROOT / "output")
    args = parser.parse_args()

    print(f"Using fonts from {str(args.font_dir).replace(str(Path.home()), '~')}")
    donor_summary, donor_visuals = run_benchmark_donors(args.font_dir)
    noto_summary, noto_visuals = run_benchmark_fused_noto(args.font_dir)
    pig_summary, pig_visuals = run_benchmark_static_pig(args.font_dir)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    results = {
        "donors_25": donor_summary,
        "fused_noto": noto_summary,
        "static_pig": pig_summary,
    }
    (args.out_dir / "results.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_html_report(
        args.out_dir / "index.html",
        donor_summary,
        donor_visuals,
        noto_summary,
        noto_visuals,
        pig_summary,
        pig_visuals,
    )

    print("\n=== 1. 25 Archived 山 Donors ===")
    for mk, v in donor_summary.items():
        if mk == "_meta":
            print("Meta:", v)
        else:
            print(
                f"  {mk:18s}  stroke_iou={v['mean_stroke_iou']:.4f}  "
                f"del_iou={v['mean_deletion_iou']:.4f}  "
                f"union={v['union_fidelity']:.4f}  overlap={v['overlap_ratio']:.4f}"
            )

    print("\n=== 2. Artificially Unioned Noto Sans & Serif ===")
    for face, v in noto_summary.items():
        print(
            f"  {face:24s}  disjoint=({v['mean_disjoint_iou']:.4f}, del {v['mean_disjoint_del']:.4f})  "
            f"guided=({v['mean_guided_iou']:.4f}, del {v['mean_guided_del']:.4f})  "
            f"unguided=({v['mean_unguided_iou']:.4f}, del {v['mean_unguided_del']:.4f})"
        )

    print("\n=== 3. Real Fused 豕 Across Static Styles ===")
    for r in pig_summary:
        print(
            f"  {r['face']:26s}  raw={r['raw_contours']:2d}  guided={r['guided_strokes']}  "
            f"unguided={r['unguided_strokes']:2d}  union={r['union_fidelity']:.4f}  "
            f"overlap={r['overlap_ratio']:.4f}  removed={r['removed_area_pct']:.1f}%"
        )


if __name__ == "__main__":
    main()
