"""Reviewed examples: forms a component takes at a place, held against cuts beside the component
drawn alone.

A narrow 木 at the left ends in a dot and leans; stretched to a square it is far from the 木 a font
draws alone, though nothing is wrong with it. `review/examples.tsv` names, per design, component
and place, cuts that were judged whole and clean. The limits here are tighter than those for a
component drawn alone, since an example has the design and the place of the cut.
"""

import csv
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache

import pathops

from .. import geometry as G
from .. import identifiers as I
from .. import pins
from ..pieces import Drawing
from ..resources import resource

#: Of 1,159 left forms judged by eye, 977 whole and 182 with a stroke missing or a neighbour's
#: stroke on them, 967 of the first and one of the second pass against the examples.
SKELETON_LIMIT, FILLED_LIMIT = 0.035, 0.50


@dataclass(frozen=True)
class Example:
    """One reviewed form: the glyph it is part of and the contours of that glyph it holds."""

    glyph: str
    component: str
    place: str
    contours: tuple[int, ...]

    @property
    def font(self) -> str:
        return I.split_glyph_id(self.glyph)[0]


def design_of(font: str) -> str | None:
    """The design a font belongs to: a design may be split over several files."""
    try:
        design = pins.font(font).get("design")
    except KeyError:
        return None
    return None if design is None else str(design)


@cache
def table() -> dict[tuple[str, str, str], tuple[Example, ...]]:
    """The rows of `review/examples.tsv` by design, component and place."""
    found: dict[tuple[str, str, str], list[Example]] = {}
    with (resource("review") / "examples.tsv").open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file, delimiter="\t"):
            example = Example(
                row["glyph"], row["component"], row["place"], tuple(int(index) for index in row["contours"].split())
            )
            held = example.contours
            if not held or held[0] < 0 or list(held) != sorted(set(held)):
                raise ValueError(f"{example.glyph}: the contours are not ascending indices.")
            if I.sig(example.component, example.contours) != row["sig"]:
                raise ValueError(f"{example.glyph}: the signature is not that of {example.component} and its contours.")
            design = design_of(example.font)
            if design is None:
                raise ValueError(f"{example.glyph}: the font belongs to no design.")
            found.setdefault((design, example.component, example.place), []).append(example)
    return {key: tuple(rows) for key, rows in found.items()}


def ink(example: Example, drawings: Sequence[Drawing]) -> G.Path | None:
    """The outline of an example, or None where its font is not among those being read, as when a
    design is read without all of its files."""
    drawing = next((drawing for drawing in drawings if drawing.id == example.font), None)
    glyph = None if drawing is None else drawing.glyph(I.split_glyph_id(example.glyph)[1])
    if glyph is None or example.contours[-1] >= len(glyph.contours):
        return None
    try:
        return G.union_of([glyph.paths[index] for index in example.contours])
    except pathops.PathOpsError:
        return None
