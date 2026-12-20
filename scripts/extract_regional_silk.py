"""Extract regional 糹/糸 component variants across fonts using han-decompose.

Uses `han_decompose.pieces.pieces_of` and `han_decompose.cutters.subpiece`
(`candidate_necks` + `split_at_chord` via `skia-pathops`) to record per-font,
per-region, per-environment (`left-radical/dots`, `left-radical/straight`,
`standalone/small`, `standalone/straight`) outlines of the radical, upper `幺`,
and lower part (`小` / `𡭔` / `{86}`).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pathops
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTCollection, TTFont

from han_decompose import geometry as G
from han_decompose.cutters.subpiece import candidate_necks, split_at_chord
from han_decompose.pieces import pieces_of

REPO_ROOT = Path(__file__).resolve().parents[1]
FONTS_DIR = Path.home() / ".cache/han-decompose/fonts"
NOTO_SANS_TTC = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")
NOTO_SERIF_TTC = Path("/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc")
OUT_PATH = REPO_ROOT / "data/component-variants/silk.json"


def glyph_path(font: TTFont, ch: str) -> G.Path | None:
    cmap = font.getBestCmap()
    gname = cmap.get(ord(ch))
    if not gname:
        return None
    gs = font.getGlyphSet()
    scale = 1000.0 / font["head"].unitsPerEm
    p = pathops.Path()
    pen = p.getPen()
    gs[gname].draw(TransformPen(pen, (scale, 0, 0, scale, 0, 0)))
    p.simplify()
    return p


def path_to_svg(p: G.Path) -> str:
    pen = SVGPathPen(None)
    tpen = TransformPen(pen, (1, 0, 0, -1, 0, 880))
    p.draw(tpen)
    return pen.getCommands()


def union_paths(ps: list[G.Path]) -> G.Path:
    if not ps:
        return pathops.Path()
    u = G.union_of(ps)
    u.simplify()
    return u


def round_box(box: tuple[float, float, float, float] | None) -> list[float] | None:
    return [round(v, 1) for v in box] if box else None


def classify_bottom_kind(lower_pieces: list[G.Path], yao_box: tuple[float, float, float, float]) -> str:
    if not lower_pieces:
        return "unknown"
    gx0, _, gx1, _ = yao_box
    gw = gx1 - gx0
    cx = (gx0 + gx1) / 2
    scored = [(p.bounds[3] - p.bounds[1], p.bounds, p) for p in lower_pieces if p.bounds]
    if not scored:
        return "unknown"
    scored.sort(key=lambda x: -x[0])
    tallest_h, tb, tp = scored[0]
    others = [h for h, _, _ in scored[1:]]
    avg_other = sum(others) / len(others) if others else 0.0
    is_stem = (
        abs((tb[0] + tb[2]) / 2 - cx) <= gw * 0.30
        and (len(others) < 2 or tallest_h >= avg_other * 1.28)
        and tallest_h > 140
    )
    if not is_stem:
        return "dots" if 2 <= len(lower_pieces) <= 4 else "unknown"

    sh = tb[3] - tb[1]

    def xspan_at(y: float) -> tuple[float, float] | None:
        band = pathops.Path()
        band.moveTo(tb[0] - 20, y - 2)
        band.lineTo(tb[2] + 20, y - 2)
        band.lineTo(tb[2] + 20, y + 2)
        band.lineTo(tb[0] - 20, y + 2)
        band.close()
        inter = pathops.op(tp, band, pathops.PathOp.INTERSECTION)
        b = inter.bounds
        return (b[0], b[2]) if b else None

    mid = xspan_at(tb[1] + sh * 0.55)
    if not mid:
        return "unknown"
    stem_w = max(15.0, mid[1] - mid[0])
    min_bot_l = mid[0]
    for frac in (0.06, 0.12, 0.18, 0.24):
        sp = xspan_at(tb[1] + sh * frac)
        if sp and sp[0] < min_bot_l:
            min_bot_l = sp[0]
    return "small" if (mid[0] - min_bot_l) / stem_w > 0.42 else "straight"


def extract_silk_parts(p: G.Path, is_left_radical: bool) -> dict[str, Any]:
    pcs = pieces_of(p)
    rad_pcs = [q for q in pcs if q.bounds and (q.bounds[0] + q.bounds[2]) / 2 < 500] if is_left_radical else pcs

    fused_idx = next((i for i, q in enumerate(rad_pcs) if q.bounds and q.bounds[1] < 120 and q.bounds[3] > 620), None)
    cut_chord: list[list[float]] | None = None
    upper_pcs: list[G.Path] = []
    lower_pcs: list[G.Path] = []

    if fused_idx is not None:
        fused = rad_pcs[fused_idx]
        other_pcs = [q for i, q in enumerate(rad_pcs) if i != fused_idx]
        best_split: tuple[Any, G.Path, G.Path] | None = None
        best_score = float("inf")
        for neck in candidate_necks(fused, max_length=140.0):
            p0, p1 = neck.p0, neck.p1
            my = (p0[1] + p1[1]) / 2
            dy = abs(p1[1] - p0[1])
            dx = abs(p1[0] - p0[0])
            if not (130 <= my <= 400) or dy > max(45.0, dx * 0.9):
                continue
            parts = split_at_chord(fused, p0, p1)
            if len(parts) < 2:
                continue
            up = [sp for sp in parts if sp.bounds and sp.bounds[3] > 580]
            lo = [sp for sp in parts if sp.bounds and sp.bounds[1] < 130 and sp.bounds[3] < 450]
            if len(up) == 1 and len(lo) == 1:
                lb = lo[0].bounds
                sc = neck.length + dy * 1.5 + abs((lb[2] - lb[0]) - 110) * 0.15
                if sc < best_score:
                    best_score = sc
                    best_split = (neck, up[0], lo[0])
        if best_split is not None:
            neck, up_part, lo_part = best_split
            cut_chord = [[round(neck.p0[0], 2), round(neck.p0[1], 2)], [round(neck.p1[0], 2), round(neck.p1[1], 2)]]
            upper_pcs.append(up_part)
            lower_pcs.append(lo_part)
            for q in other_pcs:
                if q.bounds and q.bounds[3] > 420:
                    upper_pcs.append(q)
                else:
                    lower_pcs.append(q)
        else:
            upper_pcs = [fused]
            lower_pcs = other_pcs
    else:
        for q in rad_pcs:
            if not q.bounds:
                continue
            if q.bounds[3] > 420 or q.bounds[1] > 230:
                upper_pcs.append(q)
            else:
                lower_pcs.append(q)

    rad_u = union_paths(rad_pcs)
    up_u = union_paths(upper_pcs)
    lo_u = union_paths(lower_pcs)
    bottom_form = classify_bottom_kind(lower_pcs, up_u.bounds or (0.0, 250.0, 500.0, 800.0))
    position = "left-radical" if is_left_radical else "standalone"
    return {
        "environment": f"{position}/{bottom_form}",
        "position": position,
        "bottomForm": bottom_form,
        "cutMethod": "subpiece" if cut_chord else "pieces_of",
        "cutChord": cut_chord,
        "bounds": {
            "radical": round_box(rad_u.bounds),
            "upper": round_box(up_u.bounds),
            "lower": round_box(lo_u.bounds),
        },
        "outlines": {
            "radical": path_to_svg(rad_u),
            "upper": path_to_svg(up_u),
            "lower": path_to_svg(lo_u),
        },
    }


def main() -> None:
    sans_ttc = TTCollection(NOTO_SANS_TTC)
    serif_ttc = TTCollection(NOTO_SERIF_TTC)
    roster: list[tuple[str, str, list[str], TTFont]] = [
        ("Noto Sans CJK", "sans", ["JP", "KR"], sans_ttc.fonts[0]),
        ("Noto Sans CJK", "sans", ["SC", "TC", "HK"], sans_ttc.fonts[3]),
        ("Noto Serif CJK", "serif", ["JP", "KR"], serif_ttc.fonts[0]),
        ("Noto Serif CJK", "serif", ["SC", "TC", "HK"], serif_ttc.fonts[3]),
        ("WenJin Mincho", "serif", ["SC"], TTFont(FONTS_DIR / "WenJinMinchoP0-Regular-2.101.ttf")),
        ("Jigmo", "serif", ["JP"], TTFont(FONTS_DIR / "Jigmo-20250912-Jigmo.ttf")),
        ("TW-Kai", "regular", ["TC"], TTFont(FONTS_DIR / "TW-Kai-11510.1.ttf")),
        ("Zhuque Fangsong", "fangsong", ["SC"], TTFont(FONTS_DIR / "ZhuqueFangsong-v0.212-Regular.ttf")),
        ("Nom Na Tong", "woodblock", ["VN"], TTFont(FONTS_DIR / "NomNaTong-Regular-5.20.ttf")),
        ("Kureedo", "pen-writing", ["JP"], TTFont(FONTS_DIR / "KureedoFull-Regular-0.5.0.ttf")),
    ]

    entries: list[dict[str, Any]] = []
    for font_name, style, regions, font in roster:
        for ch, is_left in (("紅", True), ("糸", False)):
            p = glyph_path(font, ch)
            if p is None:
                continue
            extracted = extract_silk_parts(p, is_left)
            entries.append(
                {
                    "font": font_name,
                    "style": style,
                    "regions": regions,
                    "host": ch,
                    **extracted,
                }
            )

    payload = {
        "format": "han-decompose/component-variants@1",
        "component": "糹",
        "subjects": ["糹", "糸"],
        "coordinateSystem": {"em": 1000, "ascent": 880, "outlines": "svg-y-down", "boundsAndChords": "font-y-up"},
        "environments": sorted({e["environment"] for e in entries}),
        "entries": entries,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(entries)} regional silk variant entries to {OUT_PATH.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
