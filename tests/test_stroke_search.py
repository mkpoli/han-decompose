"""Plain strokes told apart by their outlines, and looked up by size."""

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from typer.testing import CliRunner

from han_decompose import pins
from han_decompose import stroke_search as S
from han_decompose.cli import app
from han_decompose.outline import Contour, Face
from han_decompose.stroke_page import page, path_of

Shape = list[tuple[float, float]]
LEVEL: Shape = [(100, 400), (100, 440), (700, 440), (700, 400)]
UPRIGHT: Shape = [(380, 0), (380, 800), (420, 800), (420, 0)]


def contour(shape: Shape) -> Contour:
    return "M" + "L" * (len(shape) - 1), [round(value * 100) for point in shape for value in point]


def kind(shape: Shape) -> str | None:
    found = S.measure(S.ring_of(contour(shape)))
    return None if found is None else found.kind


@pytest.mark.parametrize("turn", [1, -1])
@pytest.mark.parametrize(
    ("name", "shape"),
    [
        ("一", LEVEL),
        ("丨", UPRIGHT),
        # With the triangle of a serif at its right end.
        ("一", [(0, 0), (0, 30), (780, 30), (830, 90), (890, 20), (890, 0)]),
        # Pressed at the top, thinning to the lower left.
        ("丿", [(500, 800), (560, 760), (420, 400), (110, 100), (100, 110), (380, 420)]),
        # A short hook, and a long one that hangs to a point.
        ("亅", [(140, 380), (200, 380), (200, 40), (160, 0), (0, 0), (0, 20), (110, 40), (140, 70)]),
        ("亅", [(150, 1000), (200, 1000), (200, 90), (170, 0), (140, 0), (120, 50), (0, 90), (0, 100), (150, 110)]),
        # The left leg of 月.
        ("丿", [(100, 900), (160, 870), (160, 300), (130, 120), (20, 0), (10, 5), (80, 130), (100, 300)]),
        # Pressed at the lower left, thinning to the upper right.
        ("㇀", [(100, 100), (80, 160), (400, 340), (405, 330)]),
        ("㇏", [(200, 700), (225, 715), (640, 210), (580, 170)]),
        ("丶", [(200, 700), (215, 710), (310, 610), (270, 575)]),
        ("丶", [(100, 200), (140, 200), (160, 0), (120, 0)]),
        ("亅", [(480, 800), (530, 800), (530, 0), (500, -30), (380, 40), (380, 60), (480, 40)]),
    ],
)
def test_a_plain_stroke_is_named_whichever_way_it_is_drawn(name: str, shape: Shape, turn: int) -> None:
    assert kind(shape[::turn]) == name


@pytest.mark.parametrize(
    "shape",
    [
        # 十, 丁 and ㇄ in one contour each, a square, and 乛.
        [(0, 380), (0, 420), (380, 420), (380, 800), (420, 800), (420, 420), (800, 420), (800, 380), (420, 380),
         (420, 0), (380, 0), (380, 380)],
        [(0, 760), (0, 800), (800, 800), (800, 760), (420, 760), (420, 0), (380, 0), (380, 760)],
        [(0, 800), (40, 800), (40, 40), (800, 40), (800, 0), (0, 0)],
        [(0, 0), (0, 400), (400, 400), (400, 0)],
        [(0, 400), (0, 440), (700, 440), (700, 400), (640, 280), (620, 285), (650, 400)],
        # 厂 and 丅 whose bars are thinner than a section's distance from the end.
        [(0, 0), (0, 900), (460, 900), (460, 882), (50, 882), (50, 0)],
        [(0, 882), (0, 900), (460, 900), (460, 882), (250, 882), (250, 0), (200, 0), (200, 882)],
        # A level stroke with a branch thinner than the step between sections, and one turning up.
        [(0, 0), (0, 50), (444, 50), (444, 250), (456, 250), (456, 50), (900, 50), (900, 0), (456, 0), (456, -200),
         (444, -200), (444, 0)],
        [(0, 0), (900, 0), (900, 200), (850, 200), (850, 50), (0, 50)],
        # An upright and a level stroke, each with a short bar joined near an end.
        [(0, 0), (0, 620), (-100, 620), (-100, 680), (0, 680), (0, 800), (80, 800), (80, 0)],
        [(0, 0), (0, 80), (620, 80), (620, 180), (680, 180), (680, 80), (800, 80), (800, 0)],
        # The left side and the top of 冂.
        [(0, 0), (0, 660), (470, 660), (470, 630), (60, 630), (60, 0)],
        # A speck, and the bent stroke of 巛.
        [(0, 0), (0, 3), (20, 3), (20, 0)],
        [(200, 400), (240, 400), (90, 200), (160, 0), (120, 0), (40, 200)],
        # A slanting 丁.
        [(40, 760), (120, 840), (880, 80), (920, 120), (160, 880), (240, 960), (200, 1000), (0, 800)],
    ],
)  # fmt: skip
def test_what_branches_turns_or_is_square_is_no_plain_stroke(shape: Shape) -> None:
    assert kind(shape) is None


def test_thickness_and_slope_are_those_of_the_body() -> None:
    found = S.measure(S.ring_of(contour([(x, y + x * 0.1) for x, y in LEVEL])))
    assert found is not None
    assert found.thickness == pytest.approx(40 * np.cos(np.arctan(0.1)), abs=0.3)
    assert found.slope == pytest.approx(5.7, abs=0.1)


def moved(shape: Shape, x: float, y: float) -> Shape:
    return [(a + x, b + y) for a, b in shape]


def gaps(*shapes: Shape) -> list[float]:
    return [stroke.gap for stroke in S.strokes_of("U+4E00", [contour(shape) for shape in shapes])]


def test_a_gap_is_the_least_distance_to_other_ink() -> None:
    assert gaps(LEVEL) == [S.FAR]
    assert gaps(LEVEL, moved(LEVEL, 0, 70)) == [30, 30]
    # The nearest points are on an edge of one and a corner of the other.
    assert gaps(LEVEL, [(380, 450), (390, 470), (400, 460), (390, 440.5)])[0] == 0
    assert gaps(LEVEL, [(380, 450), (390, 470), (400, 460), (390, 445)])[0] == 5


def test_a_curve_nearer_than_a_unit_touches() -> None:
    bowed = "MQ2LL", [value * 100 for value in (100, 48.9, 300, 32.9, 500, 48.9, 500, 100, 100, 100)]
    level = contour([(0, 0), (0, 40), (600, 40), (600, 0)])
    (stroke,) = (s for s in S.strokes_of("U+4E00", [level, (bowed[0], [round(v) for v in bowed[1]])]) if not s.contour)
    assert stroke.touches


def test_strokes_that_cross_meet_or_lie_on_ink_touch() -> None:
    # No corner of either lies in the other where they cross.
    assert gaps(LEVEL, UPRIGHT) == [0, 0]
    assert gaps(LEVEL, moved(LEVEL, 0, 40)) == [0, 0]
    block: Shape = [(0, 0), (0, 900), (900, 900), (900, 0)]
    assert gaps(LEVEL, block) == [0]


def test_a_counter_is_no_stroke_and_a_stroke_in_a_counter_is_free() -> None:
    outer: Shape = [(0, 0), (0, 900), (900, 900), (900, 0)]
    slot = moved(LEVEL, 0, 0)[::-1]
    assert gaps(outer, slot) == []
    # A shape with a slot cut out of it is no single stroke, even lying on other ink.
    assert gaps(LEVEL, moved([(200, 10), (400, 10), (400, 20), (200, 20)], 0, 400), outer) == []
    window: Shape = [(60, 60), (840, 60), (840, 840), (60, 840)]
    assert gaps(outer, window, LEVEL) == [40]


def font(path: Path) -> Path:
    """一 600 × 40; 二 with a stroke of 400 × 40 and one of 620 × 42; 十 of two crossing contours;
    the letter A drawn as 一."""
    drawn: dict[str, list[Shape]] = {
        "yi": [LEVEL],
        "er": [
            [(200, 600), (200, 640), (600, 640), (600, 600)],
            [(100, 100), (100, 142), (720, 142), (720, 100)],
        ],
        "shi": [LEVEL, UPRIGHT],
    }
    glyphs = {".notdef": TTGlyphPen(None).glyph()}
    for name, shapes in drawn.items():
        pen = TTGlyphPen(None)
        for shape in shapes:
            pen.moveTo(shape[0])
            for point in shape[1:]:
                pen.lineTo(point)
            pen.closePath()
        glyphs[name] = pen.glyph()
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(list(glyphs))
    builder.setupCharacterMap({0x41: "yi", 0x4E00: "yi", 0x4E8C: "er", 0x5341: "shi", 0xF92E: "yi"})
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics({name: (1000, 0 if name == ".notdef" else 100) for name in glyphs})
    builder.setupHorizontalHeader(ascent=880, descent=-120)
    builder.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    builder.setupOS2()
    builder.setupPost()
    builder.save(path)
    return path


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A cache in which the regular style is the small font, its index written in this process."""
    path = font(tmp_path / "test.ttf")
    row = {"id": "test@1", "name": "Test", "version": "1", "upem": 1000}
    monkeypatch.setattr(pins, "chain", lambda design: [row, {**row, "id": "test-b@1"}])
    monkeypatch.setattr(Face, "pinned", classmethod(lambda cls, name, cache=None, fetch=False: cls(row, path)))
    face = Face(row, path)
    assert S.ideographs(face) == ["U+4E00", "U+4E8C", "U+5341"]
    found = [stroke for name in S.ideographs(face) for stroke in S.strokes_of(name, face.contours(name) or [])]
    S.write_index(S.index_path("test@1", tmp_path), iter(found))
    assert list(S.index("test@1", cache=tmp_path)) == found
    return tmp_path


def test_the_nearest_free_strokes_come_first(cache: Path) -> None:
    hits = S.find("regular", "一", 610, 42, cache=cache)
    assert [(hit.stroke.character, hit.stroke.contour) for hit in hits] == [("二", 1), ("一", 0), ("二", 0)]
    assert hits[0].distance == pytest.approx(np.log(620 / 610), abs=1e-4)
    assert hits[0].outline[0] == "MLLL" and hits[0].font == "test@1"


def test_strokes_that_touch_are_listed_when_asked_for(cache: Path) -> None:
    assert S.find("regular", "丨", height=800, cache=cache) == []
    (hit,) = S.find("regular", "丨", height=800, touching=True, cache=cache)
    assert hit.stroke.touches and hit.distance == 0


def test_an_index_is_the_same_bytes_each_time(cache: Path) -> None:
    path = S.index_path("test@1", cache)
    before = path.read_bytes()
    S.write_index(path, iter(S.index("test@1", cache=cache)))
    assert path.read_bytes() == before


def test_a_slope_is_held_against_the_line_and_no_direction() -> None:
    stroke = S.Stroke("U+4E28", 0, "丨", (0, 0, 40, 800), 40, 91, S.FAR)
    assert S.distance(stroke, slope=-89) == 0
    assert S.turn(91, -89) == 0
    assert S.distance(stroke, slope=85) == pytest.approx(6 / S.SLOPE)


def test_a_wish_that_names_nothing_to_search_is_refused(cache: Path) -> None:
    wishes: list[dict[str, Any]] = [
        {"style": "kai", "kind": "一", "width": 600},
        {"style": "regular", "kind": "口", "width": 600},
        {"style": "regular", "kind": "一"},
        {"style": "regular", "kind": "一", "width": 0},
        {"style": "regular", "kind": "一", "width": float("nan")},
        {"style": "regular", "kind": "一", "width": 600, "font": "noto-sans-cjk-jp@2.004"},
    ]
    for wish in wishes:
        with pytest.raises(ValueError):
            S.find(**wish, cache=cache)


def test_every_style_names_a_design_of_the_registry() -> None:
    for style in S.STYLES:
        assert S.font_of(style) == pins.design(S.STYLES[style])["chain"][0]


def test_the_command_prints_a_table_json_and_a_page(cache: Path) -> None:
    asked = ["find-strokes", "regular", "一", "--width", "610", "--cache", str(cache)]
    table = CliRunner().invoke(app, asked).stdout.splitlines()
    assert table[0].startswith("character\tselector\tcontour") and table[1].startswith("二\tU+4E8C\t1\t620")
    html = cache / "page.html"
    data = json.loads(CliRunner().invoke(app, [*asked, "--json", "--html", str(html)]).stdout)
    assert data["font"] == "test@1" and data["strokes"][0]["path"] == "M100 100L100 142L720 142L720 100Z"
    assert html.read_text(encoding="utf-8").count("<li>") == 3
    assert CliRunner().invoke(app, ["find-strokes", "regular", "一"]).exit_code == 1


def test_a_page_says_when_nothing_was_found(cache: Path) -> None:
    assert "No strokes found" in page("丿", [], {}, Face.pinned("test@1"))


def test_path_data_puts_a_point_between_two_off_the_curve() -> None:
    assert path_of(("MQ3", [0, 0, 1000, 0, 1000, 1000, 0, 1000])) == "M0 0Q10 0 10 5Q10 10 0 10Z"
    assert path_of(("Q4*", [0, 0, 0, 1000, 1000, 1000, 1000, 0])).startswith("M5 0Q0 0 0 5")
