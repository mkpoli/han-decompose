"""Deal a glyph's pieces out to the components of its description.

No boundary is invented: the pieces are the font's own, and the one question asked at each node of
a description is which pieces fall to which operand. The operands of a row or a stack follow each
other, so the pieces are sorted along that axis and only the divisions that keep the order are
tried; the operands of an enclosure or an overlay share each other's extent, so every way of
dealing the pieces out is tried, less those that put the enclosing operand inside the other.

A division is judged by shape. Each group of pieces is fingerprinted (its ink as coverage over a
grid on its own box) and compared with the component it would belong to as a font draws that
component alone. Scaling to the box is what lets 山 squashed under another component be
recognised as 山. The division whose groups agree best wins, and it has to win by a margin.
"""

from collections.abc import Callable, Sequence
from itertools import pairwise
from typing import Literal

import numpy as np
import pathops
from fontTools.pens.transformPen import TransformPen

from .. import geometry as G
from .. import identifiers as I
from ..descriptions import Description
from ..ids import Node, leaves, walk
from ..pieces import Drawing, Glyph
from ..schema import Json, place_of
from ..schema import box as contour_box
from . import reading, subpiece

#: Cells across the square a shape is fingerprinted on, and samples per cell.
GRID = 16
SUBSAMPLE = 4
#: A group of pieces looks at least this much like the component claiming it. The floor only
#: rejects nonsense; the same component squashed into a stack never scores near 1.
MIN_LIKENESS = 0.30
#: The winning division beats the next one by this much.
MIN_MARGIN = 0.015
#: Slack on each side, in units, for a boundary two components share.
REACH = 12.0
#: The most divisions tried at an enclosure or an overlay.
MOST_DEALS = 4096

#: The sides an enclosure closes around what it holds. ⿻ overlays its operands and closes nothing.
CLOSED: dict[str, tuple[str, ...]] = {
    "⿴": ("top", "bottom", "left", "right"),
    "⿵": ("top", "left", "right"),
    "⿶": ("bottom", "left", "right"),
    "⿷": ("top", "bottom", "left"),
    "⿼": ("top", "bottom", "right"),
    "⿸": ("top", "left"),
    "⿹": ("top", "right"),
    "⿺": ("bottom", "left"),
    "⿽": ("bottom", "right"),
}
STACKS = ("⿱", "⿳")
ROWS = ("⿰", "⿲")

#: Split enclosures whose outer component separates into two disconnected bands around the inner
#: operand rather than a 4-sided frame. Dealing them as a 3-part stack or row and reuniting the
#: halves avoids matching an empty middle against a compact standalone glyph (e.g. 襃 ⿴衣⿰𠀉呆,
#: 裏 ⿴衣里, 哀 ⿴衣口, 街 ⿴行圭).
SPLIT_SURROUNDS: dict[str, tuple[str, str, str]] = {
    "衣": ("⿳", "亠", "𧘇"),
    "行": ("⿲", "彳", "亍"),
}


#: What a leaf opens into: the node and the components opened above it give a node with the
#: component's own operator and operands, or None to leave the leaf whole.
Opener = Callable[[Node, Sequence[str]], Node | None]


class Skipped(Exception):
    """A glyph that cannot be accounted for, with the reason as a code of the format and a
    sentence."""

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code, self.text = code, text


def count(number: int, thing: str) -> str:
    """`1 piece`, `2 pieces`."""
    return f"{number} {thing}" + ("" if number == 1 else "s")


def fingerprint(edges: G.Array, box: G.Box, *, winding: bool = False) -> G.Array:
    """How much ink sits in each cell of a square grid over a box, as coverage fractions: a
    component is drawn with heavier strokes when it is squashed, and coverage survives that where
    a silhouette does not."""
    return G.coverage(edges, box, GRID, SUBSAMPLE, winding=winding).ravel()


#: Documented positional and level-1 unifiable class members (`docs/design.md`, 2.5) used when a
#: glyph draws a component in a contextual shape while a source writes its canonical form.
CLASS_FORMS: dict[str, tuple[str, ...]] = {
    "糸": ("糸", "糹", "纟", "⺰"),
    "糹": ("糹", "糸", "纟", "⺰"),
    "龹": ("龹", "𠔉"),
    "𠔉": ("𠔉", "龹"),
    "示": ("示", "礻", "⺬", "⺭"),
    "礻": ("礻", "示", "⺬", "⺭"),
    "水": ("水", "氵"),
    "手": ("手", "扌"),
    "人": ("人", "亻"),
    "心": ("心", "忄", "⺖"),
    "刀": ("刀", "刂"),
    "犬": ("犬", "犭"),
    "言": ("言", "訁", "讠"),
    "金": ("金", "釒", "钅"),
    "食": ("食", "飠", "饣", "⻠", "𩙿"),
    "衣": ("衣", "衤"),
    "肉": ("肉", "⺼", "月"),
    "月": ("月", "⺼", "⺝"),
    "玉": ("玉", "王", "𤣩"),
    "王": ("王", "玉", "𤣩"),
    "火": ("火", "灬"),
    "艸": ("艸", "艹", "⺾", "⺿"),
    "艹": ("艹", "艸", "⺾", "⺿"),
    "竹": ("竹", "⺮", "𥫗"),
    "⺮": ("⺮", "竹", "𥫗"),
    "𥫗": ("𥫗", "竹", "⺮"),
    "网": ("网", "罒", "⺲", "⺫"),
    "罒": ("罒", "网", "⺲", "⺫"),
    "几": ("几", "𠘨", "⺇"),
    "辵": ("辵", "辶", "⻌", "⻍"),
    "辶": ("辶", "辵", "⻌", "⻍"),
    "冃": ("冃", "⺜"),
    "邑": ("邑", "阝", "⻏"),
    "阜": ("阜", "阝", "⻖"),
    "阝": ("阝", "⻖", "⻏"),
    "攴": ("攴", "攵"),
    "攵": ("攵", "攴"),
    "老": ("老", "耂"),
    "耂": ("耂", "老"),
    "牛": ("牛", "牜"),
    "牜": ("牜", "牛"),
    "足": ("足", "⻊", "𧾷"),
    "爪": ("爪", "爫"),
    "羊": ("羊", "𦍌", "⺶"),
    "⺶": ("⺶", "羊", "𦍌"),
    "止": ("止", "𣥂"),
    "疋": ("疋", "𤴓"),
    "又": ("又", "𠂇"),
    "𭕄": ("𭕄", "⺍", "⺌"),
    "⺍": ("⺍", "𭕄", "⺌"),
    "䒑": ("䒑", "丷"),
    "丷": ("丷", "䒑"),
    "户": ("户", "戶", "戸"),
    "戶": ("戶", "户", "戸"),
    "戸": ("戸", "戶", "户"),
}


def likeness(left: G.Array, right: G.Array) -> float:
    """Agreement between two fingerprints, 1 for the same ink everywhere."""
    total = float(np.maximum(left, right).sum())
    return float(np.minimum(left, right).sum()) / total if total else 0.0


def _dilate(grid: G.Array) -> G.Array:
    """One-cell 3×3 max dilation on the GRID×GRID fingerprint."""
    square = grid.reshape(GRID, GRID)
    padded = np.pad(square, 1, mode="constant")
    out = square.copy()
    for dy in range(3):
        for dx in range(3):
            out = np.maximum(out, padded[dy : dy + GRID, dx : dx + GRID])
    return out.ravel()


def soft_likeness(left: G.Array, right: G.Array) -> float:
    """Blended strict + 1-cell dilated likeness so compressed contextual strokes (such as squashed
    八/丷 or narrow 幺) still match without accepting unrelated shapes."""
    strict = likeness(left, right)
    dl, dr = _dilate(left), _dilate(right)
    sum_l, sum_r = float(left.sum()), float(right.sum())
    if not sum_l or not sum_r:
        return strict
    prec = float(np.minimum(left, dr).sum()) / sum_l
    rec = float(np.minimum(right, dl).sum()) / sum_r
    soft = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    return 0.60 * strict + 0.40 * soft


def standing(drawing: Drawing, selector: str) -> G.Array | None:
    """The fingerprint of a glyph as a font draws it alone, on its own box."""
    key = ("whole", selector)
    if key not in drawing.kept:
        glyph = drawing.glyph(selector)
        drawing.kept[key] = (
            fingerprint(np.concatenate([glyph.edges(i) for i in range(len(glyph.pieces))]), G.box_of(glyph.pieces))
            if glyph is not None and glyph.pieces
            else None
        )
    found: G.Array | None = drawing.kept[key]
    return found


def runs(pieces: Sequence[int], parts: int) -> list[list[list[int]]]:
    """Every way to cut an ordered list of pieces into `parts` runs, none empty."""
    if parts == 1:
        return [[list(pieces)]]
    out = []
    for cut in range(1, len(pieces) - parts + 2):
        for rest in runs(pieces[cut:], parts - 1):
            out.append([list(pieces[:cut]), *rest])
    return out


def spreads(pieces: Sequence[int], parts: int) -> list[list[list[int]]]:
    """Every way to deal an unordered list of pieces into `parts` groups, none empty."""
    if parts == 1:
        return [[list(pieces)]]
    out = []
    for mask in range(1, 1 << len(pieces)):
        head = [piece for index, piece in enumerate(pieces) if mask >> index & 1]
        tail = [piece for index, piece in enumerate(pieces) if not mask >> index & 1]
        if len(tail) < parts - 1:
            continue
        for rest in spreads(tail, parts - 1):
            out.append([head, *rest])
    return out


def wraps(outer: G.Box, inner: G.Box, sides: Sequence[str]) -> bool:
    """Whether one extent closes around another on the sides the operator closes. On the sides it
    leaves open the held component runs out past the other, so nothing is asked there."""
    for side in sides:
        if side == "top" and outer[3] < inner[3] - REACH:
            return False
        if side == "bottom" and outer[1] > inner[1] + REACH:
            return False
        if side == "left" and outer[0] > inner[0] + REACH:
            return False
        if side == "right" and outer[2] < inner[2] - REACH:
            return False
    return True


def ordered(first: G.Box, second: G.Box, axis: str, max_overlap: float = 0.5) -> bool:
    """Whether two extents follow each other along the axis the operator runs on: the earlier one
    starts and ends earlier, its centre precedes the other's, and neither stands inside the other's
    span. At `contour` grain, sweeping legs (龹 over 㔾/刀/力) and thin heads (㇒ over 糸) overlap
    further than plain boxes, so a larger `max_overlap` fraction of the narrower span is allowed
    while containment is still refused."""
    low, high = (1, 3) if axis == "y" else (0, 2)
    c_first = (first[low] + first[high]) / 2
    c_second = (second[low] + second[high]) / 2
    if axis == "y":
        if first[1] <= second[1] - REACH or first[3] <= second[3] - REACH or c_first <= c_second:
            return False
    elif first[0] >= second[0] + REACH or first[2] >= second[2] + REACH or c_first >= c_second:
        return False
    overlap = min(first[high], second[high]) - max(first[low], second[low])
    narrower = min(first[high] - first[low], second[high] - second[low])
    return overlap < max_overlap * narrower if narrower > 0 else True


def _box_gap(a: G.Box, b: G.Box) -> float:
    """Euclidean distance between two axis-aligned boxes (0 when touching or overlapping)."""
    dx = max(0.0, a[0] - b[2], b[0] - a[2])
    dy = max(0.0, a[1] - b[3], b[1] - a[3])
    return float(np.hypot(dx, dy))


def _layout_slots(operator: str, arity: int) -> list[G.Box]:
    """Canonical y-up [0..1000] operand slots for synthesizing a compound IDS template."""
    if operator == "⿰":
        return [(0.0, 0.0, 480.0, 1000.0), (520.0, 0.0, 1000.0, 1000.0)]
    if operator == "⿲":
        return [(0.0, 0.0, 310.0, 1000.0), (345.0, 0.0, 655.0, 1000.0), (690.0, 0.0, 1000.0, 1000.0)]
    if operator == "⿱":
        return [(0.0, 520.0, 1000.0, 1000.0), (0.0, 0.0, 1000.0, 480.0)]
    if operator == "⿳":
        return [(0.0, 690.0, 1000.0, 1000.0), (0.0, 345.0, 1000.0, 655.0), (0.0, 0.0, 1000.0, 310.0)]
    if operator == "⿴":
        return [(0.0, 0.0, 1000.0, 1000.0), (220.0, 220.0, 780.0, 780.0)]
    if operator == "⿵":
        return [(0.0, 0.0, 1000.0, 1000.0), (220.0, 0.0, 780.0, 720.0)]
    if operator == "⿶":
        return [(0.0, 0.0, 1000.0, 1000.0), (220.0, 280.0, 780.0, 1000.0)]
    if operator == "⿷":
        return [(0.0, 0.0, 1000.0, 1000.0), (280.0, 220.0, 1000.0, 780.0)]
    if operator == "⿼":
        return [(0.0, 0.0, 1000.0, 1000.0), (0.0, 220.0, 720.0, 780.0)]
    if operator == "⿸":
        return [(0.0, 0.0, 1000.0, 1000.0), (300.0, 0.0, 1000.0, 700.0)]
    if operator == "⿹":
        return [(0.0, 0.0, 1000.0, 1000.0), (0.0, 0.0, 700.0, 700.0)]
    if operator == "⿺":
        return [(0.0, 0.0, 1000.0, 1000.0), (300.0, 300.0, 1000.0, 1000.0)]
    if operator == "⿽":
        return [(0.0, 0.0, 1000.0, 1000.0), (0.0, 300.0, 700.0, 1000.0)]
    return [(0.0, 0.0, 1000.0, 1000.0)] * arity


def _aspect_similarity(a: G.Box, b: G.Box) -> float:
    """Agreement in aspect ratio between two boxes, in (0, 1]."""
    wa, ha = max(a[2] - a[0], 1.0), max(a[3] - a[1], 1.0)
    wb, hb = max(b[2] - b[0], 1.0), max(b[3] - b[1], 1.0)
    return float(np.exp(-abs(np.log((wa / ha) / (wb / hb)))))


class Cutter:
    """Deals one glyph's pieces (or individual contours at `contour` grain) to the nodes of a
    description.

    `drawings` are the fonts a component is looked for in, the glyph's own first. `glyph_of` gives
    the character a component is drawn as alone, or None for one that has no glyph.
    """

    def __init__(
        self,
        glyph: Glyph,
        drawings: Sequence[Drawing],
        glyph_of: Callable[[str], str | None],
        grain: Literal["piece", "contour"] = "piece",
        *,
        units: Sequence[G.Path] | None = None,
        unit_members: Sequence[Sequence[int]] | None = None,
        synthetic_units: frozenset[int] = frozenset(),
        edges_cache: dict[int, G.Array] | None = None,
    ):
        if not drawings or drawings[0].id != glyph.font:
            raise ValueError(f"The fonts a component is looked for in start with the glyph's own, {glyph.font}.")
        self.glyph, self.drawings, self.glyph_of = glyph, drawings, glyph_of
        self.grain: Literal["piece", "contour"] = grain
        self.pieces = list(units) if units is not None else (glyph.paths if grain == "contour" else glyph.pieces)
        self._unit_members = (
            [list(m) for m in unit_members] if unit_members is not None else None
        )
        self._synthetic_units = synthetic_units
        self._custom_edges: dict[int, G.Array] = {}
        self._shared_edges = edges_cache
        if units is not None:
            self._unit_edges: Callable[[int], G.Array] = self._cached_custom_edges
        else:
            self._unit_edges = glyph.contour_edges if grain == "contour" else glyph.edges
        self._prints: dict[tuple[int, ...], G.Array] = {}
        self._boxes: dict[tuple[int, ...], G.Box] = {}
        self._piece_bounds: list[G.Box] = [p.bounds for p in self.pieces]
        self._synth_templates: dict[str, tuple[G.Array, bool, G.Box] | None] = {}
        self._split_halves: dict[int, tuple[str, list[int], str, list[int]]] = {}
        self._used_layout_fallback = False
        #: The place of each node in its parent, known once the tree is dealt.
        self.places: dict[int, str] = {}
        #: The weakest agreement at each node dealt, and the margin it was won by.
        self.marks: list[float] = []
        self.margins: list[float] = []

    def _cached_custom_edges(self, index: int) -> G.Array:
        if index not in self._custom_edges:
            piece = self.pieces[index]
            if self._shared_edges is not None:
                pid = id(piece)
                cached = self._shared_edges.get(pid)
                if cached is None:
                    cached = G.edges_of(piece)
                    self._shared_edges[pid] = cached
                self._custom_edges[index] = cached
            else:
                self._custom_edges[index] = G.edges_of(piece)
        return self._custom_edges[index]

    def split_mates(self, index: int) -> list[int]:
        """The other sub-pieces of the fused piece that unit `index` was split from."""
        if index not in self._synthetic_units or self._unit_members is None:
            return []
        members = self._unit_members[index]
        return [
            other
            for other in sorted(self._synthetic_units)
            if other != index and self._unit_members[other] == members
        ]

    def move_half(self, source: Node, target: Node, index: int, mate: int | None) -> None:
        """Take unit `index` out of the half of a split surround it is in, and put it in the half
        that holds `mate`."""
        for node, goes in ((source, False), (target, True)):
            halves = self._split_halves.get(id(node))
            if halves is None:
                continue
            first, upper, second, lower = halves
            groups = [[unit for unit in group if unit != index] for group in (upper, lower)]
            if goes:
                into = next((group for group in groups if mate in group), groups[0])
                into.append(index)
                into.sort()
            if all(groups):
                self._split_halves[id(node)] = (first, groups[0], second, groups[1])
            else:
                del self._split_halves[id(node)]

    def pieces_held(self, group: Sequence[int]) -> int:
        """How many of the glyph's own pieces `group` holds, whole or in part."""
        if self._unit_members is None:
            return len(group)
        split = {tuple(self._unit_members[index]) for index in group if index in self._synthetic_units}
        return len(split) + sum(index not in self._synthetic_units for index in group)

    def has_synthetic(self, group: Sequence[int]) -> bool:
        """Whether `group` includes a sub-piece split from a fused contour and lacks another of the
        same one: a group that holds them all holds the contour as the font draws it."""
        held = set(group)
        return any(not held.issuperset(self.split_mates(index)) for index in held & self._synthetic_units)

    def contours_of(self, group: Sequence[int]) -> list[int]:
        """The font contour indices owned by `group`."""
        if self._unit_members is not None:
            return sorted({c for index in group for c in self._unit_members[index]})
        return sorted(group) if self.grain == "contour" else self.glyph.contours_of(group)

    def group_print(self, group: Sequence[int]) -> G.Array:
        key = tuple(sorted(group))
        if key not in self._prints:
            edges = np.concatenate([self._unit_edges(index) for index in key])
            self._prints[key] = fingerprint(edges, self.extent(key), winding=self.grain == "contour")
        return self._prints[key]

    def extent(self, group: Sequence[int]) -> G.Box:
        """The box of a group's ink once its units are merged."""
        key = tuple(sorted(group))
        if key not in self._boxes:
            if len(key) == 1:
                box = self._piece_bounds[key[0]]
            else:
                bs = [self._piece_bounds[index] for index in key]
                box = (
                    min(b[0] for b in bs),
                    min(b[1] for b in bs),
                    max(b[2] for b in bs),
                    max(b[3] for b in bs),
                )
            self._boxes[key] = box
        return self._boxes[key]

    def templates(self, text: str) -> list[tuple[G.Array, bool, Drawing]]:
        """Reference fingerprints for `text`, plus its documented class members."""
        char = self.glyph_of(text)
        if char is None:
            return []
        members = CLASS_FORMS.get(char, (char,))
        found: list[tuple[G.Array, bool, Drawing]] = []
        for member in members:
            selector = f"U+{ord(member):04X}"
            for index, drawing in enumerate(self.drawings):
                shape = standing(drawing, selector)
                if shape is not None:
                    found.append((shape, index == 0, drawing))
                    break
        return found

    def _synthesize_pieces(self, node: Node) -> tuple[list[G.Path], bool] | None:
        """Recursively synthesize composite paths for a compound IDS node that has no standalone glyph."""
        char = self.glyph_of(node.text)
        if char is not None:
            for member in CLASS_FORMS.get(char, (char,)):
                selector = f"U+{ord(member):04X}"
                for idx, drawing in enumerate(self.drawings):
                    g = drawing.glyph(selector)
                    if g is not None and g.pieces:
                        return list(g.pieces), idx == 0
            return None
        if node.leaf or not node.operator or not node.children or node.operator in ("⿾", "⿿", "〾", "㇯"):
            return None
        slots = _layout_slots(node.operator, len(node.children))
        composite: list[G.Path] = []
        all_own = True
        for child, slot in zip(node.children, slots, strict=True):
            sub = self._synthesize_pieces(child)
            if sub is None:
                return None
            paths, own = sub
            all_own = all_own and own
            composite.extend(G.scaled(paths, slot))
        return (composite, all_own) if composite else None

    def _synthetic_template(self, node: Node) -> tuple[G.Array, bool, G.Box] | None:
        if node.leaf:
            return None
        key = node.text
        if key not in self._synth_templates:
            built = self._synthesize_pieces(node)
            if built is None:
                self._synth_templates[key] = None
            else:
                paths, own = built
                box = G.box_of(paths)
                edges = np.concatenate([G.edges_of(p) for p in paths])
                self._synth_templates[key] = (fingerprint(edges, box), own, box)
        return self._synth_templates[key]

    def has_reference(self, node: Node) -> bool:
        return bool(self.templates(node.text)) or (self._synthetic_template(node) is not None)

    def template(self, text: str) -> tuple[G.Array, bool, Drawing] | None:
        """A component as it is drawn alone, from the first font that has it, and whether that is
        the glyph's own font."""
        found = self.templates(text)
        return found[0] if found else None

    def _ref_box(self, node: Node) -> G.Box | None:
        char = self.glyph_of(node.text)
        if char is not None:
            found = self.template(node.text)
            if found is not None:
                g = found[2].glyph(f"U+{ord(char):04X}")
                if g is not None and g.pieces:
                    return G.box_of(g.pieces)
        synth = self._synthetic_template(node)
        return synth[2] if synth is not None else None

    def agreement(
        self, node: Node, group: Sequence[int], *, soft: bool | None = None
    ) -> tuple[float, bool] | None:
        """How much a group of units looks like the component (or a documented class member /
        synthesized compound template) it is offered to, and whether the glyph's own font drew it."""
        refs = self.templates(node.text)
        actual = self.group_print(group)
        use_soft = (self.grain == "contour") if soft is None else soft
        compare = soft_likeness if use_soft else likeness
        if refs:
            return max((compare(actual, shape), own) for shape, own, _ in refs)
        synth = self._synthetic_template(node)
        if synth is not None:
            return (compare(actual, synth[0]), synth[1])
        return None

    def _agglomerative_clusters(self, clusters: list[list[int]], max_clusters: int) -> list[list[int]]:
        """Merge spatially closest clusters by bounding-box gap until `len(clusters) <= max_clusters`."""
        cur = [list(c) for c in clusters]
        boxes = [self.extent(c) for c in cur]
        while len(cur) > max_clusters:
            best_i, best_j, best_dist = 0, 1, float("inf")
            for i in range(len(cur)):
                bi = boxes[i]
                for j in range(i + 1, len(cur)):
                    d = _box_gap(bi, boxes[j])
                    if d < best_dist:
                        best_dist = d
                        best_i, best_j = i, j
            merged = sorted(cur[best_i] + cur[best_j])
            cur[best_i] = merged
            boxes[best_i] = self.extent(merged)
            del cur[best_j]
            del boxes[best_j]
        return cur

    def _piece_clusters(self, group: Sequence[int]) -> list[list[int]]:
        """Group `contour`-grain indices by their original `glyph.pieces` membership so intact
        unfused pieces stay together unless a node actually requires shattering a fused piece."""
        wanted = set(group)
        clusters = [sorted(c for c in members if c in wanted) for members in self.glyph.members]
        clusters = [c for c in clusters if c]
        assigned = {c for cluster in clusters for c in cluster}
        for orphan in sorted(wanted - assigned):
            clusters.append([orphan])
        return clusters

    def _enclosure_units(self, group: Sequence[int], arity: int) -> list[list[int]]:
        """Collapse contours/pieces into spatial clusters when enumerating every subset would
        exceed `MOST_DEALS`."""
        if arity ** len(group) <= MOST_DEALS:
            return [[index] for index in group]
        clusters = self._piece_clusters(group) if self.grain == "contour" else [[index] for index in group]
        if arity ** len(clusters) > MOST_DEALS:
            if self._synthetic_units:
                raise Skipped("too-many-pieces", f"covers {count(len(group), 'piece')}, too many to deal out")
            max_k = min(7 if arity == 2 else 5, int(np.floor(np.log(MOST_DEALS) / np.log(arity))))
            if max_k >= arity and len(clusters) <= 48:
                clusters = self._agglomerative_clusters(clusters, max_k)
        if arity ** len(clusters) > MOST_DEALS:
            raise Skipped("too-many-pieces", f"covers {count(len(group), 'piece')}, too many to deal out")
        return clusters

    def _candidates_from_clusters(self, node: Node, clusters: Sequence[Sequence[int]]) -> list[list[list[int]]]:
        """Divisions of pre-grouped `clusters` along `node`'s operator."""
        arity = len(node.children)
        if len(clusters) < arity:
            return []
        cboxes = [self.extent(c) for c in clusters]
        idxs = list(range(len(clusters)))
        if node.operator in STACKS or node.operator in ROWS:
            if node.operator in STACKS:
                axis = "y"
                orders = [
                    sorted(idxs, key=lambda i: (-(cboxes[i][1] + cboxes[i][3]), cboxes[i][0])),
                    sorted(idxs, key=lambda i: (-cboxes[i][3], cboxes[i][0])),
                    sorted(idxs, key=lambda i: (-cboxes[i][1], cboxes[i][0])),
                ]
            else:
                axis = "x"
                orders = [
                    sorted(idxs, key=lambda i: (cboxes[i][0] + cboxes[i][2], -cboxes[i][3])),
                    sorted(idxs, key=lambda i: (cboxes[i][0], -cboxes[i][3])),
                    sorted(idxs, key=lambda i: (cboxes[i][2], -cboxes[i][3])),
                ]
            max_overlap = 0.78 if self.grain == "contour" else 0.5
            seen_opts: set[tuple[tuple[int, ...], ...]] = set()
            kept: list[list[list[int]]] = []
            for order in orders:
                for opt in runs(order, arity):
                    flat = [[c for idx in part for c in clusters[idx]] for part in opt]
                    key = tuple(tuple(sorted(p)) for p in flat)
                    if key in seen_opts:
                        continue
                    if all(
                        ordered(self.extent(first), self.extent(second), axis, max_overlap)
                        for first, second in pairwise(flat)
                    ):
                        seen_opts.add(key)
                        kept.append(flat)
                if kept:
                    break
            return kept
        if arity ** len(clusters) > MOST_DEALS:
            return []
        raw = spreads(idxs, arity)
        offered = [[[c for idx in part for c in clusters[idx]] for part in opt] for opt in raw]
        sides = CLOSED.get(node.operator or "")
        if not sides:
            return offered
        return [opt for opt in offered if wraps(self.extent(opt[0]), self.extent(opt[1]), sides)]

    def candidates(self, node: Node, group: Sequence[int]) -> list[list[list[int]]]:
        """The divisions of a node's pieces among its operands that lie as its operator says."""
        arity = len(node.children)
        if node.operator in STACKS or node.operator in ROWS:
            if node.operator in STACKS:
                axis = "y"
                orders = [
                    sorted(group, key=lambda i: (-sum(self.pieces[i].bounds[1::2]), self.pieces[i].bounds[0])),
                    sorted(group, key=lambda i: (-self.pieces[i].bounds[3], self.pieces[i].bounds[0])),
                    sorted(group, key=lambda i: (-self.pieces[i].bounds[1], self.pieces[i].bounds[0])),
                ]
            else:
                axis = "x"
                orders = [
                    sorted(group, key=lambda i: (sum(self.pieces[i].bounds[0::2]), -self.pieces[i].bounds[3])),
                    sorted(group, key=lambda i: (self.pieces[i].bounds[0], -self.pieces[i].bounds[3])),
                    sorted(group, key=lambda i: (self.pieces[i].bounds[2], -self.pieces[i].bounds[3])),
                ]
            max_overlap = 0.78 if self.grain == "contour" else 0.5
            need = [len(leaves(child)) for child in node.children]
            seen_opts: set[tuple[tuple[int, ...], ...]] = set()
            kept: list[list[list[int]]] = []
            for order in orders:
                for option in runs(order, arity):
                    if any(len(part) < req for part, req in zip(option, need, strict=True)):
                        continue
                    key = tuple(tuple(sorted(p)) for p in option)
                    if key in seen_opts:
                        continue
                    if all(
                        ordered(self.extent(first), self.extent(second), axis, max_overlap)
                        for first, second in pairwise(option)
                    ):
                        seen_opts.add(key)
                        kept.append(option)
                if kept:
                    break
            # Fallback 1: retry ordered runs with wider overlap (0.76) for sweeping hooks (乛 over 龰, 冖 over 夕).
            if not kept and max_overlap < 0.76 and len(group) >= arity:
                for order in orders:
                    for option in runs(order, arity):
                        if any(len(part) < req for part, req in zip(option, need, strict=True)):
                            continue
                        key = tuple(tuple(sorted(p)) for p in option)
                        if key in seen_opts:
                            continue
                        if all(
                            ordered(self.extent(first), self.extent(second), axis, 0.76)
                            for first, second in pairwise(option)
                        ):
                            seen_opts.add(key)
                            kept.append(option)
                    if kept:
                        self._used_layout_fallback = True
                        break
            # Fallback 2: interleaved diagonal strokes (e.g. 丿/㇏ crossing midpoint): bounded 2D subset search.
            if not kept and len(group) >= arity and arity ** len(group) <= 256 and not self._synthetic_units:
                relaxed = max(max_overlap, 0.68)
                for option in spreads(list(group), arity):
                    if all(
                        ordered(self.extent(first), self.extent(second), axis, relaxed)
                        for first, second in pairwise(option)
                    ):
                        kept.append(option)
                if kept:
                    self._used_layout_fallback = True
            if not kept and len(group) >= arity:
                raise Skipped(
                    "layout-mismatch", f"no division of {node.text} lays its operands out the way {node.operator} reads"
                )
            return kept
        clusters = self._enclosure_units(group, arity)
        if arity ** len(clusters) > MOST_DEALS:
            raise Skipped("too-many-pieces", f"{node.text} covers {count(len(group), 'piece')}, too many to deal out")
        raw = spreads(list(range(len(clusters))), arity)
        offered = [[[c for idx in part for c in clusters[idx]] for part in option] for option in raw]
        sides = CLOSED.get(node.operator or "")
        if not sides:
            return offered
        kept = [option for option in offered if wraps(self.extent(option[0]), self.extent(option[1]), sides)]
        if not kept and offered:
            raise Skipped(
                "no-enclosure",
                f"no division of {node.text} puts {node.children[0].text} around {node.children[1].text}",
            )
        return kept

    def _broken_pieces(self, option: Sequence[Sequence[int]]) -> int:
        """How many original `glyph.pieces` are split across multiple operands in a `contour`-grain option."""
        if self.grain != "contour":
            return 0
        owner = {c: k for k, part in enumerate(option) for c in part}
        broken = 0
        for members in self.glyph.members:
            owners = {owner[c] for c in members if c in owner}
            if len(owners) > 1:
                broken += 1
        return broken

    def _tiebreak_score(self, node: Node, option: Sequence[Sequence[int]], lowest: float) -> float:
        """Secondary score for disambiguating near-tied divisions: aspect-ratio agreement + floor + gap,
        minus a penalty for shattering intact `glyph.pieces` at `contour` grain."""
        aspects: list[float] = []
        for child, part in zip(node.children, option, strict=True):
            rbox = self._ref_box(child)
            if rbox is not None:
                aspects.append(_aspect_similarity(self.extent(part), rbox))
        aspect_term = (sum(aspects) / len(aspects)) if aspects else 0.5
        gap_term = 0.0
        if node.operator in ROWS or node.operator in STACKS:
            axis = "y" if node.operator in STACKS else "x"
            low, high = (1, 3) if axis == "y" else (0, 2)
            gaps: list[float] = []
            for first, second in pairwise(option):
                bf, bs = self.extent(first), self.extent(second)
                sep = (bf[low] - bs[high]) if axis == "y" else (bs[low] - bf[high])
                gaps.append(float(np.clip(sep / 200.0, -0.5, 0.5)))
            gap_term = sum(gaps) / len(gaps) if gaps else 0.0
        return 0.45 * aspect_term + 0.35 * lowest + 0.20 * (0.5 + gap_term) - 0.12 * self._broken_pieces(option)

    def best(self, node: Node, group: Sequence[int]) -> list[list[int]]:
        """The division of a node's pieces among its operands that agrees best with them."""
        if (
            node.operator == "⿴"
            and len(node.children) == 2
            and node.children[0].leaf
            and node.children[0].text in SPLIT_SURROUNDS
        ):
            split_op, first_part, second_part = SPLIT_SURROUNDS[node.children[0].text]
            inner = node.children[1]
            tri = Node(
                f"{split_op}{first_part}{inner.text}{second_part}",
                split_op,
                [Node(first_part), inner, Node(second_part)],
            )
            first_grp, inner_grp, second_grp = self.best(tri, group)
            self._split_halves[id(node.children[0])] = (first_part, first_grp, second_part, second_grp)
            return [sorted(first_grp + second_grp), inner_grp]
        # At contour grain, preserve intact unfused `glyph.pieces` clusters first so an inner node
        # whose operands are not fused (e.g. `⿱眔魚` inside `U+3C4E 㱎`) never shatters a clean
        # piece and leaks a stroke across the boundary.
        if self.grain == "contour" and len(group) < len(self.pieces):
            clusters = self._piece_clusters(group)
            if len(node.children) <= len(clusters) < len(group):
                clustered = self._candidates_from_clusters(node, clusters)
                if clustered:
                    marks_n, margins_n = len(self.marks), len(self.margins)
                    try:
                        return self._best_from_candidates(node, clustered, force_strict=True)
                    except Skipped:
                        del self.marks[marks_n:], self.margins[margins_n:]
        self._used_layout_fallback = False
        candidates = self.candidates(node, group)
        if not candidates:
            raise Skipped("too-few-pieces", f"{node.text} has fewer pieces than operands")
        return self._best_from_candidates(node, candidates)

    def _best_from_candidates(
        self, node: Node, candidates: list[list[list[int]]], *, force_strict: bool = False
    ) -> list[list[int]]:
        unknown = [child.text for child in node.children if not self.has_reference(child)]
        if len(unknown) > 1:
            raise Skipped(
                "no-reference-glyph",
                f"two operands of {node.text} have no glyph to be recognised by: {', '.join(unknown)}",
            )
        if node.operator in ROWS or node.operator in STACKS:
            unfused = [option for option in candidates if not _has_fused_edge_dot(self, node, option)]
            if not unfused:
                raise Skipped("unlike-element", f"an edge dot of {node.text} is fused with its neighbour")
            candidates = unfused

        def _score_all(use_soft: bool | None) -> list[tuple[float, float, float, list[list[int]]]]:
            rows_scored: list[tuple[float, float, float, list[list[int]]]] = []
            for option in candidates:
                marks = [
                    self.agreement(child, part, soft=use_soft)
                    for child, part in zip(node.children, option, strict=True)
                ]
                known = [mark for mark in marks if mark is not None]
                if not known:
                    raise Skipped("no-reference-glyph", f"no glyph to recognise the operands of {node.text} by")
                held = [mark for mark, own in known if own] or [mark for mark, _ in known]
                rows_scored.append(
                    (sum(mark for mark, _ in known) / len(known), min(held), min(mark for mark, _ in known), option)
                )
            rows_scored.sort(key=lambda row: -row[0])
            return rows_scored

        scored = _score_all(use_soft=False if force_strict else None)
        total, lowest, weakest, option = scored[0]
        if lowest < MIN_LIKENESS:
            rescued = False
            if lowest >= 0.25 and total >= 0.38 and not self._used_layout_fallback and not self._synthetic_units:
                soft_marks = [
                    self.agreement(child, part, soft=True)
                    for child, part in zip(node.children, option, strict=True)
                ]
                soft_known = [mark for mark in soft_marks if mark is not None]
                soft_held = [mark for mark, own in soft_known if own] or [mark for mark, _ in soft_known]
                if soft_held and min(soft_held) >= 0.44:
                    rescued = True
            if not rescued:
                if self._used_layout_fallback:
                    raise Skipped(
                        "layout-mismatch",
                        f"no division of {node.text} lays its operands out the way {node.operator} reads",
                    )
                raise Skipped(
                    "unlike-element", f"a group of pieces does not look like its element in {node.text} ({lowest:.2f})"
                )
        if len(scored) > 1 and total - scored[1][0] < MIN_MARGIN:
            tied = [row for row in scored if total - row[0] < MIN_MARGIN and row[1] >= MIN_LIKENESS]
            ranked = sorted(
                ((self._tiebreak_score(node, row[3], row[1]), row) for row in tied),
                key=lambda x: -x[0],
            )
            if len(ranked) < 2 or ranked[0][0] - ranked[1][0] < 0.025:
                raise Skipped("ambiguous", f"two readings of {node.text} fit the pieces equally well")
            total, lowest, weakest, option = ranked[0][1]
            margin = ranked[0][0] - ranked[1][0]
        else:
            margin = (total - scored[1][0]) if len(scored) > 1 else 0.0
        self.marks.append(weakest)
        if len(scored) > 1:
            self.margins.append(margin)
        return option

    def cut(
        self, node: Node, group: Sequence[int], opener: Opener | None = None, trail: tuple[str, ...] = ()
    ) -> list[tuple[Node, list[int]]]:
        """Every leaf of a description with the pieces that belong to it.

        With an `opener`, a leaf of several pieces is opened into its component's own description
        where those pieces can be dealt to its operands, and its operands are cut in turn; a leaf
        whose pieces cannot be dealt stays whole. `trail` holds the components opened above."""
        if not group:
            raise Skipped("too-few-pieces", f"no pieces left for {node.text}")
        if node.leaf and opener is not None and len(group) > 1:
            inside = opener(node, trail)
            if inside is not None:
                # The opening holds only if the whole of the component's description can be
                # dealt; where any part of it fails, the leaf stays whole and nothing of the
                # attempt is kept.
                marks, margins = len(self.marks), len(self.margins)
                node.operator, node.children, node.opened = inside.operator, inside.children, inside.opened
                try:
                    return self._operands(node, group, opener, (*trail, self.glyph_of(node.text) or node.text))
                except Skipped:
                    node.operator, node.children, node.opened = None, [], None
                    del self.marks[marks:], self.margins[margins:]
        if node.leaf:
            return [(node, list(group))]
        return self._operands(node, group, opener, trail)

    def _operands(
        self, node: Node, group: Sequence[int], opener: Opener | None, trail: tuple[str, ...]
    ) -> list[tuple[Node, list[int]]]:
        out: list[tuple[Node, list[int]]] = []
        for child, part in zip(node.children, self.best(node, group), strict=True):
            out.extend(self.cut(child, part, opener, trail))
        return out


#: A reading drawn again from its components' own glyphs looks at least this much like the glyph.
#: A floor on nonsense: the components come from whatever font draws them, in a style of their own.
MIN_REDRAWN = 0.40


def alone(cutter: Cutter, node: Node) -> tuple[Glyph, Drawing] | None:
    """A component's own glyph, from the font its template came from."""
    found = cutter.template(node.text)
    char = cutter.glyph_of(node.text)
    if found is None or char is None:
        return None
    glyph = found[2].glyph(f"U+{ord(char):04X}")
    return (glyph, found[2]) if glyph is not None else None


def _best_alone(cutter: Cutter, node: Node, group: Sequence[int]) -> tuple[Glyph, Drawing] | None:
    """The best-matching `CLASS_FORMS` member's standalone glyph for `group`."""
    char = cutter.glyph_of(node.text)
    if char is None:
        return None
    members = CLASS_FORMS.get(char, (char,))
    if len(members) == 1:
        return alone(cutter, node)
    actual = cutter.group_print(group)
    compare = soft_likeness if cutter.grain == "contour" else likeness
    best_score = -1.0
    best_pair: tuple[Glyph, Drawing] | None = None
    for member in members:
        selector = f"U+{ord(member):04X}"
        for drawing in cutter.drawings:
            shape = standing(drawing, selector)
            if shape is None:
                continue
            glyph = drawing.glyph(selector)
            if glyph is not None and glyph.pieces:
                score = compare(actual, shape)
                if score > best_score:
                    best_score = score
                    best_pair = (glyph, drawing)
            break
    return best_pair if best_pair is not None else alone(cutter, node)


def window_count(cutter: Cutter, node: Node, group: Sequence[int]) -> tuple[int, str] | None:
    """How many windows the pieces given to a component enclose, where the component drawn alone
    encloses none, with the glyph it was held against; None where it draws windows of its own or
    has no glyph. Squashing a component closes slivers where its strokes cross, but a window, the
    counter of 口 or 田, belongs to a component that draws one: pieces that enclose one for a
    component that has none carry another component's ink."""
    drawn = alone(cutter, node)
    if drawn is None or G.windows(drawn[0].pieces):
        return None
    return G.windows([cutter.pieces[index] for index in group]), f"{drawn[1].id}/{drawn[0].selector}"


def _edge_dots(pieces: Sequence[G.Path], box: G.Box, band: Literal["bottom", "top"]) -> list[G.Box]:
    """Bounds of small detached pieces sitting in the bottom or top band of `box` (the dots of
    魚, 鳥, 馬, 無, 糹, …)."""
    width, height = box[2] - box[0], box[3] - box[1]
    if width <= 0 or height <= 0:
        return []
    out: list[G.Box] = []
    for piece in pieces:
        bounds = piece.bounds
        if (bounds[2] - bounds[0]) >= 0.35 * width or (bounds[3] - bounds[1]) >= 0.35 * height:
            continue
        if band == "bottom" and bounds[3] <= box[1] + 0.35 * height:
            out.append(bounds)
        elif band == "top" and bounds[1] >= box[3] - 0.35 * height:
            out.append(bounds)
    return out


def _boundary_leaf(node: Node, band: Literal["bottom", "top"], facing: Literal["left", "right"]) -> Node:
    """Descend into the child of a compound node that sits on the `(band, facing)` corner."""
    cur = node
    while not cur.leaf and cur.children:
        if cur.operator in STACKS:
            cur = cur.children[-1] if band == "bottom" else cur.children[0]
        elif cur.operator in ROWS:
            cur = cur.children[-1] if facing == "right" else cur.children[0]
        else:
            break
    return cur


def fused_edge_dot(
    cutter: Cutter,
    node: Node,
    group: Sequence[int],
    neighbour: Sequence[int],
    band: Literal["bottom", "top"] = "bottom",
    facing: Literal["right", "left"] = "right",
) -> bool:
    """Whether `group` is missing a corner dot on its `facing` side in `band` that `neighbour`
    carries inside the vacated corner (as in Plangothic's 𬵞 ⿰魚𣶒, 𩾨 ⿰凡鳥, 𨿈 ⿱焦厶, and Noto's 㱎 ⿰⿱眔魚欠)."""
    drawn = alone(cutter, _boundary_leaf(node, band, facing))
    if drawn is None or len(drawn[0].pieces) < 4:
        return False
    ref_box = G.box_of(drawn[0].pieces)
    ref_dots = _edge_dots(drawn[0].pieces, ref_box, band)
    if len(ref_dots) < 3:
        return False
    ref_width = ref_box[2] - ref_box[0]
    if facing == "right" and max(dot[2] for dot in ref_dots) < ref_box[0] + 0.80 * ref_width:
        return False
    if facing == "left" and min(dot[0] for dot in ref_dots) > ref_box[0] + 0.20 * ref_width:
        return False
    box = cutter.extent(group)
    dots = _edge_dots([cutter.pieces[index] for index in group], box, band)
    if not dots or len(dots) >= len(ref_dots):
        return False
    width = box[2] - box[0]
    if facing == "right":
        dots_edge = max(dot[2] for dot in dots)
        if dots_edge > box[2] - 0.12 * width:
            return False
        gx0, gx1 = dots_edge, box[2]
    else:
        dots_edge = min(dot[0] for dot in dots)
        if dots_edge < box[0] + 0.12 * width:
            return False
        gx0, gx1 = box[0], dots_edge
    if band == "bottom":
        gy0, gy1 = box[1], max(dot[3] for dot in dots)
    else:
        gy0, gy1 = min(dot[1] for dot in dots), box[3]
    gap: G.Box = (gx0, gy0, gx1, gy1)
    if gap[2] <= gap[0] or gap[3] <= gap[1]:
        return False
    nb_box = cutter.extent(neighbour)
    if nb_box[0] >= gap[2] or nb_box[2] <= gap[0] or nb_box[1] >= gap[3] or nb_box[3] <= gap[1]:
        return False
    winding = cutter.grain == "contour"
    own_edges = np.concatenate([cutter._unit_edges(index) for index in group])
    if float(G.coverage(own_edges, gap, 8, 2, winding=winding).mean()) >= 0.05:
        return False
    nb_edges = np.concatenate([cutter._unit_edges(index) for index in neighbour])
    return float(G.coverage(nb_edges, gap, 8, 2, winding=winding).mean()) > 0.03


_BANDS: tuple[Literal["bottom", "top"], ...] = ("bottom", "top")
_FACINGS: tuple[Literal["left", "right"], ...] = ("left", "right")


def _has_fused_edge_dot(cutter: Cutter, node: Node, option: Sequence[Sequence[int]]) -> bool:
    """Whether any adjacent pair in a row or stack division leaks an edge dot into its neighbour."""
    pairs = list(pairwise(zip(node.children, option, strict=True)))
    if node.operator in ROWS:
        return any(
            fused_edge_dot(cutter, left_node, left_part, right_part, band, "right")
            or fused_edge_dot(cutter, right_node, right_part, left_part, band, "left")
            for (left_node, left_part), (right_node, right_part) in pairs
            for band in _BANDS
        )
    if node.operator in STACKS:
        return any(
            fused_edge_dot(cutter, upper_node, upper_part, lower_part, "bottom", facing)
            or fused_edge_dot(cutter, lower_node, lower_part, upper_part, "top", facing)
            for (upper_node, upper_part), (lower_node, lower_part) in pairs
            for facing in _FACINGS
        )
    return False


def redrawn(cutter: Cutter, hands: Sequence[tuple[Node, Sequence[int]]]) -> float | None:
    """How much the reading, drawn again, looks like the glyph: each component as a font draws it
    alone is put in the box its pieces occupy. None where a component has no glyph to draw."""
    composite: list[G.Path] = []
    for node, group in hands:
        halves = cutter._split_halves.get(id(node))
        if halves is not None:
            first_part, first_grp, second_part, second_grp = halves
            first_drawn = alone(cutter, Node(first_part))
            second_drawn = alone(cutter, Node(second_part))
            if first_drawn is not None and second_drawn is not None:
                composite.extend(G.scaled(first_drawn[0].pieces, cutter.extent(first_grp)))
                composite.extend(G.scaled(second_drawn[0].pieces, cutter.extent(second_grp)))
                continue
        drawn = _best_alone(cutter, node, group)
        if drawn is None:
            return None
        composite.extend(G.scaled(drawn[0].pieces, G.box_of([cutter.pieces[index] for index in group])))
    box = G.box_of(cutter.pieces)
    again = fingerprint(np.concatenate([G.edges_of(path) for path in composite]), box)
    glyph = fingerprint(np.concatenate([cutter.glyph.edges(index) for index in range(len(cutter.glyph.pieces))]), box)
    return likeness(again, glyph)


#: A severed sub-piece is weighed as a stroke tip under this share of the rest of its component.
TIP_SHARE = 0.35
#: Under this share it is one wherever the component has more pieces than it has drawn alone.
SURPLUS_TIP_SHARE = 0.12
#: Under this share it is one even where the component has ink of its own.
TINY_TIP_SHARE = 0.03
#: The share of a severed end within the width of its component from which it may be a stroke of it.
TIP_WITHIN = 0.8
#: How much of a component's own stroke lies, at least, where the component drawn alone has ink.
OWN_INK = 0.75
#: How much likeness a neighbour may lose, at most, by taking back a tip of its own stroke.
TIP_LOSS = 0.02


def _touching(cutter: Cutter, index: int, group: Sequence[int]) -> int | None:
    """The unit of `group` that was split from the same piece as `index` and meets it at a seam."""
    tip = cutter.pieces[index]
    best: tuple[float, int] | None = None
    for other in cutter.split_mates(index):
        if other not in group:
            continue
        met = 0.0
        for dx, dy in ((2.0, 0.0), (-2.0, 0.0), (0.0, 2.0), (0.0, -2.0)):
            moved = pathops.Path()
            cutter.pieces[other].draw(TransformPen(moved.getPen(), (1, 0, 0, 1, dx, dy)))
            met = max(met, abs(pathops.op(tip, moved, pathops.PathOp.INTERSECTION).area))
        if met > G.EPS_AREA / 10 and (best is None or met > best[0]):
            best = (met, other)
    return None if best is None else best[1]


def _lies_in(box: G.Box, other: G.Box, operator: str | None) -> float:
    """The share of `box` that `other` covers, along the axis a row or a stack runs on."""
    wide = max(0.0, min(box[2], other[2]) - max(box[0], other[0])) / max(box[2] - box[0], 1.0)
    high = max(0.0, min(box[3], other[3]) - max(box[1], other[1])) / max(box[3] - box[1], 1.0)
    return wide if operator in ROWS else high if operator in STACKS else wide * high


def _is_tip(
    cutter: Cutter,
    node: Node,
    group: Sequence[int],
    index: int,
    neighbour: Node,
    held: Sequence[int],
    operator: str | None,
) -> bool:
    """Whether unit `index`, dealt to `node` with the rest of `group`, is the tip of a stroke of the
    neighbour that holds the units `held`, where `operator` joins the two.

    Likeness of `node` itself is no guide: a tip widens the box of a narrow component (the 木 of
    槬 with the end of 大's bar) and so makes it more like the component drawn alone. The tests are
    whether the fused stroke lies among the neighbour's other ink, whether the component has more
    pieces than it has alone, whether the tip lies where it has ink, and whether the neighbour,
    whose box a tip hardly changes, is spoilt by taking it back."""
    rest = [other for other in group if other != index]
    drawn = _best_alone(cutter, node, group)
    if not rest or drawn is None:
        return False
    # Both ends of a fused stroke may be small beside the components they were dealt to, and each
    # looks like a tip of the other. The longer end, and in a row or stack one within the width of
    # its component, is a tip only where the neighbour's other ink lies around the stroke.
    mates = cutter.split_mates(index)
    others = [other for other in held if other not in mates]
    own, tip = cutter.extent(rest), cutter.extent([index])
    longer = abs(cutter.pieces[index].area) > sum(abs(cutter.pieces[mate].area) for mate in mates)
    beside = operator in ROWS or operator in STACKS
    if others and (longer or (beside and _lies_in(tip, own, operator) > TIP_WITHIN)):
        fused = cutter.extent([index, *mates])
        if _lies_in(fused, cutter.extent(others), operator) < _lies_in(fused, own, operator):
            return False
    share = abs(cutter.pieces[index].area) / sum(abs(cutter.pieces[other].area) for other in rest)
    if share >= TIP_SHARE:
        return False
    surplus = cutter.pieces_held(group) > len(drawn[0].pieces)
    if surplus and share < SURPLUS_TIP_SHARE:
        return True
    without, taken = cutter.agreement(neighbour, held), cutter.agreement(neighbour, [*held, index])
    if without is None or taken is None or taken[0] < without[0] - TIP_LOSS:
        return False
    if surplus or share < TINY_TIP_SHARE:
        return True
    shape = standing(drawn[1], drawn[0].selector)
    if shape is None:
        return False
    ink = fingerprint(cutter._unit_edges(index), cutter.extent(group))
    return float(np.minimum(ink, _dilate(shape)).sum()) < OWN_INK * float(ink.sum())


def _stands_without(cutter: Cutter, node: Node, group: Sequence[int], index: int) -> bool:
    """Whether `node` has a piece to spare in `group`, or is recognisable without unit `index`. One
    with no glyph to be recognised by has passed as such in the division already."""
    drawn = _best_alone(cutter, node, group)
    if drawn is not None and cutter.pieces_held(group) > len(drawn[0].pieces):
        return True
    left = cutter.agreement(node, [other for other in group if other != index])
    return drawn is None if left is None else left[0] >= MIN_LIKENESS


def give_back_tips(
    cutter: Cutter, root: Node, hands: Sequence[tuple[Node, list[int]]]
) -> list[tuple[Node, list[int]]] | None:
    """The hands with every tip of a neighbour's stroke given back to the neighbour, or None where
    there is none. A tip is looked for in each component of each layer, the outermost first.

    A component with pieces to spare misses nothing without the tip. Any other has to be
    recognisable without it: 公 in 松, dealt the end of 木's bar, lacks its first stroke, which was
    left on 木, and the cut is refused."""
    paths = {id(node): path for path, node in walk(root)}
    nodes = {path: node for path, node in walk(root)}
    dealt = {paths[id(node)]: list(group) for node, group in hands}
    changed = False

    def below(path: tuple[int, ...]) -> list[int]:
        return sorted(index for other, group in dealt.items() if other[: len(path)] == path for index in group)

    for path, node in sorted(nodes.items(), key=lambda item: len(item[0])):
        if not path or not node.text:
            continue
        for index in sorted(below(path), key=lambda k: abs(cutter.pieces[k].area)):
            group = below(path)
            mates = set(cutter.split_mates(index))
            if not mates or mates & set(group):
                continue
            for other, held in list(dealt.items()):
                if other[: len(path)] == path or _touching(cutter, index, held) is None:
                    continue
                # The neighbour is the widest component that holds the other side of the seam.
                shared = next((k for k, (a, b) in enumerate(zip(path, other, strict=False)) if a != b), None)
                if shared is None:
                    continue
                wide = other[: shared + 1]
                joined = nodes[path[:shared]].operator
                if not _is_tip(cutter, node, group, index, nodes[wide], below(wide), joined):
                    continue
                owner = next(leaf for leaf, units in dealt.items() if index in units)
                if len(dealt[owner]) < 2:
                    raise Skipped("unlike-element", f"{nodes[owner].text} holds only a neighbour's stroke tip")
                for depth in range(len(path), len(owner) + 1):
                    part = nodes[owner[:depth]]
                    if part.text and not _stands_without(cutter, part, below(owner[:depth]), index):
                        raise Skipped("unlike-element", f"{part.text} is cut through a stroke of its neighbour")
                cutter.move_half(nodes[owner], nodes[other], index, _touching(cutter, index, held))
                dealt[owner].remove(index)
                held.append(index)
                held.sort()
                changed = True
                break
    return [(node, dealt[paths[id(node)]]) for node, _ in hands] if changed else None


#: Checks of one leaf beyond the cutter's own: the node and its pieces give the check records, and
#: the component whose reviewed cuts set the limits of those checks, or False.
Gate = Callable[["Cutter", Node, Sequence[int]], tuple[Json, str | Literal[False]] | None]


def cutter_for(
    glyph: Glyph,
    drawings: Sequence[Drawing],
    root: Node,
    glyph_of: Callable[[str], str | None],
    grain: Literal["piece", "contour"] = "piece",
) -> Cutter:
    """A cutter for a glyph that can be dealt out to a tree at all."""
    if not glyph.pieces:
        raise Skipped("no-ink", "the glyph draws no ink")
    if not glyph.tiles:
        raise Skipped("does-not-tile", "the pieces do not add up to the glyph the font draws")
    units = glyph.paths if grain == "contour" else glyph.pieces
    if len(units) < len(leaves(root)):
        label = "contour" if grain == "contour" else "piece"
        raise Skipped(
            "too-few-pieces",
            f"the glyph draws {count(len(units), label)} for {count(len(leaves(root)), 'element')}",
        )
    return Cutter(glyph, drawings, glyph_of, grain=grain)


def _read_with_cutter(
    cutter: Cutter,
    glyph: Glyph,
    description: Description,
    root: Node,
    glyph_of: Callable[[str], str | None],
    output_grain: str,
    whole: bool = True,
    gate: Gate | None = None,
    opener: Opener | None = None,
) -> list[Json]:
    try:
        subject = glyph_of(description.subject) or description.subject
        hands = cutter.cut(root, list(range(len(cutter.pieces))), opener, (subject,))
    except pathops.PathOpsError as error:
        raise Skipped("does-not-tile", "the outlines of a group of pieces could not be merged") from error
    if output_grain == "subpiece":
        try:
            whole_hands = give_back_tips(cutter, root, hands)
            if whole_hands is not None:
                hands = whole_hands
                # The marks and margins so far are those of the division with the tips.
                at = {id(node): path for path, node in walk(root)}
                cutter.marks[:] = [
                    mark[0]
                    for path, node in walk(root)
                    if path and node.text
                    for group in [sorted(k for leaf, held in hands if at[id(leaf)][: len(path)] == path for k in held)]
                    if group and (mark := cutter.agreement(node, group)) is not None
                ]
                cutter.margins.clear()
        except pathops.PathOpsError as error:
            raise Skipped("does-not-tile", "the outlines of a group of pieces could not be merged") from error
        if not any(cutter.has_synthetic(group) for _, group in hands):
            output_grain = "piece"
    evidence: Json = {}
    if cutter.marks:
        evidence["likeness"] = reading.number(min(cutter.marks), 4)
    if cutter.margins:
        evidence["margin"] = reading.number(min(cutter.margins), 4)
    if whole:
        again = redrawn(cutter, hands)
        if again is not None:
            if again < MIN_REDRAWN:
                raise Skipped(
                    "unlike-whole",
                    f"the elements, each drawn where its pieces sit, do not come out as the character ({again:.2f})",
                )
            evidence["redrawn"] = reading.number(again, 4)
    paths = {id(node): path for path, node in walk(root)}
    groups = {paths[id(node)]: group for node, group in hands}
    held = {path: cutter.contours_of(group) for path, group in groups.items()}
    try:
        cut_outlines: dict[tuple[int, ...], list[list[object]] | None] = {
            path: (
                [
                    [letters, points]
                    for letters, points in subpiece.path_to_contours(
                        G.union_of([cutter.pieces[i] for i in group])
                    )
                ]
                if cutter.has_synthetic(group)
                else None
            )
            for path, group in groups.items()
        }
    except pathops.PathOpsError as error:
        raise Skipped("does-not-tile", "the outlines of a group of pieces could not be merged") from error
    cut_boxes: dict[tuple[int, ...], list[float]] = {}
    for path in groups:
        co = cut_outlines[path]
        cut_boxes[path] = (
            contour_box(co, range(len(co))) if co is not None else contour_box(glyph.contours, held[path])
        )

    def _frame_for(path: tuple[int, ...]) -> list[float]:
        siblings = [other for other in groups if other[: len(path) - 1] == path[:-1]]
        if any(cut_outlines.get(other) is not None for other in siblings):
            boxes = [cut_boxes[other] for other in siblings]
            return [
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            ]
        return reading.frame(glyph, [held[other] for other in siblings])

    nodes = {path: node for path, node in walk(root)}
    cutter.places = {id(node): place_of(nodes, path) for path, node in nodes.items()}
    try:
        cuts = []
        for node, group in hands:
            path = paths[id(node)]
            area = (
                abs(G.ink_of([cutter.pieces[index] for index in group]).area)
                if cutter.grain == "contour"
                else sum(abs(cutter.pieces[index].area) for index in group)
            )
            more: Json = {"area": reading.number(area, 2)}
            if path:
                more["frame"] = _frame_for(path)
            checks: Json = {}
            calibrated: str | Literal[False] = False
            mark = cutter.agreement(node, group)
            if mark is not None:
                more["evidence"] = {"fit": reading.number(mark[0], 4)}
            if whole:
                found = window_count(cutter, node, group)
                if found is not None:
                    checks["windows"] = {"value": found[0], "limit": 1, "against": found[1], "pass": found[0] < 1}
            if gate is not None:
                added = gate(cutter, node, group)
                if added is not None:
                    checks.update(added[0])
                    calibrated = added[1]
            if checks:
                more["checks"] = checks
                more["calibrated"] = calibrated
            status = "accepted" if all(check["pass"] for check in checks.values()) else "refused"
            cut_outline = (
                subpiece.path_to_contours(G.union_of([cutter.pieces[index] for index in group]))
                if cutter.has_synthetic(group)
                else None
            )
            cuts.append(
                reading.cut(glyph, description, root, path, node, held[path], status, outline=cut_outline, **more)
            )
        # A node opened into a layer is a cut of the layer above, holding what its parts hold.
        for path, node in walk(root):
            if path and node.opened is not None:
                units = sorted(
                    {index for other, group in groups.items() if other[: len(path)] == path for index in group}
                )
                below = cutter.contours_of(units)
                area = (
                    abs(G.ink_of([cutter.pieces[index] for index in units]).area)
                    if cutter.grain == "contour"
                    else sum(abs(cutter.pieces[index].area) for index in units)
                )
                more = {"area": reading.number(area, 2)}
                more["frame"] = _frame_for(path)
                cut_outline = (
                    subpiece.path_to_contours(G.union_of([cutter.pieces[index] for index in units]))
                    if cutter.has_synthetic(units)
                    else None
                )
                cuts.append(
                    reading.cut(glyph, description, root, path, node, below, "accepted", outline=cut_outline, **more)
                )
    except pathops.PathOpsError as error:
        raise Skipped("does-not-tile", "the outlines of a group of pieces could not be merged") from error
    rows = reading.reading(glyph, description, root, "deal", output_grain, cuts, evidence)
    if output_grain == "subpiece":
        for row in rows:
            row_cuts = row["cuts"]
            for cut in row_cuts:
                cpath = tuple(cut["path"])
                if not cpath or "frame" not in cut:
                    continue
                sibs = [other for other in row_cuts if tuple(other["path"])[: len(cpath) - 1] == cpath[:-1]]
                if any("outline" in other for other in sibs):
                    cut["frame"] = [
                        min(other["box"][0] for other in sibs),
                        min(other["box"][1] for other in sibs),
                        max(other["box"][2] for other in sibs),
                        max(other["box"][3] for other in sibs),
                    ]
    return rows


def _read_grain(
    glyph: Glyph,
    drawings: Sequence[Drawing],
    description: Description,
    root: Node,
    glyph_of: Callable[[str], str | None],
    grain: Literal["piece", "contour"],
    whole: bool = True,
    gate: Gate | None = None,
    opener: Opener | None = None,
) -> list[Json]:
    cutter = cutter_for(glyph, drawings, root, glyph_of, grain=grain)
    return _read_with_cutter(cutter, glyph, description, root, glyph_of, grain, whole=whole, gate=gate, opener=opener)


_SUBPIECE_RETRY_CODES = frozenset(
    {"too-few-pieces", "layout-mismatch", "no-enclosure", "unlike-element", "unlike-whole"}
)


def _has_separate_strokes(glyph: Glyph) -> bool:
    """Whether `glyph.paths` contains more non-nested stroke contours than `glyph.pieces`
    (distinguishing unmerged-stroke fonts from static merged outlines that only add counter holes)."""
    paths = glyph.paths
    if len(paths) <= len(glyph.pieces):
        return False
    bounds = [p.bounds for p in paths]
    areas = [abs(p.area) for p in paths]
    outer_count = 0
    for i, path in enumerate(paths):
        sb, sa = bounds[i], areas[i]
        if sb is None or sa < G.EPS_AREA:
            continue
        min_area = 0.98 * sa - 1e-6
        nested = False
        for j, other in enumerate(paths):
            if i == j or areas[j] < min_area:
                continue
            lb = bounds[j]
            if lb is None:
                continue
            if sb[0] >= lb[0] - 1.0 and sb[2] <= lb[2] + 1.0 and sb[1] >= lb[1] - 1.0 and sb[3] <= lb[3] + 1.0:
                if G.inside(path, other):
                    nested = True
                    break
        if not nested:
            outer_count += 1
            if outer_count > len(glyph.pieces):
                return True
    return False


def _clone_tree(node: Node) -> Node:
    return Node(
        node.text,
        node.operator,
        [_clone_tree(child) for child in node.children],
        opened=node.opened,
    )


def _verify_subpiece_rows(glyph: Glyph, rows: Sequence[Json]) -> bool:
    """Confirm serialized sub-piece outlines parse cleanly and reconstruct each complete layer's ink."""
    held_outline: dict[str, list[list[object]] | None] = {}
    held_contours: dict[str, set[int]] = {}
    for row in rows:
        for cut in row["cuts"]:
            held_contours[cut["id"]] = set(cut["contours"])
            held_outline[cut["id"]] = cut.get("outline")

    def _is_anc(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
        return len(a) < len(b) and b[: len(a)] == a

    for row in rows:
        if not row.get("complete"):
            continue
        cuts = row["cuts"]
        if not any("outline" in c for c in cuts):
            continue
        layer = row.get("layer") or []
        parent_id = I.cut_id(row["glyph"], layer) if layer else None
        universe = (
            held_contours.get(parent_id, set())
            if parent_id is not None
            else set(range(len(glyph.contours)))
        )
        paths_map = {tuple(c["path"]): c for c in cuts}
        leaf_paths = [p for p in paths_map if not any(o != p and _is_anc(p, o) for o in paths_map)]
        try:
            cut_geoms = []
            for p in leaf_paths:
                c = paths_map[p]
                if "outline" in c:
                    cut_geoms.append(subpiece.contours_to_path(c["outline"]))
                else:
                    cut_geoms.append(subpiece.contours_to_path([glyph.contours[i] for i in sorted(c["contours"])]))
            parent_outline = held_outline.get(parent_id) if parent_id is not None else None
            parent_geom = (
                subpiece.contours_to_path(parent_outline)
                if parent_outline is not None
                else subpiece.contours_to_path([glyph.contours[i] for i in sorted(universe)])
            )
            merged = G.union_of(cut_geoms)
            xor = pathops.op(merged, parent_geom, pathops.PathOp.XOR)
            xor.simplify()
            if abs(xor.area) > max(0.03 * abs(parent_geom.area), 2.0 * G.EPS_AREA):
                return False
        except pathops.PathOpsError:
            return False
    return True


def _state_signature(units: Sequence[G.Path]) -> tuple[tuple[int, int, int, int], ...]:
    """Coarse sorted bounding-box signature for deduplicating multi-cut sub-piece partitions."""
    return tuple(sorted(tuple(int(round(v / 10.0)) for v in u.bounds) for u in units))  # type: ignore[misc]


def _read_subpiece(
    glyph: Glyph,
    drawings: Sequence[Drawing],
    description: Description,
    root: Node,
    glyph_of: Callable[[str], str | None],
    whole: bool = True,
    gate: Gate | None = None,
    opener: Opener | None = None,
    *,
    max_splits: int = 6,
    max_cuts: int = 2,
    beam: int = 8,
) -> list[Json]:
    """Attempt to deal a fused glyph by splitting fused pieces at concave neck chords (up to
    `max_cuts` chained cuts, stopping at the shallowest cut depth that yields an accepted reading)."""
    if not glyph.pieces:
        raise Skipped("no-ink", "the glyph draws no ink")
    if not glyph.tiles:
        raise Skipped("does-not-tile", "the pieces do not add up to the glyph the font draws")
    need = len(leaves(root))
    best_rank: tuple[bool, bool, int, float] = (False, False, -max_cuts - 1, -1.0)
    best_rows: list[Json] | None = None

    State = tuple[list[G.Path], list[list[int]], frozenset[int]]
    frontier: list[State] = [
        (list(glyph.pieces), [list(m) for m in glyph.members], frozenset())
    ]
    seen_states: set[tuple[tuple[int, int, int, int], ...]] = {_state_signature(glyph.pieces)}
    splits_cache: dict[tuple[int, int], list[subpiece.SubPieceSplit]] = {}
    edges_cache: dict[int, G.Array] = {id(piece): glyph.edges(i) for i, piece in enumerate(glyph.pieces)}

    def _splits_of(piece: G.Path, limit: int) -> list[subpiece.SubPieceSplit]:
        full_key = (id(piece), max_splits)
        if full_key in splits_cache and limit <= max_splits:
            return splits_cache[full_key][:limit]
        key = (id(piece), limit)
        if key not in splits_cache:
            splits_cache[key] = subpiece.subpiece_candidates(piece, max_splits=limit)
        return splits_cache[key]

    for depth in range(1, max_cuts + 1):
        next_frontier: list[State] = []
        depth_splits = max_splits if depth == 1 else min(max_splits, 4)
        for cur_units, cur_members, cur_synth in frontier:
            # Try splitting the largest splittable pieces first; skip pieces already known to have
            # no valid neck cuts before applying the depth > 1 cap.
            order = sorted(range(len(cur_units)), key=lambda i: -abs(cur_units[i].area))
            tried = 0
            for piece_index in order:
                if depth > 1 and tried >= 2:
                    break
                piece_obj = cur_units[piece_index]
                if (id(piece_obj), max_splits) in splits_cache and not splits_cache[(id(piece_obj), max_splits)]:
                    continue
                splits = _splits_of(piece_obj, depth_splits)
                if not splits:
                    continue
                tried += 1
                for split in splits:
                    units: list[G.Path] = []
                    unit_members: list[list[int]] = []
                    synthetic: set[int] = set()
                    for idx, piece in enumerate(cur_units):
                        if idx == piece_index:
                            for part in split.parts:
                                synthetic.add(len(units))
                                units.append(part)
                                unit_members.append(list(cur_members[piece_index]))
                        else:
                            if idx in cur_synth:
                                synthetic.add(len(units))
                            units.append(piece)
                            unit_members.append(list(cur_members[idx]))
                    sig = _state_signature(units)
                    if sig in seen_states:
                        continue
                    seen_states.add(sig)
                    state: State = (units, unit_members, frozenset(synthetic))
                    next_frontier.append(state)
                    if len(units) < need:
                        continue
                    cutter = Cutter(
                        glyph,
                        drawings,
                        glyph_of,
                        grain="piece",
                        units=units,
                        unit_members=unit_members,
                        synthetic_units=state[2],
                        edges_cache=edges_cache,
                    )
                    try:
                        rows = _read_with_cutter(
                            cutter,
                            glyph,
                            description,
                            _clone_tree(root),
                            glyph_of,
                            "subpiece",
                            whole=whole,
                            gate=gate,
                            opener=opener,
                        )
                    except Skipped:
                        continue
                    if not _verify_subpiece_rows(glyph, rows):
                        continue
                    all_accepted = all(bool(r.get("chosen", False)) for r in rows)
                    ev = rows[0].get("evidence") or {}
                    score = float(ev.get("redrawn", ev.get("likeness", 0.0)))
                    # Once tips are given back a reading may cut no stroke at all. Of two the gate
                    # accepts, that one is right. One the gate refuses may have given a stroke
                    # to the wrong side, and a cut the gate accepts comes before it.
                    uncut = rows[0]["method"]["grain"] != "subpiece"
                    rank = (all_accepted, uncut, -depth, score)
                    if rank > best_rank:
                        best_rank = rank
                        best_rows = rows
        # Stop expanding deeper once an uncut or accepted reading is found at this cut depth.
        # A glyph that comes apart without a cut is not cut in more places to satisfy the gate.
        if best_rank[0] or best_rank[1] or not next_frontier:
            break
        # Keep the top `beam` states with the largest remaining splittable piece for the next cut.
        next_frontier.sort(key=lambda st: (-len(st[0]), -max(abs(p.area) for p in st[0])))
        frontier = next_frontier[:beam]

    if best_rows is None:
        # Fallback: 2-chord hole-to-outer bridge cuts for static-font fused counter loops (e.g. 巻, 善, 養).
        order = sorted(range(len(glyph.pieces)), key=lambda i: -abs(glyph.pieces[i].area))
        for piece_index in order[:2]:
            for split in subpiece.hole_bridge_candidates(glyph.pieces[piece_index], max_splits=max_splits):
                units = []
                unit_members = []
                synthetic = set()
                for idx, piece in enumerate(glyph.pieces):
                    if idx == piece_index:
                        for part in split.parts:
                            synthetic.add(len(units))
                            units.append(part)
                            unit_members.append(list(glyph.members[piece_index]))
                    else:
                        units.append(piece)
                        unit_members.append(list(glyph.members[idx]))
                if len(units) < need:
                    continue
                cutter = Cutter(
                    glyph,
                    drawings,
                    glyph_of,
                    grain="piece",
                    units=units,
                    unit_members=unit_members,
                    synthetic_units=frozenset(synthetic),
                    edges_cache=edges_cache,
                )
                try:
                    rows = _read_with_cutter(
                        cutter,
                        glyph,
                        description,
                        _clone_tree(root),
                        glyph_of,
                        "subpiece",
                        whole=whole,
                        gate=gate,
                        opener=opener,
                    )
                except Skipped:
                    continue
                ev = rows[0].get("evidence") or {}
                lik = float(ev.get("likeness", 0.0))
                red = float(ev.get("redrawn", 1.0))
                if lik < 0.50 or red < 0.55 or not _verify_subpiece_rows(glyph, rows):
                    continue
                all_accepted = all(bool(r.get("chosen", False)) for r in rows)
                rank = (all_accepted, False, -max_cuts - 1, red)
                if rank > best_rank:
                    best_rank = rank
                    best_rows = rows
            if best_rows is not None:
                break

    if best_rows is None:
        raise Skipped("too-few-pieces", "no sub-piece neck cut yielded a valid reading")
    return best_rows


Grain = Literal["piece", "contour"]
GrainChoice = Literal["piece", "contour", "subpiece", "auto"]


def read(
    glyph: Glyph,
    drawings: Sequence[Drawing],
    description: Description,
    root: Node,
    glyph_of: Callable[[str], str | None],
    whole: bool = True,
    gate: Gate | None = None,
    opener: Opener | None = None,
    grain: GrainChoice = "piece",
    *,
    allow_subpiece: bool = False,
) -> list[Json]:
    """One glyph read under a tree: every leaf with the contours dealt to it, as the readings of
    its layers (`reading.reading`).

    `grain` chooses whether to deal merged pieces (`piece`), individual font contours (`contour`),
    neck-cut sub-pieces (`subpiece`), or the grain declared in the font's registry row (`auto`,
    per `docs/design.md`, 2.6). When `allow_subpiece=True`, a fused glyph that fails piece/contour
    dealing falls back to `subpiece` neck cutting.
    """
    for node in leaves(root):
        try:
            I.component_of(node.text)
        except ValueError as error:
            raise Skipped("unnamed-component", f"{error}") from error
    if grain == "subpiece":
        return _read_subpiece(glyph, drawings, description, root, glyph_of, whole=whole, gate=gate, opener=opener)
    resolved: Grain = ("contour" if glyph.grain == "contour" else "piece") if grain == "auto" else grain
    try:
        return _read_grain(
            glyph, drawings, description, root, glyph_of, resolved, whole=whole, gate=gate, opener=opener
        )
    except Skipped as error:
        if allow_subpiece and error.code in _SUBPIECE_RETRY_CODES:
            is_unlike_whole = error.code == "unlike-whole"

            def _retry_ok(rows: list[Json]) -> bool:
                if not is_unlike_whole:
                    return True
                ev = rows[0].get("evidence") or {}
                red = ev.get("redrawn")
                return isinstance(red, (int, float)) and float(red) >= 0.55

            # When the font retains unmerged stroke contours (`_has_separate_strokes`), try exact
            # `contour` grain before inventing synthetic neck cuts; fall back to `subpiece` if
            # strokes are still fused within a single contour.
            if (
                resolved == "piece"
                and len(leaves(root)) <= len(glyph.paths) <= 32
                and _has_separate_strokes(glyph)
            ):
                try:
                    rows = _read_grain(
                        glyph,
                        drawings,
                        description,
                        _clone_tree(root),
                        glyph_of,
                        "contour",
                        whole=whole,
                        gate=gate,
                        opener=opener,
                    )
                    if _retry_ok(rows):
                        return rows
                except Skipped:
                    pass
            try:
                rows = _read_subpiece(
                    glyph, drawings, description, _clone_tree(root), glyph_of, whole=whole, gate=gate, opener=opener
                )
                if _retry_ok(rows):
                    return rows
            except Skipped:
                pass
            raise error from None
        raise
