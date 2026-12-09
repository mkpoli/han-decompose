"""Tests for Sealie centerline parsing, recursive stroke cutting, clustering, and Schema 2.0 export."""

from __future__ import annotations

import json
from pathlib import Path

from han_decompose import identifiers as I
from han_decompose.schema import validate
from han_decompose.sealie import (
    analyze_part_clusters,
    build_sqlite,
    connected_pieces,
    export_han_decompose,
    extract_sealie_cuts,
    find_parts,
    parse_svg_strokes,
    part_hog,
    stroke_topology,
    svg_to_outline_glyph,
)

_SVG_LEFT_RIGHT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" data-codepoint="U+3D001">
  <g transform="matrix(1 0 0 -1 0 832)" fill="none" stroke="#000" stroke-width="30">
    <path id="stroke-1" d="M 200 100 L 200 600" />
    <path id="stroke-2" d="M 140 350 L 260 350" />
    <path id="stroke-3" d="M 550 100 L 550 600 L 800 600 L 800 100 Z" />
    <path id="stroke-4" d="M 550 350 L 800 350" />
  </g>
</svg>
"""

_SVG_STANDALONE_LEFT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" data-codepoint="U+3D002">
  <g transform="matrix(1 0 0 -1 0 832)" fill="none" stroke="#000" stroke-width="30">
    <path id="stroke-1" d="M 512 100 L 512 600" />
    <path id="stroke-2" d="M 380 350 L 644 350" />
  </g>
</svg>
"""

_SVG_STANDALONE_RIGHT = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" data-codepoint="U+3D003">
  <g transform="matrix(1 0 0 -1 0 832)" fill="none" stroke="#000" stroke-width="30">
    <path id="stroke-1" d="M 300 100 L 300 600 L 724 600 L 724 100 Z" />
    <path id="stroke-2" d="M 300 350 L 724 350" />
  </g>
</svg>
"""


def test_schema_accepts_seal_font_corresponds_and_editorial_tier() -> None:
    assert I.component("seal", "12-3D128-top-ordinary-complete-component") == (
        "seal:12-3D128-top-ordinary-complete-component"
    )
    assert I.component_of("&seal:X-0001;") == "seal:X-0001"
    assert I.written("seal:X-0001") == "&seal:X-0001;"

    fonts_doc = {
        "format": "han-decompose/fonts@2.0",
        "fonts": [
            {
                "id": "sealie@1.4.0",
                "name": "Sealie",
                "version": "1.4.0",
                "file": "Sealie-Regular.ttf",
                "url": "https://github.com/iebb/sealie/releases/download/v1.4.0/Sealie-Regular.ttf",
                "sha256": "0" * 64,
                "upem": 1024,
                "licence": "OFL-1.1",
                "copyright": "Sealie Contributors",
                "style": "seal",
                "design": "sealie",
                "grain": "stroke",
            }
        ],
        "designs": [
            {
                "id": "sealie",
                "name": "Sealie",
                "style": "seal",
                "chain": ["sealie@1.4.0"],
                "members": [{"font": "sealie@1.4.0", "evidence": "Sealie Small Seal centerline source."}],
            }
        ],
    }
    validate("fonts", fonts_doc)

    comp_row = {
        "component": "u:3D002",
        "kind": "character",
        "text": "\U0003d002",
        "relation": "corresponds",
        "target": "u:5341",
        "basis": "ucd-sealsources-kSEAL_MCJK",
        "tier": "source",
    }
    validate("component", comp_row)

    tmpl_row = {
        "component": "seal:12-3D128-top-ordinary-complete-component",
        "kind": "seal",
        "text": "&seal:12-3D128-top-ordinary-complete-component;",
        "relation": "corresponds",
        "target": "u:8278",
        "basis": "sealie-shared-template",
        "tier": "editorial",
    }
    validate("component", tmpl_row)


def test_centerline_parse_pieces_topology_and_outline_glyph() -> None:
    strokes = parse_svg_strokes(_SVG_LEFT_RIGHT)
    assert len(strokes) == 4
    pieces = connected_pieces(strokes)
    assert pieces == [[0, 1], [2, 3]]

    n_st, free_ends, junctions, loops = stroke_topology(strokes, [2, 3])
    assert n_st == 2
    assert loops == 1
    assert junctions == 2
    assert free_ends == 0

    glyph = svg_to_outline_glyph(strokes)
    outline_file = {
        "format": "han-decompose/outlines@2.0",
        "font": "sealie@1.4.0",
        "licence": "OFL-1.1",
        "copyright": "Sealie Contributors",
        "em": 1000,
        "q": 100,
        "glyphs": {"U+3D001": glyph},
    }
    validate("outlines", outline_file)


def test_recursive_extract_sqlite_export_and_cluster(tmp_path: Path) -> None:
    glyph_strokes = {
        "3D001": parse_svg_strokes(_SVG_LEFT_RIGHT),
        "3D002": parse_svg_strokes(_SVG_STANDALONE_LEFT),
        "3D003": parse_svg_strokes(_SVG_STANDALONE_RIGHT),
    }
    modern_by_cp = {"3D001": "旪", "3D002": "十", "3D003": "日"}
    ids_map = {"旪": ["⿰十日"]}
    templates = {"3D001": [("10-3D002-left-template", [0, 1])]}

    cuts = extract_sealie_cuts(glyph_strokes, modern_by_cp, ids_map, templates_by_cp=templates)
    assert len(cuts) == 2
    left_cut = next(c for c in cuts if c.path == (0,))
    right_cut = next(c for c in cuts if c.path == (1,))

    assert left_cut.strokes == (0, 1)
    assert left_cut.tier == "editorial"
    assert left_cut.seal_component == "seal:10-3D002-left-template"
    assert right_cut.strokes == (2, 3)
    assert right_cut.tier == "derived"
    assert right_cut.seal_component == "u:3D003"

    db_path = build_sqlite(cuts, tmp_path / "sealie_parts.sqlite")
    found = find_parts(db_path, "十", tier="editorial")
    assert len(found) == 1
    assert found[0]["cp"] == "3D001"
    assert json.loads(found[0]["strokes_json"]) == [0, 1]

    export_dir = tmp_path / "export"
    stats = export_han_decompose(export_dir, glyph_strokes, cuts, modern_by_cp)
    assert stats["glyphs"] == 3
    assert stats["readings"] == 1
    assert stats["corresponds_rows"] >= 4
    comp_tsv = (export_dir / "components.tsv").read_text(encoding="utf-8")
    assert "corresponds" in comp_tsv
    assert "seal:10-3D002-left-template" in comp_tsv
    assert "editorial" in comp_tsv

    hog = part_hog(glyph_strokes["3D001"], [0, 1])
    assert hog.shape == (512,)
    cluster_res = analyze_part_clusters(
        "十",
        [("3D001", [0, 1]), ("3D002", [0, 1])],
        glyph_strokes,
        max_dist=0.5,
    )
    assert cluster_res.total == 2
    assert len(cluster_res.clusters) == 1
