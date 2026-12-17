"""Batch overlapping-stroke reconstruction into Schema 2.0 `strokes@2.0` shards."""

from __future__ import annotations

import gzip
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .. import identifiers as I
from .. import schema
from ..outline import Chain
from ..pieces import Drawing
from ..schema import Json
from ..store import Store
from . import stroke as st
from .subpiece import contours_to_path

ACCEPTED = frozenset({"accepted", "reviewed-right"})
MIN_RASTER_SIZE = 16


@dataclass
class StrokeStats:
    """Counts produced by a stroke-reconstruction run."""

    glyphs: int = 0
    cuts: int = 0
    strokes: int = 0
    skipped: int = 0
    shards: int = 0


def _validate_raster_size(raster_size: int) -> None:
    if raster_size < MIN_RASTER_SIZE:
        raise ValueError(f"raster_size must be at least {MIN_RASTER_SIZE}, got {raster_size}.")


def _require_empty_out(out: Path) -> None:
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"{out} is not empty.")


def _split_chars(text: str) -> list[str]:
    """Split `text` into single characters or variation sequences (base + VS), deduplicated in order."""
    grouped: list[str] = []
    for ch in text:
        if ch.isspace():
            continue
        cp = ord(ch)
        if grouped and ((0xFE00 <= cp <= 0xFE0F) or (0xE0100 <= cp <= 0xE01EF)):
            grouped[-1] += ch
        else:
            grouped.append(ch)
    return list(dict.fromkeys(grouped))


def _order_strokes(result: st.ExtractionResult) -> st.ExtractionResult:
    """Order unguided strokes heuristically into top-to-bottom, left-to-right, horizontal-before-vertical
    writing order (e.g. 先橫後豎 for 十/丁)."""
    strokes = list(result.strokes)
    if len(strokes) <= 1:
        return result

    def _is_horiz(s: st.ReconstructedStroke) -> bool:
        x0, y0, x1, y1 = s.polygon.bounds
        return bool((x1 - x0) > 1.5 * max(y1 - y0, 1.0))

    def _is_vert(s: st.ReconstructedStroke) -> bool:
        x0, y0, x1, y1 = s.polygon.bounds
        return bool((y1 - y0) > 1.5 * max(x1 - x0, 1.0))

    def _key(s: st.ReconstructedStroke) -> tuple[float, float]:
        x0, y0, x1, y1 = s.polygon.bounds
        # Use centroid y (top-down) and left edge x for coarse geometric order.
        return (-0.5 * (y0 + y1), x0)

    ordered = sorted(strokes, key=_key)
    # Apply 先橫後豎: if a horizontal stroke overlaps/touches a vertical stroke that appears earlier,
    # bubble the horizontal stroke ahead of it.
    changed = True
    while changed:
        changed = False
        for i in range(len(ordered) - 1):
            a, b = ordered[i], ordered[i + 1]
            if _is_vert(a) and _is_horiz(b) and a.polygon.intersects(b.polygon):
                ordered[i], ordered[i + 1] = b, a
                changed = True
    reindexed = [replace(s, index=idx) for idx, s in enumerate(ordered)]
    return replace(result, strokes=reindexed)


def _leaf_cuts(reading: Json) -> list[Json]:
    """Accepted (or reviewed-right) cuts of `reading` that have no deeper child cut under the same path prefix."""
    cuts: list[Json] = reading.get("cuts", [])
    paths = [tuple(c["path"]) for c in cuts]
    out: list[Json] = []
    for cut, path in zip(cuts, paths, strict=True):
        if cut.get("status") not in ACCEPTED:
            continue
        is_parent = any(len(other) > len(path) and other[: len(path)] == path for other in paths)
        if not is_parent:
            out.append(cut)
    return out


def extract_cut_strokes(
    glyph_contours: Sequence[Sequence[object]],
    cut: Json,
    *,
    raster_size: int = 256,
) -> Json | None:
    """Reconstruct overlapping strokes for one cut (whole contours or synthetic `cut['outline']`)."""
    _validate_raster_size(raster_size)
    indices: list[int] = sorted(set(cut["contours"]))
    if not indices:
        return None
    if any(i < 0 or i >= len(glyph_contours) for i in indices):
        return None

    # Build the combined cut path in ONE `contours_to_path` call so inner counter winding is preserved.
    if "outline" in cut and cut["outline"]:
        cut_path = contours_to_path(cut["outline"])
    else:
        cut_path = contours_to_path([glyph_contours[i] for i in indices])

    contour_paths = [contours_to_path([glyph_contours[i]]) for i in indices]

    ink = st.path_to_shapely(cut_path)
    if ink.is_empty:
        return None
    result = _order_strokes(st.extract_strokes_unguided(ink, raster_size=raster_size))
    if not result.strokes:
        return None
    try:
        return st.stroke_record(
            cut["id"],
            indices,
            result,
            contour_paths=contour_paths,
        )
    except ValueError:
        return None


def _write_validated(store: Store, out: Path) -> int:
    """Validate every emitted strokes shard against Schema 2.0 before writing to `out`."""
    shard_count = 0
    for rel_path, content in store.files():
        if rel_path.startswith("strokes/"):
            schema.validate("strokes", content)
            shard_count += 1
    store.write(out)
    return shard_count


def _font_row_from_outlines(font: str, outlines_data: Json, design: str) -> Json:
    """Build a Store font metadata row from an outlines shard (supports dynamic fonts like GlyphWiki)."""
    row: Json = {
        "id": font,
        "design": design,
        "licence": outlines_data["licence"],
        "copyright": outlines_data["copyright"],
    }
    if "notice" in outlines_data:
        row["notice"] = outlines_data["notice"]
    return row


def run_from_cuts(
    run_dir: Path,
    out: Path,
    *,
    blocks: Sequence[str] | None = None,
    raster_size: int = 256,
) -> StrokeStats:
    """Reconstruct strokes for every accepted leaf cut in `run_dir/cuts/<font>/<block>.json.gz`."""
    _validate_raster_size(raster_size)
    _require_empty_out(out)
    cuts_root = run_dir / "cuts"
    outlines_root = run_dir / "outlines"
    if not cuts_root.is_dir():
        raise FileNotFoundError(f"No cuts/ folder in {run_dir}.")

    want = set(blocks) if blocks else None
    store = Store()
    stats = StrokeStats()
    seen_glyphs: set[tuple[str, str]] = set()

    for font_dir in sorted(p for p in cuts_root.iterdir() if p.is_dir()):
        font = font_dir.name
        for cut_file in sorted(font_dir.glob("*.json.gz")):
            block = cut_file.name.removesuffix(".json.gz")
            if want is not None and block not in want:
                continue
            cuts_data: Json = json.loads(gzip.decompress(cut_file.read_bytes()))
            eligible = [(reading, _leaf_cuts(reading)) for reading in cuts_data.get("readings", [])]
            eligible = [(r, leaves) for r, leaves in eligible if leaves]
            if not eligible:
                continue

            outline_file = outlines_root / font / cut_file.name
            if not outline_file.is_file():
                raise FileNotFoundError(f"Missing outline shard {outline_file} required by {cut_file}.")
            outlines_data: Json = json.loads(gzip.decompress(outline_file.read_bytes()))
            store.rows.setdefault(
                font, _font_row_from_outlines(font, outlines_data, cuts_data.get("design", ""))
            )
            glyphs_map: dict[str, Json] = outlines_data.get("glyphs", {})

            for reading, leaves in eligible:
                _, selector = I.split_glyph_id(reading["glyph"])
                glyph_rec = glyphs_map.get(selector)
                if glyph_rec is None:
                    stats.skipped += len(leaves)
                    continue
                for cut in leaves:
                    record = extract_cut_strokes(glyph_rec["contours"], cut, raster_size=raster_size)
                    if record is None:
                        stats.skipped += 1
                        continue
                    store.stroke(font, selector, record)
                    seen_glyphs.add((font, selector))
                    stats.cuts += 1
                    strokes_list = record["strokes"]
                    stats.strokes += len(strokes_list) if isinstance(strokes_list, list) else 0

    stats.glyphs = len(seen_glyphs)
    if stats.cuts > 0:
        stats.shards = _write_validated(store, out)
    return stats


def run_chars(
    chars: str,
    out: Path,
    designs: Sequence[str],
    *,
    cache: Path | None = None,
    raster_size: int = 256,
) -> StrokeStats:
    """Reconstruct overlapping strokes directly for each character or variation sequence in `chars`,
    writing standalone `outlines/` and `strokes/` shards."""
    _validate_raster_size(raster_size)
    _require_empty_out(out)
    store = Store()
    stats = StrokeStats()
    unique_chars = _split_chars(chars)

    with Chain.pinned(designs, cache) as fonts:
        drawings = [Drawing(face) for face in fonts.faces]
        for ch in unique_chars:
            selector = I.selector(ch)
            found = None
            for drawing in drawings:
                glyph = drawing.glyph(selector)
                if glyph is not None and glyph.paths:
                    found = (drawing, glyph)
                    break
            if found is None:
                stats.skipped += 1
                continue
            drawing, glyph = found
            font = drawing.face.id
            glyph_id = I.glyph_id(font, selector)
            store.record(font, selector, glyph.record())

            result = _order_strokes(st.extract_glyph_strokes(glyph, raster_size=raster_size))
            if not result.strokes:
                stats.skipped += 1
                continue
            indices = list(range(len(glyph.paths)))
            cut_id = I.cut_id(glyph_id, [I.step(I.component_of(ch), "hand", ())])
            try:
                record = st.stroke_record(
                    cut_id,
                    indices,
                    result,
                    contour_paths=list(glyph.paths),
                )
            except ValueError:
                stats.skipped += 1
                continue
            store.stroke(font, selector, record)
            stats.glyphs += 1
            stats.cuts += 1
            strokes_list = record["strokes"]
            stats.strokes += len(strokes_list) if isinstance(strokes_list, list) else 0

    if stats.cuts > 0:
        stats.shards = _write_validated(store, out)
    return stats
