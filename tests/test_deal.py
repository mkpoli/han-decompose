import json
from collections.abc import Sequence
from typing import Literal

import numpy as np
import pytest

from han_decompose import descriptions, ids
from han_decompose import geometry as G
from han_decompose.cutters import deal, reading
from han_decompose.pieces import Drawing
from han_decompose.schema import Json, problems

from .conftest import FONT, GOLDEN
from .fonts import pinned_face
from .test_pieces import box

STACKS = GOLDEN.parent / "fixtures" / "stacks-on-shan.tsv"


def test_runs_keep_the_order_and_spreads_do_not() -> None:
    assert deal.runs([0, 1, 2], 2) == [[[0], [1, 2]], [[0, 1], [2]]]
    assert deal.runs([0, 1], 3) == []
    assert len(deal.spreads([0, 1, 2], 2)) == 6
    assert [[0], [1]] in deal.spreads([0, 1], 2) and [[1], [0]] in deal.spreads([0, 1], 2)


def test_a_fingerprint_reads_the_shape_whatever_its_size() -> None:
    small, large = box(0, 0, 100, 200), box(50, 50, 650, 250)
    first = deal.fingerprint(G.edges_of(small), small.bounds)
    second = deal.fingerprint(G.edges_of(large), large.bounds)
    assert first.shape == (deal.GRID * deal.GRID,) and deal.likeness(first, second) == 1.0
    half = deal.fingerprint(G.edges_of(box(0, 0, 50, 200)), small.bounds)
    assert deal.likeness(first, half) == 0.5
    assert deal.likeness(np.zeros(4), np.zeros(4)) == 0.0


def test_operands_of_a_row_follow_each_other_and_an_enclosure_wraps() -> None:
    assert deal.ordered((0, 0, 400, 800), (450, 0, 900, 800), "x")
    assert not deal.ordered((450, 0, 900, 800), (0, 0, 400, 800), "x")
    assert not deal.ordered((0, 0, 900, 800), (300, 0, 600, 800), "x")
    assert deal.ordered((0, 500, 900, 800), (0, 0, 900, 450), "y")
    assert not deal.ordered((0, 0, 900, 450), (0, 500, 900, 800), "y")
    assert deal.wraps((0, 0, 900, 800), (200, 0, 700, 600), deal.CLOSED["⿵"])
    assert not deal.wraps((200, 0, 700, 600), (0, 0, 900, 800), deal.CLOSED["⿵"])


def cached_table() -> descriptions.Table:
    try:
        return descriptions.table("babelstone")
    except Exception:
        pytest.skip("The pinned tables are not in the cache; run `han-decompose fetch`.")


def test_the_golden_cuts_are_what_dealing_gives() -> None:
    golden = json.loads((GOLDEN / "cuts" / FONT / "050.json").read_text(encoding="utf-8"))
    table, drawing = cached_table(), Drawing(pinned_face(FONT))
    glyph = drawing.glyph("U+50AC")
    description = table.first("催")
    assert glyph is not None and description is not None
    root = description.tree()
    inside = ids.parse("⿱山隹")
    root.children[1] = ids.Node("崔", inside.operator, inside.children, opened="⿱山隹")
    rows = deal.read(glyph, [drawing], description, root, table.glyph)
    assert len(rows) == len(golden["readings"]) == 2
    for row, wanted in zip(rows, golden["readings"], strict=True):
        for key in ("glyph", "subject", "layer", "structure", "text", "tree", "opened", "complete"):
            expected = json.loads(json.dumps(wanted.get(key)).replace("-hand:", "-deal:"))
            assert row.get(key) == expected, key
        assert row["method"] == {
            "name": "deal",
            "tool": "han-decompose",
            "version": row["method"]["version"],
            "grain": "piece",
        }
        for cut, other in zip(row["cuts"], wanted["cuts"], strict=True):
            for key in ("sig", "path", "place", "class", "contours", "box", "frame", "status"):
                assert cut[key] == other[key], key
            assert cut["id"] == other["id"].replace("-hand:", "-deal:") and cut["division"] == "machine"
    assert rows[1]["layer"] == [rows[0]["cuts"][1]["id"].rsplit("~", 1)[1]]
    # 亻 and 山 draw no window and may not come to enclose one; 隹 draws its own.
    assert [cut.get("checks") for row in rows for cut in row["cuts"]] == [
        {"windows": {"value": 0, "limit": 1, "against": f"{FONT}/U+4EBB", "pass": True}},
        None,
        {"windows": {"value": 0, "limit": 1, "against": f"{FONT}/U+5C71", "pass": True}},
        None,
    ]
    leaves = [cut for row in rows for cut in row["cuts"] if cut["class"] != "u:5D14"]
    assert all(0 < cut["evidence"]["fit"] <= 1 for cut in leaves)
    assert 0 < rows[0]["evidence"]["likeness"] <= min(cut["evidence"]["fit"] for cut in leaves)
    file = {**{key: golden[key] for key in ("format", "font", "design")}, "drawn": {}, "readings": rows, "skipped": []}
    outlines = json.loads((GOLDEN / "outlines" / FONT / "050.json").read_text(encoding="utf-8"))
    assert problems("cuts", file, outlines) == []


def test_a_glyph_with_fewer_pieces_than_operands_is_skipped() -> None:
    table, drawing = cached_table(), Drawing(pinned_face(FONT))
    glyph, description = drawing.glyph("U+5079"), table.first("偹")
    assert glyph is not None and description is not None
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(glyph, [drawing], description, description.tree(), table.glyph)
    assert skipped.value.code == "too-few-pieces" and "2 pieces for 3 elements" in skipped.value.text


def test_the_stacks_on_shan_of_ids_input_reproduce() -> None:
    """ids-input's donor-parts.json: the 138 characters BabelStone describes as a stack standing on
    山, read in Noto Sans CJK JP; 35 of them close there and 33 give ids-input's reading. Each row of
    the fixture is a character, the weakest agreement of its reading and how many pieces each leaf
    took."""
    table = cached_table()
    drawings = [Drawing(pinned_face(FONT))]
    wanted = {}
    for line in STACKS.read_text(encoding="utf-8").splitlines()[1:]:
        char, font, score, numbers = line.split("\t")
        wanted[char] = (font, float(score), [int(number) for number in numbers.split(" ")])
    chosen = []
    for char, rows in table.rows.items():
        try:
            root = rows[0].tree()
        except ValueError:
            continue
        if root.operator in deal.STACKS and root.children[-1].text == "山":
            chosen.append(char)
    assert len(chosen) == 138
    found = {}
    for char in sorted(chosen):
        selector = f"U+{ord(char):04X}"
        description = table.first(char)
        assert description is not None
        for drawing in drawings:
            glyph = drawing.glyph(selector)
            if glyph is None:
                continue
            others = [drawing, *(other for other in drawings if other is not drawing)]
            try:
                row = deal.read(glyph, others, description, description.tree(), table.glyph)
            except deal.Skipped:
                continue
            (reading,) = row
            if all(cut["status"] == "accepted" for cut in reading["cuts"]):
                pieces = [
                    sum(1 for piece in glyph.members if set(piece) <= set(cut["contours"])) for cut in reading["cuts"]
                ]
                found[char] = (drawing.id, reading["evidence"]["likeness"], pieces)
                break
    # 峃 and 峦 close, but ids-input held them against a Jigmo glyph that is no longer read.
    assert set(wanted) <= set(found) and set(found) - set(wanted) == {"峃", "峦"}
    for char, (font, likeness, taken) in wanted.items():
        assert found[char][0] == font and abs(found[char][1] - likeness) < 0.0006 and found[char][2] == taken


@pytest.mark.parametrize(
    ("char", "code"),
    [("倻", "unlike-element"), ("偰", "layout-mismatch"), ("偹", "too-few-pieces")],
)
def test_a_glyph_that_does_not_close_is_skipped_with_its_reason(char: str, code: str) -> None:
    table, drawings = cached_table(), [Drawing(pinned_face(FONT))]
    glyph, description = drawings[0].glyph(f"U+{ord(char):04X}"), table.first(char)
    assert glyph is not None and description is not None
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(glyph, drawings, description, description.tree(), table.glyph)
    assert skipped.value.code == code
    row = reading.skipped(description, skipped.value.code, skipped.value.text, f"{glyph.font}/{glyph.selector}")
    assert row["reason"] == {"code": code, "text": skipped.value.text} and row["subject"] == f"u:{ord(char):04X}"


def test_a_gate_decides_a_cut_and_names_what_its_limits_rest_on() -> None:
    table, drawing = cached_table(), Drawing(pinned_face(FONT))
    glyph, description = drawing.glyph("U+4ED9"), table.first("仙")
    assert glyph is not None and description is not None

    def gate(cutter: deal.Cutter, node: ids.Node, group: Sequence[int]) -> tuple[Json, str | Literal[False]] | None:
        if node.text != "山":
            return None
        return {"filled": {"value": 0.7, "limit": 0.6081, "against": f"{FONT}/U+5C71", "pass": False}}, "u:5C71"

    (row,) = deal.read(glyph, [drawing], description, description.tree(), table.glyph, whole=False, gate=gate)
    left, right = row["cuts"]
    assert left["status"] == "accepted" and "checks" not in left and "calibrated" not in left
    assert right["status"] == "refused" and right["calibrated"] == "u:5C71" and set(right["checks"]) == {"filled"}
    assert "redrawn" not in row["evidence"] and left["frame"] == right["frame"]
    ((held),) = deal.read(glyph, [drawing], description, description.tree(), table.glyph)
    assert 0.4 <= held["evidence"]["redrawn"] <= 1 and set(held["cuts"][1]["checks"]) == {"windows"}


def test_the_fonts_start_with_the_glyphs_own() -> None:
    table = cached_table()
    drawings = [Drawing(pinned_face("noto-serif-cjk-jp@2.003"))]
    glyph = Drawing(pinned_face(FONT)).glyph("U+4ED9")
    assert glyph is not None
    with pytest.raises(ValueError, match="start with the glyph's own"):
        deal.Cutter(glyph, drawings, table.glyph)


def test_contour_grain_deals_touching_strokes_and_class_forms() -> None:
    """At contour grain, overlapping strokes in variable Source Han faces are dealt directly without
    merging into pieces first, and documented class forms (糸/糹, 八/丷, 龹/𠔉) match."""
    table = cached_table()
    drawings = [Drawing(pinned_face("noto-serif-cjk-jp@2.003"))]
    # 紅 (⿰糸工, drawn with 糹 whose 幺 touches the three dots) and 券 (⿱龹刀, whose 丷 sits over 夫)
    for char, target, expected_len in [
        ("紅", "u:5E7A", 5),
        ("玄", "u:5E7A", 5),
        ("券", "u:4E37", 2),
    ]:
        glyph = drawings[0].glyph(f"U+{ord(char):04X}")
        description = table.first(char)
        assert glyph is not None and description is not None and glyph.grain == "contour"
        root = description.tree()
        if char == "紅":
            inside = ids.parse("⿱幺小")
            root.children[0] = ids.Node(root.children[0].text, inside.operator, inside.children, opened="⿱幺小")
        elif char == "券":
            inside = ids.parse("⿻丷夫")
            root.children[0] = ids.Node(root.children[0].text, inside.operator, inside.children, opened="⿻丷夫")
        rows = deal.read(glyph, drawings, description, root, table.glyph, whole=False, grain="auto")
        assert all(row["method"]["grain"] == "contour" for row in rows)
        cuts = [cut for row in rows for cut in row["cuts"] if cut["class"] == target]
        assert len(cuts) == 1 and len(cuts[0]["contours"]) == expected_len
        assert rows[0]["text"] == description.text and rows[0]["structure"].startswith("s.")
        file = {
            "format": "han-decompose/cuts@2.0",
            "font": glyph.font,
            "design": "source-han-serif",
            "drawn": {},
            "readings": rows,
            "skipped": [],
        }
        outlines = {
            "format": "han-decompose/outlines@2.0",
            "font": glyph.font,
            "design": "source-han-serif",
            "glyphs": {glyph.selector: glyph.record()},
        }
        assert problems("cuts", file, outlines) == []


def test_winding_coverage_and_ink_preserve_overlaps_and_counters() -> None:
    """Nonzero-winding ink keeps overlapping same-direction strokes filled and subtracts
    opposite-winding inner counters."""
    outer = box(0, 0, 100, 100)
    duplicate = box(0, 0, 100, 100)
    # Coincident same-direction contours stay filled under winding=True and have area 10000 (counted once).
    both_edges = np.concatenate([G.edges_of(outer), G.edges_of(duplicate)])
    assert float(deal.fingerprint(both_edges, outer.bounds, winding=True).mean()) == pytest.approx(1.0)
    assert abs(G.ink_of([outer, duplicate]).area) == pytest.approx(10000.0)
    # Opposite-winding inner counter (50x50 inside 100x100) subtracts to area 7500 and 75% coverage.
    counter = box(25, 25, 75, 75)
    counter.reverse()
    ring_edges = np.concatenate([G.edges_of(outer), G.edges_of(counter)])
    assert float(deal.fingerprint(ring_edges, outer.bounds, winding=True).mean()) == pytest.approx(0.75)
    assert abs(G.ink_of([outer, counter]).area) == pytest.approx(7500.0)


def test_fused_bottom_dot_skips_plangothic_fish_yuan_and_keeps_clean_hosts() -> None:
    """Plangothic's 𬵞 (⿰魚𣶒) fuses 魚's fourth 灬 dot into 𣶒 and must be skipped, while
    clean 𢏮 (⿰弓𣶒) still deals cleanly."""
    table = cached_table()
    drawing = Drawing(pinned_face("plangothic-p1@2.9.5795"))
    drawings = [drawing, Drawing(pinned_face(FONT))]
    bad = drawing.glyph("U+2CD5E")
    assert bad is not None
    bad_desc = descriptions.Description(subject="𬵞", source="babelstone", text="⿰魚𣶒")
    with pytest.raises(deal.Skipped) as skipped:
        deal.read(bad, drawings, bad_desc, bad_desc.tree(), table.glyph)
    assert skipped.value.code == "unlike-element"

    clean = drawing.glyph("U+223EE")
    assert clean is not None
    clean_desc = descriptions.Description(subject="𢏮", source="babelstone", text="⿰弓𣶒")
    rows = deal.read(clean, drawings, clean_desc, clean_desc.tree(), table.glyph)
    assert len(rows) == 1 and rows[0]["chosen"] is True
    assert [cut["class"] for cut in rows[0]["cuts"]] == ["u:5F13", "u:23D92"]

    # Right-side 灬 dot stolen into left operand: 𩾨 (⿰凡鳥) has no clean x-run and is skipped,
    # while 𤏠 (⿰夫無) skips the corrupt split and recovers the clean (1, 5) split.
    bird = drawing.glyph("U+29FA8")
    assert bird is not None
    bird_desc = descriptions.Description(subject="𩾨", source="babelstone", text="⿰凡鳥")
    with pytest.raises(deal.Skipped) as bird_skipped:
        deal.read(bird, drawings, bird_desc, bird_desc.tree(), table.glyph)
    assert bird_skipped.value.code == "unlike-element"

    wu = drawing.glyph("U+243E0")
    assert wu is not None
    wu_desc = descriptions.Description(subject="𤏠", source="babelstone", text="⿰夫無")
    wu_rows = deal.read(wu, drawings, wu_desc, wu_desc.tree(), table.glyph)
    assert len(wu_rows) == 1 and wu_rows[0]["chosen"] is True
    assert [cut["class"] for cut in wu_rows[0]["cuts"]] == ["u:592B", "u:7121"]

    # Stack 灬 dot stolen into lower operand: 𨿈 (⿱焦厶) rejects the corrupt cut where 焦's first
    # dot went to 厶, while intact 墨 (⿱黑土) still deals cleanly.
    jiao = drawing.glyph("U+28FC8")
    assert jiao is not None
    jiao_desc = descriptions.Description(subject="𨿈", source="babelstone", text="⿱焦厶")
    with pytest.raises(deal.Skipped) as jiao_skipped:
        deal.read(jiao, drawings, jiao_desc, jiao_desc.tree(), table.glyph)
    assert jiao_skipped.value.code == "unlike-element"

    mo = drawing.glyph("U+58A8")
    assert mo is not None
    mo_desc = descriptions.Description(subject="墨", source="babelstone", text="⿱黑土")
    mo_rows = deal.read(mo, drawings, mo_desc, mo_desc.tree(), table.glyph)
    assert len(mo_rows) == 1 and mo_rows[0]["chosen"] is True
    assert [cut["class"] for cut in mo_rows[0]["cuts"]] == ["u:9ED1", "u:571F"]


def test_split_surround_deals_yi_enclosure_cleanly() -> None:
    """Split enclosures (⿴衣X) deal as ⿳亠X𧘇 and reunite 亠+𧘇 into 衣 instead of leaking inner
    operands into 衣 to fill the empty middle (e.g. 襃 ⿴衣⿰𠀉呆, 裏 ⿴衣里)."""
    table = cached_table()
    serif = Drawing(pinned_face("noto-serif-cjk-jp@2.003"))
    bao = serif.glyph("U+8943")
    assert bao is not None
    bao_desc = descriptions.Description(subject="襃", source="test", text="⿴衣⿰𠀉呆")
    for grain in ("piece", "contour"):
        rows = deal.read(bao, [serif], bao_desc, bao_desc.tree(), table.glyph, grain=grain)
        cuts = {tuple(cut["path"]): cut for cut in rows[0]["cuts"]}
        assert cuts[(0,)]["class"] == "u:8863"
        assert cuts[(1, 0)]["class"] == "u:20009"
        assert cuts[(1, 1)]["class"] == "u:5446"
        # 𠀉 stays cleanly on the left (~122..396) and 呆 on the right (~337..951); neither steals 𧘇.
        assert cuts[(1, 0)]["box"][2] > 350.0
        assert cuts[(1, 0)]["box"][1] > 200.0
        assert cuts[(1, 1)]["box"][2] > 900.0

    li = serif.glyph("U+88CF")
    assert li is not None
    li_desc = descriptions.Description(subject="裏", source="test", text="⿴衣里")
    li_rows = deal.read(li, [serif], li_desc, li_desc.tree(), table.glyph, grain="contour")
    li_cuts = {tuple(cut["path"]): cut for cut in li_rows[0]["cuts"]}
    assert li_cuts[(0,)]["class"] == "u:8863"
    assert li_cuts[(1,)]["class"] == "u:91CC"
    assert li_cuts[(1,)]["box"][1] > 180.0
