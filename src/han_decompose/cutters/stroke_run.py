"""Batch overlapping-stroke reconstruction into Schema 2.0 `strokes@2.0` shards."""

from __future__ import annotations

import gzip
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pathops

from .. import identifiers as I
from .. import schema
from ..outline import Chain
from ..pieces import Drawing
from ..schema import Json
from ..store import Store
from . import stroke as st
from .subpiece import contours_to_path


@dataclass
class StrokeStats:
    """Counts produced by a stroke-reconstruction run."""

    glyphs: int = 0
    cuts: int = 0
    strokes: int = 0
    skipped: int = 0
    shards: int = 0


def _leaf_cuts(reading: Json) -> list[Json]:
    """Accepted cuts of `reading` that have no deeper child cut under the same path prefix."""
    cuts: list[Json] = reading.get("cuts", [])
    paths = [tuple(c["path"]) for c in cuts]
    out: list[Json] = []
    for cut, path in zip(cuts, paths, strict=True):
        if cut.get("status") != "accepted":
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
    indices: list[int] = sorted(set(cut["contours"]))
    if not indices:
        return None
    if any(i < 0 or i >= len(glyph_contours) for i in indices):
        return None
    contour_paths = [contours_to_path([glyph_contours[i]]) for i in indices]

    if "outline" in cut and cut["outline"]:
        cut_path = contours_to_path(cut["outline"])
    else:
        cut_path = pathops.Path()
        for p in contour_paths:
            cut_path.addPath(p)

    ink = st.path_to_shapely(cut_path)
    if ink.is_empty:
        return None
    result = st.extract_strokes_unguided(ink, raster_size=raster_size)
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


def run_from_cuts(
    run_dir: Path,
    out: Path,
    *,
    blocks: Sequence[str] | None = None,
    raster_size: int = 256,
) -> StrokeStats:
    """Reconstruct strokes for every accepted leaf cut in `run_dir/cuts/<font>/<block>.json.gz`."""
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
            outline_file = outlines_root / font / cut_file.name
            if not outline_file.is_file():
                continue
            cuts_data: Json = json.loads(gzip.decompress(cut_file.read_bytes()))
            outlines_data: Json = json.loads(gzip.decompress(outline_file.read_bytes()))
            glyphs_map: dict[str, Json] = outlines_data.get("glyphs", {})

            for reading in cuts_data.get("readings", []):
                _, selector = I.split_glyph_id(reading["glyph"])
                glyph_rec = glyphs_map.get(selector)
                if glyph_rec is None:
                    stats.skipped += 1
                    continue
                for cut in _leaf_cuts(reading):
                    record = extract_cut_strokes(glyph_rec["contours"], cut, raster_size=raster_size)
                    if record is None:
                        stats.skipped += 1
                        continue
                    store.stroke(font, selector, record)
                    seen_glyphs.add((font, selector))
                    stats.cuts += 1
                    stats.strokes += len(record["strokes"])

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
    """Reconstruct overlapping strokes directly for each character in `chars`, writing `outlines/` and `strokes/`."""
    store = Store()
    stats = StrokeStats()
    unique_chars = list(dict.fromkeys(ch for ch in chars if not ch.isspace()))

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

            result = st.extract_glyph_strokes(glyph, raster_size=raster_size)
            if not result.strokes:
                stats.skipped += 1
                continue
            indices = list(range(len(glyph.paths)))
            cut_id = I.cut_id(glyph_id, [I.step(I.component_of(ch), "stroke", ())])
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
