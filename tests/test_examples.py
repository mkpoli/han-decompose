"""The reviewed examples: a narrow form a font draws only beside something else is a right cut, and
the same form with a neighbour's stroke on it is not."""

import csv

import pathops
import pytest

from han_decompose import descriptions, gates, pins
from han_decompose import geometry as G
from han_decompose import identifiers as I
from han_decompose.cutters import deal
from han_decompose.gates import examples
from han_decompose.ids import place
from han_decompose.pieces import Drawing
from han_decompose.resources import resource
from han_decompose.schema import Json

from .fonts import pinned_chain


def read(design: str, char: str) -> Json:
    try:
        table = descriptions.table("babelstone")
    except Exception:
        pytest.skip("The pinned tables are not in the cache; run `han-decompose fetch`.")
    drawings = [Drawing(face) for face in pinned_chain(design).faces]
    selector = f"U+{ord(char):04X}"
    home = next(drawing for drawing in drawings if drawing.glyph(selector) is not None)
    glyph, description = home.glyph(selector), table.first(char)
    assert glyph is not None and description is not None
    others = [home, *(drawing for drawing in drawings if drawing is not home)]
    return deal.read(
        glyph, others, description, description.tree(), table.glyph, gate=gates.gate(table.glyph), allow_subpiece=True
    )[0]


def test_every_row_names_a_cut_of_a_pinned_design() -> None:
    with (resource("review") / "examples.tsv").open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file, delimiter="\t"))
    assert rows and rows == sorted(rows, key=lambda row: tuple(row.values()))
    places = {place("⿰", 0), place("⿰", 1), place("⿱", 0), place("⿱", 1)}
    for row in rows:
        font, _ = I.split_glyph_id(row["glyph"])
        contours = [int(index) for index in row["contours"].split()]
        assert examples.design_of(font) == pins.font(font)["design"]
        assert row["sig"] == I.sig(row["component"], contours) and contours == sorted(set(contours))
        assert row["place"] in places
    assert sum(len(found) for found in examples.table().values()) == len(rows)


@pytest.mark.parametrize(("design", "char"), [("tw-kai", "槬"), ("tw-kai", "欔"), ("wenjin-mincho", "渾")])
def test_a_narrow_left_form_is_right_where_it_is_like_an_example(design: str, char: str) -> None:
    reading = read(design, char)
    left = reading["cuts"][0]
    assert left["place"] == "L" and left["status"] == "accepted" and "outline" not in left
    named = {check["against"] for name, check in left["checks"].items() if name in ("skeleton", "filled")}
    known = examples.table()[design, left["class"], "L"]
    assert len(named) == 1 and named <= {example.glyph for example in known}
    assert left["checks"]["skeleton"]["limit"] == examples.SKELETON_LIMIT


@pytest.mark.parametrize(("design", "char"), [("kureedo", "鱞"), ("tw-kai", "鑒")])
def test_an_accepted_cut_comes_before_an_uncut_reading_that_is_refused(design: str, char: str) -> None:
    reading = read(design, char)
    assert reading["chosen"] and reading["method"]["grain"] == "subpiece"


def test_a_neighbours_stroke_on_a_narrow_form_is_refused() -> None:
    drawings = [Drawing(face) for face in pinned_chain("tw-kai").faces]
    font = drawings[0].id
    example = examples.table()["tw-kai", "u:6728", "L"][0]
    ink = examples.ink(example, drawings)
    assert ink is not None
    against = gates.references(drawings, "U+6728")
    forms = gates.reviewed(drawings, font, "u:6728", "L")
    assert not all(row.passes for row in gates.check(ink, against).values())
    assert all(row.passes for row in gates.check(ink, against, forms).values())
    left, bottom, right, top = ink.bounds
    tip = pathops.Path()
    pen = tip.getPen()
    middle, wide = (bottom + top) / 2, (right - left) * 0.5
    pen.moveTo((right - 5, middle))
    pen.lineTo((right + wide, middle + 30))
    pen.lineTo((right + wide, middle + 70))
    pen.lineTo((right - 5, middle + 40))
    pen.closePath()
    assert not all(row.passes for row in gates.check(G.union_of([ink, tip]), against, forms).values())


def test_an_example_holds_only_for_its_own_design_and_place() -> None:
    drawings = [Drawing(face) for face in pinned_chain("tw-kai").faces]
    assert gates.reviewed(drawings, drawings[0].id, "u:6728", "L")
    assert not gates.reviewed(drawings, drawings[0].id, "u:6728", "R")
    assert not gates.reviewed(drawings, "wenjin-mincho-p0@2.101", "u:6728", "L")
