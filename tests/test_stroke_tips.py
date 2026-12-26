"""Tips of a neighbour's stroke in readings cut through fused ink. A tip widens the box of a narrow
component, which makes it more like the component drawn alone, so likeness by itself rewards it."""

import pytest

from han_decompose import descriptions
from han_decompose.cutters import deal
from han_decompose.ids import Node
from han_decompose.pieces import Drawing
from han_decompose.schema import Json

from .fonts import pinned_face


@pytest.fixture(scope="module")
def table() -> descriptions.Table:
    try:
        return descriptions.table("babelstone")
    except Exception:
        pytest.skip("The pinned tables are not in the cache; run `han-decompose fetch`.")


def read(font: str, char: str, table: descriptions.Table) -> list[Json]:
    drawing = Drawing(pinned_face(font))
    glyph, description = drawing.glyph(f"U+{ord(char):04X}"), table.first(char)
    assert glyph is not None and description is not None
    return deal.read(glyph, [drawing], description, description.tree(), table.glyph, allow_subpiece=True)


@pytest.mark.parametrize(
    ("font", "char", "contours"),
    [
        ("tw-kai@11510.1", "槬", 1),
        ("tw-kai@11510.1", "欔", 1),
        ("tw-kai@11510.1", "橘", 1),
        ("tw-kai@11510.1", "椡", 1),
        ("tw-kai@11510.1", "渾", 3),
    ],
)
def test_the_end_of_a_neighbours_bar_goes_back_to_the_neighbour(
    font: str, char: str, contours: int, table: descriptions.Table
) -> None:
    """木 in 槬 was dealt the left end of 大's bar. With it given back no stroke is cut, so the
    reading holds the font's own contours."""
    row = read(font, char, table)[0]
    assert row["method"]["grain"] == "piece"
    assert not any("outline" in cut for cut in row["cuts"])
    left, right = row["cuts"][0], row["cuts"][1]
    assert len(left["contours"]) == contours
    assert not set(left["contours"]) & set(right["contours"])


def test_a_split_stroke_belongs_where_the_ink_around_it_is(table: descriptions.Table) -> None:
    """音's long bar in 䪨 was split in two, and each part is small beside its component. The bar
    lies under 音's other strokes, so 音 keeps all of it."""
    row = read("noto-serif-cjk-jp@2.003", "䪨", table)[0]
    left, right = row["cuts"][0], row["cuts"][1]
    assert left["class"] == "u:97F3"
    assert left["box"][2] - left["box"][0] > 400
    assert right["box"][0] > left["box"][0] + 300


def test_a_cut_that_swaps_strokes_is_refused(table: descriptions.Table) -> None:
    """公 in 松 was dealt the end of 木's bar while its own first stroke stayed on 木."""
    with pytest.raises(deal.Skipped):
        read("tw-kai@11510.1", "松", table)


def test_a_stroke_of_the_components_own_stays(table: descriptions.Table) -> None:
    """忄's right dot is fused with 質 in 懫 and severed from it: small and apart like a tip, but 忄
    is short of a stroke without it and 質 is spoilt by it."""
    row = read("kureedo-full@0.5.0", "懫", table)[0]
    assert row["method"]["grain"] == "subpiece"
    assert row["cuts"][0]["class"] == "u:5FC4"
    assert len(row["cuts"][0]["outline"]) == 3


def test_the_evidence_is_that_of_the_repaired_reading(table: descriptions.Table) -> None:
    """The margin and the fits of the division that held the tip say nothing of the cuts returned."""
    row = read("tw-kai@11510.1", "槬", table)[0]
    assert "margin" not in row["evidence"]
    assert row["evidence"]["likeness"] == min(cut["evidence"]["fit"] for cut in row["cuts"])


def test_a_tip_given_to_a_split_surround_joins_the_half_it_touches() -> None:
    cutter = deal.Cutter.__new__(deal.Cutter)
    around, inner = Node("衣"), Node("里")
    cutter._split_halves = {id(around): ("亠", [3], "𧘇", [0])}
    cutter.move_half(inner, around, 4, 0)
    assert cutter._split_halves[id(around)] == ("亠", [3], "𧘇", [0, 4])
    cutter.move_half(around, inner, 4, 1)
    assert cutter._split_halves[id(around)] == ("亠", [3], "𧘇", [0])


def test_a_component_without_a_glyph_to_be_recognised_by_may_give_a_tip_back(monkeypatch: pytest.MonkeyPatch) -> None:
    cutter = deal.Cutter.__new__(deal.Cutter)
    monkeypatch.setattr(deal, "_best_alone", lambda *_: None)
    monkeypatch.setattr(cutter, "agreement", lambda *_: None, raising=False)
    assert deal._stands_without(cutter, Node("訁"), [0, 1], 1)
    monkeypatch.setattr(cutter, "agreement", lambda *_: (0.1, "font"), raising=False)
    assert not deal._stands_without(cutter, Node("訁"), [0, 1], 1)
