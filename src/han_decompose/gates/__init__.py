"""Checks a cut has to pass: is the ink handed to a component shaped like the component?

Both checks compare the cut with the component as a font draws it alone, each stretched on its own
to fill a square, so size and proportion are set aside and the figure is what is compared. A cut
is measured against every font of the chain that draws the component and keeps its best reading.

The limits were set on 山 in Noto Sans CJK JP and Plangothic: 208 cuts judged by eye (44 wrong,
164 right) and a sweep that confirmed 55 wrong ones. For any other component, and for 山 in any
other font, they are borrowed, and the cuts say so.

A cut those checks refuse is held against the reviewed examples of its design, component and place
(`examples.py`), and passes where it passes both checks against one of them.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import pathops

from .. import geometry as G
from .. import identifiers as I
from ..cutters.deal import Cutter, Gate, Skipped
from ..ids import Node
from ..pieces import Drawing
from ..schema import Json
from . import examples, filled, skeleton

#: The component whose reviewed cuts set the limits, and the fonts those cuts were read in.
CALIBRATED_ON = "山"
CALIBRATED_IN = frozenset({"noto-sans-cjk-jp@2.004", "plangothic-p1@2.9.5795", "plangothic-p2@2.9.5795"})


@dataclass(frozen=True)
class Reading:
    """One check's reading of one cut: the value to four decimals, the limit it has to stay
    under, the glyph compared with, and whether the unrounded value stayed under."""

    value: float
    limit: float
    against: str
    passes: bool


def _reading(value: float, limit: float, against: str) -> Reading:
    return Reading(round(value, 4), limit, against, not value >= limit)


@dataclass(frozen=True)
class Reference:
    """A component drawn alone in one font, prepared for both checks."""

    glyph: str
    mask: G.Array
    line: G.Array


def _prepared(name: str, ink: G.Path) -> Reference:
    rings = filled.rings(G.commands_of(ink))
    return Reference(name, filled.raster(rings, filled.SIDE), skeleton.line_from_rings(rings))


def reviewed(drawings: Sequence[Drawing], font: str, component: str, place: str) -> list[Reference]:
    """The reviewed examples of a component at a place in the design of `font`, each named by the
    glyph it is part of."""
    found = []
    for example in examples.table().get((examples.design_of(font) or "", component, place), ()):
        home = next((drawing for drawing in drawings if drawing.id == example.font), None)
        if home is None:
            continue
        key = ("example", example.glyph, component, place)
        if key not in home.kept:
            ink = examples.ink(example, drawings)
            home.kept[key] = None if ink is None else _prepared(example.glyph, ink)
        if home.kept[key] is not None:
            found.append(home.kept[key])
    return found


def references(drawings: Sequence[Drawing], selector: str) -> list[Reference]:
    """The component in every font that draws it alone, in the order of the chain."""
    found = []
    for drawing in drawings:
        key = ("gate", selector)
        if key not in drawing.kept:
            glyph = drawing.glyph(selector)
            if glyph is None or not glyph.pieces:
                drawing.kept[key] = None
            else:
                try:
                    ink = G.union_of(glyph.pieces)
                except pathops.PathOpsError:
                    drawing.kept[key] = None
                else:
                    drawing.kept[key] = _prepared(f"{drawing.id}/{selector}", ink)
        if drawing.kept[key] is not None:
            found.append(drawing.kept[key])
    return found


def check(ink: G.Path, against: Sequence[Reference], forms: Sequence[Reference] = ()) -> dict[str, Reading]:
    """Both checks of one cut's ink. The skeleton check charges only for centre line the cut adds;
    the filled check for any difference of figure. `forms` are reviewed examples, asked where the
    component drawn alone refuses the cut; both checks then have to pass against the same one."""
    found_rings = filled.rings(G.commands_of(ink))
    line = skeleton.line_from_rings(found_rings)
    away, glyph = min((skeleton.away(line, reference.line), reference.glyph) for reference in against)
    mask = filled.raster(found_rings, filled.SIDE)
    apart, other = min((1 - filled.iou(mask, reference.mask), reference.glyph) for reference in against)
    alone = {
        "skeleton": _reading(away, skeleton.LIMIT, glyph),
        "filled": _reading(apart, filled.LIMIT, other),
    }
    if all(row.passes for row in alone.values()):
        return alone
    for form in forms:
        found = {
            "skeleton": _reading(skeleton.away(line, form.line), examples.SKELETON_LIMIT, form.glyph),
            "filled": _reading(1 - filled.iou(mask, form.mask), examples.FILLED_LIMIT, form.glyph),
        }
        if all(row.passes for row in found.values()):
            return found
    return alone


def gate(glyph_of: Callable[[str], str | None], only: str | None = None) -> Gate:
    """Both checks as the dealing cutter asks for them: for each leaf that a font of the chain
    draws alone, or for the leaves that are `only`."""

    def run(cutter: Cutter, node: Node, group: Sequence[int]) -> tuple[Json, str | Literal[False]] | None:
        char = glyph_of(node.text)
        if char is None or (only is not None and char != only):
            return None
        against = references(cutter.drawings, f"U+{ord(char):04X}")
        if not against and only is not None:
            raise Skipped("no-reference-glyph", f"no font of the chain draws {only} to hold a cut against")
        if not against:
            return None
        try:
            ink = G.union_of([cutter.pieces[index] for index in group])
        except pathops.PathOpsError as error:
            raise Skipped("does-not-tile", "the outlines of a group of pieces could not be merged") from error
        place = cutter.places.get(id(node), "")
        found = check(ink, against, reviewed(cutter.drawings, cutter.glyph.font, I.component_of(char), place))
        records = {
            name: {"value": row.value, "limit": row.limit, "against": row.against, "pass": row.passes}
            for name, row in found.items()
        }
        calibrated = char == CALIBRATED_ON and cutter.glyph.font in CALIBRATED_IN
        return records, I.component_of(char) if calibrated else False

    return run
