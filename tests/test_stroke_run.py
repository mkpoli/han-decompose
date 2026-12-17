"""Tests for `han_decompose.cutters.stroke_run` and the `han-decompose strokes` CLI command."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from han_decompose import identifiers as I
from han_decompose import schema
from han_decompose.cli import app
from han_decompose.release import Release
from han_decompose.store import Store

FONT = "noto-sans-cjk-jp@2.004"


def test_cli_strokes_help_and_arg_validation(tmp_path: Path) -> None:
    """`han-decompose strokes` validates mutually exclusive `--run`/`--chars` without needing `[strokes]`."""
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})
    help_res = runner.invoke(app, ["strokes", "--help"])
    assert help_res.exit_code == 0
    assert "--run" in help_res.stdout
    assert "--chars" in help_res.stdout

    neither = runner.invoke(app, ["strokes", str(tmp_path / "unused")])
    assert neither.exit_code == 1
    assert "Pass exactly one of --run or --chars" in neither.output

    both = runner.invoke(app, ["strokes", str(tmp_path / "unused"), "--run", str(tmp_path / "a"), "--chars", "十"])
    assert both.exit_code == 1
    assert "Pass exactly one of --run or --chars" in both.output

    nonempty = tmp_path / "nonempty"
    nonempty.mkdir()
    (nonempty / "keep.txt").write_text("x", encoding="utf-8")
    clobber = runner.invoke(app, ["strokes", str(nonempty), "--chars", "十"])
    assert clobber.exit_code == 1
    assert "is not empty" in clobber.output

    bad_res = runner.invoke(app, ["strokes", str(tmp_path / "unused"), "--chars", "十", "--raster-size", "0"])
    assert bad_res.exit_code != 0


def test_run_from_cuts_emits_schema_valid_strokes_shards(tmp_path: Path) -> None:
    """`run_from_cuts` reconstructs strokes for accepted leaf cuts (whole & synthetic outline) and passes Release."""
    shapely = pytest.importorskip("shapely")
    pytest.importorskip("skimage")
    pytest.importorskip("scipy")
    pytest.importorskip("PIL")

    from shapely.geometry import box as sbox
    from shapely.ops import unary_union

    from han_decompose.cutters import stroke as st
    from han_decompose.cutters import stroke_run

    assert shapely is not None

    # Build a synthetic fused '古' = top '+' (十) + bottom square (口) merged into contour 0
    top_plus = unary_union([sbox(180, 620, 820, 700), sbox(460, 440, 540, 880)])
    bottom_box = sbox(240, 100, 760, 380)
    top_contours = [[c, pts] for c, pts in st.shapely_to_contours(top_plus)]
    bottom_contours = [[c, pts] for c, pts in st.shapely_to_contours(bottom_box)]
    glyph_contours = [*top_contours, *bottom_contours]

    selector = I.selector("古")
    glyph_id = I.glyph_id(FONT, selector)
    structure_text = "⿱十口"
    structure_id = I.structure_id(structure_text)
    step0 = I.step(structure_text, "deal", (0,))
    step1 = I.step(structure_text, "deal", (1,))
    cut0_id = I.cut_id(glyph_id, [step0])
    cut1_id = I.cut_id(glyph_id, [step1])

    src_run = tmp_path / "run"
    store = Store()
    store.record(
        FONT,
        selector,
        {
            "contours": glyph_contours,
            "pieces": [[0], [1]],
            "box": [180.0, 100.0, 820.0, 880.0],
            "advance": 1000.0,
        },
    )
    store.reading(
        {
            "glyph": glyph_id,
            "subject": I.component_of("古"),
            "layer": [],
            "structure": structure_id,
            "text": structure_text,
            "tree": structure_text,
            "method": {"name": "deal", "tool": "han-decompose", "grain": "subpiece"},
            "complete": True,
            "chosen": True,
            "cuts": [
                {
                    "id": cut0_id,
                    "sig": I.sig(I.component_of("十"), [0], top_contours),
                    "path": [0],
                    "place": "T",
                    "class": I.component_of("十"),
                    "contours": [0],
                    "outline": top_contours,
                    "box": [180.0, 440.0, 820.0, 880.0],
                    "division": "machine",
                    "status": "accepted",
                },
                {
                    "id": cut1_id,
                    "sig": I.sig(I.component_of("口"), [1]),
                    "path": [1],
                    "place": "B",
                    "class": I.component_of("口"),
                    "contours": [1],
                    "box": [240.0, 100.0, 760.0, 380.0],
                    "division": "machine",
                    "status": "refused",
                },
            ],
        }
    )
    store.write(src_run)

    out_dir = tmp_path / "strokes-out"
    stats = stroke_run.run_from_cuts(src_run, out_dir, raster_size=256)
    assert stats.glyphs == 1
    assert stats.cuts == 1  # refused bottom cut skipped
    assert stats.strokes == 2  # '+' splits into 2 overlapping strokes
    assert stats.shards == 1

    shard_path = out_dir / "strokes" / FONT / f"{I.shard(selector)}.json.gz"
    assert shard_path.is_file()
    shard_data = json.loads(gzip.decompress(shard_path.read_bytes()))
    assert schema.problems("strokes", shard_data) == []
    entry = shard_data["glyphs"][selector][0]
    assert entry["cut"] == cut0_id
    assert len(entry["strokes"]) == 2
    assert set(entry["outline"].keys()) == {"0", "1"}

    # Verify writing order: horizontal stroke precedes vertical stroke in '+' (十)
    from han_decompose.cutters.subpiece import contours_to_path

    b0 = contours_to_path(entry["outline"]["0"]).bounds
    b1 = contours_to_path(entry["outline"]["1"]).bounds
    assert (b0[2] - b0[0]) > (b0[3] - b0[1])  # stroke 0 is horizontal
    assert (b1[3] - b1[1]) > (b1[2] - b1[0])  # stroke 1 is vertical

    # Verify Release merges original run + strokes run cleanly with zero problems
    rel_dir = tmp_path / "release"
    rel = Release(rel_dir, "v2.0.0-test")
    rel.shards([src_run, out_dir])
    rel.indexes()
    rel.flat([])
    rel.finish("deadbeef")
    assert rel.problems == []
    assert (rel_dir / "strokes" / FONT / f"{I.shard(selector)}.json.gz").is_file()


def test_whole_cut_preserves_counter_winding_and_variation_sequences(tmp_path: Path) -> None:
    """Multi-contour whole cuts preserve inner counter holes, `reviewed-right` is included,
    and `_split_chars` keeps variation selectors attached to their base."""
    pytest.importorskip("shapely")
    pytest.importorskip("skimage")
    pytest.importorskip("scipy")
    pytest.importorskip("PIL")

    from shapely.geometry import box as sbox

    from han_decompose.cutters import stroke as st
    from han_decompose.cutters import stroke_run
    from han_decompose.cutters.subpiece import contours_to_path

    assert stroke_run._split_chars("十\uFE00 十 \U00003402\U000E0101") == ["十\uFE00", "十", "\U00003402\U000E0101"]

    # Hollow square ring: outer 900x900 minus inner 700x700 -> area 320,000 (NOT 810,000)
    ring = sbox(50, 50, 950, 950).difference(sbox(150, 150, 850, 850))
    ring_contours = [[c, pts] for c, pts in st.shapely_to_contours(ring)]
    assert len(ring_contours) == 2

    cut_id = I.cut_id(I.glyph_id(FONT, I.selector("口")), [I.step("⿰口口", "deal", (0,))])
    rec = stroke_run.extract_cut_strokes(
        ring_contours,
        {"id": cut_id, "contours": [0, 1], "status": "reviewed-right"},
        raster_size=256,
    )
    assert rec is not None
    # Union of reconstructed strokes must preserve the hollow counter (~320,000, nowhere near 810,000)
    from shapely.ops import unary_union

    rebuilt = unary_union([st.path_to_shapely(contours_to_path(c)) for c in rec["outline"].values()])
    assert abs(rebuilt.area - ring.area) / ring.area < 0.15

    # Missing outline shard with eligible readings raises FileNotFoundError
    broken = tmp_path / "broken-run"
    store = Store()
    store.reading(
        {
            "glyph": I.glyph_id(FONT, I.selector("古")),
            "subject": I.component_of("古"),
            "layer": [],
            "structure": I.structure_id("⿱十口"),
            "text": "⿱十口",
            "tree": "⿱十口",
            "method": {"name": "deal", "tool": "han-decompose", "grain": "piece"},
            "complete": True,
            "chosen": True,
            "cuts": [
                {
                    "id": I.cut_id(I.glyph_id(FONT, I.selector("古")), [I.step("⿱十口", "deal", (0,))]),
                    "sig": I.sig(I.component_of("十"), [0]),
                    "path": [0],
                    "place": "T",
                    "class": I.component_of("十"),
                    "contours": [0],
                    "box": [0.0, 0.0, 100.0, 100.0],
                    "division": "machine",
                    "status": "reviewed-right",
                }
            ],
        }
    )
    store.write(broken)
    with pytest.raises(FileNotFoundError, match="Missing outline shard"):
        stroke_run.run_from_cuts(broken, tmp_path / "out")
