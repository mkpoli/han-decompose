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


def test_cli_strokes_help_and_arg_validation() -> None:
    """`han-decompose strokes` validates mutually exclusive `--run`/`--chars` without needing `[strokes]`."""
    runner = CliRunner()
    help_res = runner.invoke(app, ["strokes", "--help"])
    assert help_res.exit_code == 0
    assert "--run" in help_res.stdout
    assert "--chars" in help_res.stdout

    neither = runner.invoke(app, ["strokes", "/tmp/unused"])
    assert neither.exit_code == 1
    assert "Pass exactly one of --run or --chars" in neither.output

    both = runner.invoke(app, ["strokes", "/tmp/unused", "--run", "/tmp/a", "--chars", "十"])
    assert both.exit_code == 1
    assert "Pass exactly one of --run or --chars" in both.output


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

    # Verify Release merges original run + strokes run cleanly with zero problems
    rel_dir = tmp_path / "release"
    rel = Release(rel_dir, "v2.0.0-test")
    rel.shards([src_run, out_dir])
    rel.indexes()
    rel.flat([])
    rel.finish("deadbeef")
    assert rel.problems == []
    assert (rel_dir / "strokes" / FONT / f"{I.shard(selector)}.json.gz").is_file()
