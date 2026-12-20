"""Tests for Sealie centerline parsing, recursive stroke cutting, clustering, and Schema 2.0 export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from han_decompose import identifiers as I
from han_decompose.schema import validate
from han_decompose.sealie import (
    analyze_part_clusters,
    build_sqlite,
    connected_pieces,
    cutter,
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


def test_reviewed_nested_partition_and_source_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Give the fixture interleaved stroke indices so slicing the IDS bounding box cannot recover the mask.
    glyph = parse_svg_strokes(_SVG_LEFT_RIGHT)
    glyphs = {"3D001": glyph}
    modern = {"3D001": "甲"}
    ids = {"甲": ["⿰十乙"], "乙": ["⿰日攵"]}
    path = (1, 1)
    spine = cutter.review_ids_spine("甲", path, ids)
    assert spine == ["⿰十乙", "⿰日攵"]
    assert cutter.review_ids_spine("甲", (1,), {"甲": ["⿰&CDP-0001;攴"]}) == ["⿰&CDP-0001;攴"]
    record = {"path": "1.1", "ids": spine, "geometry": cutter.review_geometry(glyph), "strokes": [0, 3]}
    review_file = tmp_path / "review.json"
    monkeypatch.setattr(cutter, "_REVIEW_FILE", review_file)
    review_file.write_text(json.dumps({"3D001": record}))

    cuts = {c.path: c for c in extract_sealie_cuts(glyphs, modern, ids)}
    assert cuts[path].part == "攴"
    assert cuts[path].strokes == (0, 3)
    assert cuts[path].tier == "reviewed"
    assert set(cuts[(0,)].strokes).isdisjoint(cuts[(1,)].strokes)
    assert set(cuts[(0,)].strokes) | set(cuts[(1,)].strokes) == set(range(4))
    assert set(cuts[(1, 0)].strokes).isdisjoint(cuts[path].strokes)
    assert set(cuts[(1, 0)].strokes) | set(cuts[path].strokes) == set(cuts[(1,)].strokes)

    # Other nested IDS readings select their own geometry.
    other_ids = {**ids, "乙": ["⿱日攵"]}
    assert all(c.tier != "reviewed" for c in extract_sealie_cuts(glyphs, modern, other_ids))

    # The same IDS in a revised drawing cannot reuse old stroke indices.
    glyphs["3D001"] = [stroke + 1 for stroke in glyph]
    revised = extract_sealie_cuts(glyphs, modern, ids)
    review_file.write_text("{}")
    assert revised == extract_sealie_cuts(glyphs, modern, ids)


def test_reviewed_ternary_partition_and_withheld_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    glyph = parse_svg_strokes(_SVG_LEFT_RIGHT)
    glyphs = {"3D001": glyph}
    modern = {"3D001": "甲"}
    ids = {"甲": ["⿲十攴日"]}
    record = {"path": "1", "ids": ids["甲"], "geometry": cutter.review_geometry(glyph), "strokes": [0, 3]}
    review_file = tmp_path / "review.json"
    monkeypatch.setattr(cutter, "_REVIEW_FILE", review_file)
    review_file.write_text(json.dumps({"3D001": record}))
    cuts = extract_sealie_cuts(glyphs, modern, ids)
    assert sorted(i for cut in cuts for i in cut.strokes) == list(range(4))
    assert next(cut for cut in cuts if cut.part == "攴").strokes == (0, 3)
    export_dir = tmp_path / "export"
    assert export_han_decompose(export_dir, glyphs, cuts, modern)["readings"] == 1
    shard = next((export_dir / "cuts" / "sealie@1.4.0").glob("*.json"))
    reading = json.loads(shard.read_text(encoding="utf-8"))["readings"][0]
    reviewed = next(cut for cut in reading["cuts"] if cut["path"] == [1])
    assert reviewed["division"] == "reviewed"
    assert reviewed["status"] == "reviewed-right"

    review_file.write_text(json.dumps({"3D001": {**record, "strokes": None}}))
    assert all(cut.part != "攴" for cut in extract_sealie_cuts(glyphs, modern, ids))

    ids = {"甲": ["⿰十攴"]}
    review_file.write_text(json.dumps({"3D001": {**record, "ids": ids["甲"], "strokes": None}}))
    partial = extract_sealie_cuts(glyphs, modern, ids)
    assert [(cut.part, cut.strokes) for cut in partial] == [("十", (0, 1))]
    export_han_decompose(export_dir, glyphs, partial, modern)
    assert json.loads(shard.read_text(encoding="utf-8"))["readings"][0]["complete"] is False

    # Either kind of review expires with its source drawing.
    newer = {"3D001": [stroke + 1 for stroke in glyph]}
    review_file.write_text("{}")
    baseline = extract_sealie_cuts(newer, modern, ids)
    assert [(c.part, c.strokes) for c in baseline] == [("十", (0, 1)), ("攴", (2, 3))]
    for mask in (None, [0, 3]):
        review_file.write_text(json.dumps({"3D001": {**record, "ids": ids["甲"], "strokes": mask}}))
        assert extract_sealie_cuts(newer, modern, ids) == baseline


def test_export_entity_numbered_and_unexportable_ids_alternatives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    glyph = parse_svg_strokes(_SVG_LEFT_RIGHT)
    monkeypatch.setattr(cutter, "_REVIEW_FILE", tmp_path / "empty.json")
    (tmp_path / "empty.json").write_text("{}", encoding="utf-8")

    # 1. CHISE entity operand exports as chise:<id> (not dropped).
    glyphs = {"3D001": glyph}
    modern = {"3D001": "甲"}
    entity_ids = {"甲": ["⿰&CDP-0001;攴", "⿰十攴"]}
    cuts = extract_sealie_cuts(glyphs, modern, entity_ids)
    export_dir = tmp_path / "export_entity"
    assert export_han_decompose(export_dir, glyphs, cuts, modern)["readings"] == 1
    shard = next((export_dir / "cuts" / "sealie@1.4.0").glob("*.json"))
    reading = json.loads(shard.read_text(encoding="utf-8"))["readings"][0]
    assert reading["text"] == "⿰&chise:CDP-0001;攴"
    assert [c["class"] for c in reading["cuts"]] == ["chise:CDP-0001", "u:6534"]

    # 2. Unexportable earlier alternative (stroke chain / malformed entity) falls through to exportable reading.
    fallback_ids = {"甲": ["⿰#(丿𠃊)攴", "⿰&bad:entity;攴", "⿰十攴"]}
    cuts_fb = extract_sealie_cuts(glyphs, modern, fallback_ids)
    export_fb = tmp_path / "export_fallback"
    assert export_han_decompose(export_fb, glyphs, cuts_fb, modern)["readings"] == 1
    shard_fb = next((export_fb / "cuts" / "sealie@1.4.0").glob("*.json"))
    reading_fb = json.loads(shard_fb.read_text(encoding="utf-8"))["readings"][0]
    assert reading_fb["text"] == "⿰十攴"

    # 3. BabelStone numbered operand {N} keeps original IDS for review matching and exports as bsp:N.
    numbered_ids = {"甲": ["⿲艹{3}攴"]}
    record = {
        "path": "2",
        "ids": ["⿲艹{3}攴"],
        "geometry": cutter.review_geometry(glyph),
        "strokes": [2, 3],
    }
    review_file = tmp_path / "review_num.json"
    review_file.write_text(json.dumps({"3D001": record}), encoding="utf-8")
    monkeypatch.setattr(cutter, "_REVIEW_FILE", review_file)
    cuts_num = extract_sealie_cuts(glyphs, modern, numbered_ids)
    assert any(c.tier == "reviewed" and c.part == "攴" for c in cuts_num)
    export_num = tmp_path / "export_num"
    assert export_han_decompose(export_num, glyphs, cuts_num, modern)["readings"] == 1
    shard_num = next((export_num / "cuts" / "sealie@1.4.0").glob("*.json"))
    reading_num = json.loads(shard_num.read_text(encoding="utf-8"))["readings"][0]
    assert reading_num["text"] == "⿲艹&bsp:3;攴"
    assert [c["class"] for c in reading_num["cuts"]] == ["u:8279", "bsp:3", "u:6534"]

    # 4. Ledger (&X-00777;) and IDS-entity (&⿸...;) operands keep their documented x:/ids: kinds.
    ledger_ids = {"甲": ["⿰&X-00777;攴"]}
    cuts_ledger = extract_sealie_cuts(glyphs, modern, ledger_ids)
    export_ledger = tmp_path / "export_ledger"
    assert export_han_decompose(export_ledger, glyphs, cuts_ledger, modern)["readings"] == 1
    shard_ledger = next((export_ledger / "cuts" / "sealie@1.4.0").glob("*.json"))
    reading_ledger = json.loads(shard_ledger.read_text(encoding="utf-8"))["readings"][0]
    assert reading_ledger["text"] == "⿰&X-00777;攴"
    assert [c["class"] for c in reading_ledger["cuts"]] == ["x:X-00777", "u:6534"]
