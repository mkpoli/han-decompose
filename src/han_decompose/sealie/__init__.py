"""Sealie Small Seal centerline reader, recursive stroke cutter, and shape/topology clustering."""

from .centerline import (
    SEALIE_UPEM,
    connected_pieces,
    parse_svg_strokes,
    resample_stroke,
    stroke_bbox,
    stroke_topology,
    svg_to_outline_glyph,
)
from .cluster import ClusterResult, analyze_part_clusters, part_hog
from .cutter import (
    DEFAULT_SEALSOURCES_SUBPATH,
    SealieCut,
    build_sqlite,
    export_han_decompose,
    extract_sealie_cuts,
    find_parts,
    load_seal_sources,
)

__all__ = [
    "ClusterResult",
    "DEFAULT_SEALSOURCES_SUBPATH",
    "SEALIE_UPEM",
    "SealieCut",
    "analyze_part_clusters",
    "build_sqlite",
    "connected_pieces",
    "export_han_decompose",
    "extract_sealie_cuts",
    "find_parts",
    "load_seal_sources",
    "parse_svg_strokes",
    "part_hog",
    "resample_stroke",
    "stroke_bbox",
    "stroke_topology",
    "svg_to_outline_glyph",
]
