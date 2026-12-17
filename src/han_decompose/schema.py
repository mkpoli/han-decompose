"""Validation of data files: the JSON Schema, and the invariants a schema cannot state."""

import json
import re
from collections.abc import Iterator, Sequence
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from . import identifiers as I
from .ids import parse, place, walk
from .resources import resource

Json = dict[str, Any]

SCHEMA_FILE = "2/han-decompose.schema.json"

#: The definition each kind of file, or row of a table, is checked against.
KINDS = {
    "fonts": "fontsFile",
    "sources": "sourcesFile",
    "outlines": "outlineFile",
    "strokes": "strokeFile",
    "cuts": "cutFile",
    "forms": "formsFile",
    "library": "libraryFile",
    "manifest": "manifestFile",
    "verdict": "verdictRow",
    "component": "componentRow",
    "class": "classRow",
}

_COMMAND = re.compile(r"M|L|C|Q([0-9]+)(\*?)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

#: The kind a row of the components table states for each kind of reference.
COMPONENT_KINDS = {
    "u": "character",
    "ids": "subtree",
    "x": "ledger",
    "bsp": "numbered",
    "chise": "entity",
    "aj1": "adobe-japan1",
    "seal": "seal",
}


class FormatError(ValueError):
    """A value that does not follow the format, with every problem found."""

    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


def schema_path() -> Path:
    """The schema file: the copy an installed package carries, or the checkout's `schema/`."""
    return resource("schema") / SCHEMA_FILE


@cache
def schema() -> Json:
    out: Json = json.loads(schema_path().read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(out)
    return out


@cache
def _validator(kind: str) -> Draft202012Validator:
    return Draft202012Validator({**schema(), "$ref": f"#/$defs/{KINDS[kind]}"})


def _strings(value: object, at: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield at, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield at, key
            yield from _strings(item, f"{at}/{key}".lstrip("/"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, f"{at}/{index}".lstrip("/"))


def schema_problems(kind: str, value: object) -> list[str]:
    """Where `value` departs from the schema of `kind`, each as `<location>: <message>`, and each
    string that holds a control character, which no string of the format does."""
    errors = sorted(_validator(kind).iter_errors(value), key=lambda error: [str(part) for part in error.absolute_path])
    out = ["/".join(str(part) for part in error.absolute_path) + f": {error.message}" for error in errors]
    return out + [f"{at}: {text!r} holds a control character." for at, text in _strings(value) if _CONTROL.search(text)]


def point_count(commands: str) -> int:
    """How many points a contour's pen commands take: one each for `M` and `L`, three for `C`, n for
    `Q<n>` and for `Q<n>*`."""
    return sum(int(match[1]) if match[1] else 3 if match[0] == "C" else 1 for match in _COMMAND.finditer(commands))


def box(contours: Sequence[Sequence[Any]], indices: Sequence[int]) -> list[float]:
    """The box of the contours at `indices`: the span of their points, in units."""
    xs = [x for index in indices for x in contours[index][1][0::2]]
    ys = [y for index in indices for y in contours[index][1][1::2]]
    return [min(xs) / 100, min(ys) / 100, max(xs) / 100, max(ys) / 100]


def outline_problems(outlines: Json) -> list[str]:
    """Where an outline file that passes the schema breaks the format's invariants."""
    out = []
    for name, glyph in outlines["glyphs"].items():
        contours = glyph["contours"]
        for index, (commands, flat) in enumerate(contours):
            if len(flat) != 2 * point_count(commands):
                out.append(f"{name}: contour {index} has {len(flat) // 2} points for {commands}.")
        pieces = glyph["pieces"]
        if sorted(index for piece in pieces for index in piece) != list(range(len(contours))):
            out.append(f"{name}: the pieces do not hold each of the {len(contours)} contours once.")
        if any(piece != sorted(piece) for piece in pieces) or pieces != sorted(pieces, key=lambda piece: piece[0]):
            out.append(f"{name}: the pieces are not in ascending order.")
        if glyph["box"] != box(contours, range(len(contours))):
            out.append(f"{name}: the box is {glyph['box']}, the points span {box(contours, range(len(contours)))}.")
        for stroke in glyph.get("strokes", ()):
            if stroke["contours"][-1] >= len(contours):
                out.append(f"{name}: a stroke names contour {stroke['contours'][-1]} of {len(contours)}.")
    return out


def _ancestor(path: tuple[int, ...], other: tuple[int, ...]) -> bool:
    return other != path and path[: len(other)] == other


def cut_problems(cuts: Json, outlines: Json | None = None) -> list[str]:
    """Where a cut file that passes the schema breaks the format's invariants; with the outline
    file of its font, also whether each glyph and contour it names exists and each box is true."""
    out = []
    font = cuts["font"]
    if outlines is not None and outlines["font"] != font:
        return [f"The outlines are of {outlines['font']}, the cuts of {font}."]
    for selector in cuts["drawn"]:
        if outlines is not None and selector not in outlines["glyphs"]:
            out.append(f"{selector}: the outline file does not hold the glyph.")
    for row in cuts["skipped"]:
        where = row.get("glyph") or row["subject"]
        if "glyph" in row:
            glyph_font, selector = I.split_glyph_id(row["glyph"])
            if glyph_font != font:
                out.append(f"{where}: the glyph is not of {font}.")
            if outlines is not None and selector not in outlines["glyphs"]:
                out.append(f"{where}: the outline file does not hold the glyph.")
        if "structure" in row:
            if row["structure"] != I.structure_id(row["text"]):
                out.append(f"{where}: {row['structure']} does not name {row['text']}.")
        elif row["text"][:1] in I.OPERATORS:
            out.append(f"{where}: {row['text']} is a structure and has its identifier.")
    seen_methods: set[tuple[str, tuple[str, ...], str, str]] = set()
    layers: dict[tuple[str, tuple[str, ...]], list[Json]] = {}
    for reading in cuts["readings"]:
        layers.setdefault((reading["glyph"], tuple(reading["layer"])), []).append(reading)
    chosen: dict[tuple[str, tuple[str, ...], str], list[tuple[bool, bool]]] = {}
    held: dict[str, set[int]] = {}
    held_outline: dict[str, list[Any] | None] = {}
    for reading in cuts["readings"]:
        for cut in reading["cuts"]:
            held[cut["id"]] = set(cut["contours"])
            held_outline[cut["id"]] = cut.get("outline")
    for reading in cuts["readings"]:
        glyph, layer = reading["glyph"], tuple(reading["layer"])
        glyph_font, selector = I.split_glyph_id(glyph)
        if glyph_font != font:
            out.append(f"{glyph}: the glyph is not of {font}.")
        if outlines is not None and selector not in outlines["glyphs"]:
            out.append(f"{glyph}: the outline file does not hold the glyph.")
        if not layer and reading["subject"].startswith("u:") and selector.startswith("U+"):
            if reading["subject"][2:] != selector[2:]:
                out.append(f"{glyph}: the glyph is not the subject's, {reading['subject']}.")
        if reading["structure"] != I.structure_id(reading["text"]):
            out.append(f"{glyph}: {reading['structure']} does not name {reading['text']}.")
        method = reading["method"]["name"]
        key = (glyph, layer, reading["structure"])
        if (*key, method) in seen_methods:
            out.append(f"{glyph}: read twice under {reading['structure']} by {method}.")
        seen_methods.add((*key, method))
        good = all(cut["status"] in ("accepted", "reviewed-right") for cut in reading["cuts"]) and bool(reading["cuts"])
        chosen.setdefault(key, []).append((reading["chosen"], good))
        try:
            root = parse(reading["text"])
        except ValueError as error:
            out.append(f"{glyph}: the text does not read as a structure: {error}")
            continue
        nodes = {path: node for path, node in walk(root)}
        drawn = None if outlines is None else outlines["glyphs"].get(selector)
        universe: set[int] | None = None
        if layer:
            parent = held.get(I.cut_id(glyph, layer))
            if parent is None:
                out.append(f"{glyph}: no cut {I.cut_id(glyph, layer)} for its layer to divide.")
            universe = parent
        elif drawn is not None:
            universe = set(range(len(drawn["contours"])))
        seen: dict[tuple[int, ...], set[int]] = {}
        subpiece = reading["method"]["grain"] == "subpiece"
        seen_outlines: dict[tuple[int, ...], list[Any] | None] = {}
        seen_paths_geom: dict[tuple[int, ...], Any] = {}
        for cut in reading["cuts"]:
            path, contours = tuple(cut["path"]), cut["contours"]
            cut_outline = cut.get("outline")
            out += _precision(cut)
            if path in nodes:
                if cut["place"] != place_of(nodes, path):
                    out.append(
                        f"{cut['id']}: the place is {cut['place']!r}, the node stands at {place_of(nodes, path)!r}."
                    )
            if cut["id"] != I.cut_id(glyph, [*layer, I.step(reading["text"], method, path)]):
                out.append(f"{cut['id']}: the identifier does not name its glyph, layers, structure, method and path.")
            if path not in nodes:
                out.append(f"{cut['id']}: the structure has no node at {I.path_text(path)}.")
            else:
                try:
                    expected = I.component_of(nodes[path].text)
                except ValueError:
                    expected = None
                if cut["class"] != expected:
                    out.append(f"{cut['id']}: {cut['class']} is not the component at {I.path_text(path)}, {expected}.")
            if contours != sorted(contours):
                out.append(f"{cut['id']}: the contours are not ascending.")
            if cut["sig"] != I.sig(cut["class"], contours, outline=cut_outline):
                out.append(f"{cut['id']}: the signature is not that of its class and contours.")
            if cut_outline is not None and not subpiece:
                out.append(f"{cut['id']}: synthetic outline is only allowed in a subpiece reading.")
            if cut_outline is not None:
                for index, (commands, flat) in enumerate(cut_outline):
                    if len(flat) != 2 * point_count(commands):
                        out.append(
                            f"{cut['id']}: outline contour {index} has {len(flat) // 2} points, "
                            f"{commands!r} asks for {point_count(commands)}."
                        )
                expected_box = box(cut_outline, range(len(cut_outline)))
                if cut["box"] != expected_box:
                    out.append(f"{cut['id']}: the box is {cut['box']}, the outline spans {expected_box}.")
            if universe is not None and not set(contours) <= universe:
                out.append(f"{cut['id']}: holds contours {sorted(set(contours) - universe)} its layer lacks.")
            elif (
                (cut_outline is None or not subpiece)
                and drawn is not None
                and cut["box"] != box(drawn["contours"], contours)
            ):
                out.append(
                    f"{cut['id']}: the box is {cut['box']}, the contours span {box(drawn['contours'], contours)}."
                )
            if path in seen:
                out.append(f"{cut['id']}: the path is labelled twice.")
            mine = set(contours)
            for other, theirs in seen.items():
                if _ancestor(path, other):
                    if not mine <= theirs:
                        out.append(f"{cut['id']}: holds a contour its ancestor at {I.path_text(other)} lacks.")
                elif _ancestor(other, path):
                    if not theirs <= mine:
                        out.append(f"{cut['id']}: lacks a contour its descendant at {I.path_text(other)} holds.")
                elif mine & theirs:
                    if not (subpiece and cut_outline is not None and seen_outlines.get(other) is not None):
                        out.append(f"{cut['id']}: contours {sorted(mine & theirs)} are also at {I.path_text(other)}.")
                    else:
                        import pathops

                        from . import geometry as G
                        from .cutters.subpiece import contours_to_path

                        try:
                            if path not in seen_paths_geom:
                                seen_paths_geom[path] = contours_to_path(cut_outline)
                            if other not in seen_paths_geom:
                                other_outline = seen_outlines[other]
                                assert other_outline is not None
                                seen_paths_geom[other] = contours_to_path(other_outline)
                            pa, pb = seen_paths_geom[path], seen_paths_geom[other]
                            inter = pathops.op(pa, pb, pathops.PathOp.INTERSECTION)
                            inter.simplify()
                            min_area = min(abs(pa.area), abs(pb.area))
                            if abs(inter.area) > max(0.02 * min_area, G.EPS_AREA):
                                out.append(
                                    f"{cut['id']}: synthetic outline overlaps sibling at {I.path_text(other)}."
                                )
                        except pathops.PathOpsError:
                            out.append(
                                f"{cut['id']}: synthetic outline geometry failed intersection check."
                            )
            seen[path] = mine
            seen_outlines[path] = cut_outline
        for node in reading.get("opened", ()):
            if node["structure"] != I.structure_id(node["text"]):
                out.append(f"{glyph}: {node['structure']} does not name {node['text']}.")
            below = (*layer, I.step(reading["text"], method, tuple(node["path"])))
            found = layers.get((glyph, below), [])
            if not found:
                out.append(f"{glyph}: the opened node at {I.path_text(node['path'])} has no reading of its layer.")
            elif any(row["subject"] != node["member"] or row["structure"] != node["structure"] for row in found):
                out.append(
                    f"{glyph}: the layer of the opened node at {I.path_text(node['path'])} is not read as it says."
                )
        if drawn is not None:
            for cut in reading["cuts"]:
                if "frame" not in cut:
                    continue
                path = tuple(cut["path"])
                siblings = [
                    other
                    for other in reading["cuts"]
                    if tuple(other["path"])[: len(path) - 1] == path[:-1]
                ]
                if subpiece and any("outline" in other for other in siblings):
                    spans = [
                        min(other["box"][0] for other in siblings),
                        min(other["box"][1] for other in siblings),
                        max(other["box"][2] for other in siblings),
                        max(other["box"][3] for other in siblings),
                    ]
                    if cut["frame"] != spans:
                        out.append(f"{cut['id']}: the frame is {cut['frame']}, the parent's ink spans {spans}.")
                else:
                    under = sorted({i for other in siblings for i in other["contours"]})
                    if under and under[-1] < len(drawn["contours"]) and cut["frame"] != box(drawn["contours"], under):
                        spans = box(drawn["contours"], under)
                        out.append(f"{cut['id']}: the frame is {cut['frame']}, the parent's ink spans {spans}.")
        if universe is not None and reading["complete"]:
            claimed = set().union(*seen.values()) if seen else set()
            if claimed != universe:
                out.append(f"{glyph}: marked complete with contours unclaimed.")
            elif subpiece and drawn is not None and any(o is not None for o in seen_outlines.values()):
                import pathops

                from . import geometry as G
                from .cutters.subpiece import contours_to_path

                leaf_paths = [
                    p
                    for p in seen
                    if not any(other != p and _ancestor(other, p) for other in seen)
                ]
                try:
                    cut_geoms = []
                    for p in leaf_paths:
                        co = seen_outlines[p]
                        if co is not None:
                            cut_geoms.append(seen_paths_geom.get(p) or contours_to_path(co))
                        else:
                            cut_geoms.append(contours_to_path([drawn["contours"][i] for i in sorted(seen[p])]))
                    parent_outline = held_outline.get(I.cut_id(glyph, layer)) if layer else None
                    parent_geom = (
                        contours_to_path(parent_outline)
                        if parent_outline is not None
                        else contours_to_path([drawn["contours"][i] for i in sorted(universe)])
                    )
                    merged_geom = G.union_of(cut_geoms)
                    xor = pathops.op(merged_geom, parent_geom, pathops.PathOp.XOR)
                    xor.simplify()
                    if abs(xor.area) > max(0.03 * abs(parent_geom.area), 2.0 * G.EPS_AREA):
                        out.append(f"{glyph}: subpiece outlines do not reconstruct the layer's ink.")
                except pathops.PathOpsError:
                    out.append(f"{glyph}: subpiece outlines failed reconstruction check.")
    for selector, entries in cuts["drawn"].items():
        out += _drawn_problems(font, selector, entries, layers)
    for (glyph, _, structure), flags in chosen.items():
        picked = [good for is_chosen, good in flags if is_chosen]
        if len(picked) != (1 if any(good for _, good in flags) else 0) or not all(picked):
            out.append(f"{glyph}: exactly one accepted reading of {structure} is chosen, and none else.")
    return out


def place_of(nodes: dict[tuple[int, ...], Any], path: tuple[int, ...]) -> str:
    """The place the node at `path` stands in its parent."""
    return place(nodes[path[:-1]].operator or "", path[-1]) if path else ""


def _fine(value: float, digits: int) -> bool:
    return round(value, digits) == value


def _precision(cut: Json) -> list[str]:
    """Where a cut holds a number with more decimals than the format allows: two for boxes, lengths
    and areas, four for scores."""
    out = []
    for key in ("box", "frame"):
        if key in cut and not all(_fine(value, 2) for value in cut[key]):
            out.append(f"{cut['id']}: the {key} has more than two decimals.")
    for key in ("gap", "area", "ink"):
        if key in cut and not _fine(cut[key], 2):
            out.append(f"{cut['id']}: the {key} has more than two decimals.")
    scores = [value for value in cut.get("evidence", {}).values() if isinstance(value, float)]
    scores += [cut["style"]["likeness"]] if "likeness" in cut.get("style", {}) else []
    scores += [check[key] for check in cut.get("checks", {}).values() for key in ("value", "limit")]
    if not all(_fine(value, 4) for value in scores):
        out.append(f"{cut['id']}: a score has more than four decimals.")
    return out


def _drawn_problems(
    font: str, selector: str, entries: list[Json], layers: dict[tuple[str, tuple[str, ...]], list[Json]]
) -> list[str]:
    """Where the drawn IDS of one glyph break the format: each names its structure by hash, rests
    on readings that exist, and exactly one is first."""
    out = []
    glyph = I.glyph_id(font, selector)
    if sum(entry["first"] for entry in entries) != 1:
        out.append(f"{selector}: exactly one drawn IDS is marked first.")
    if len({entry["structure"] for entry in entries}) != len(entries):
        out.append(f"{selector}: a structure has more than one drawn IDS.")
    for entry in entries:
        if entry["structure"] != I.structure_id(entry["text"]):
            out.append(f"{selector}: {entry['structure']} does not name {entry['text']}.")
        if not any(row["structure"] == entry["structure"] for row in layers.get((glyph, ()), [])):
            out.append(f"{selector}: no reading of {entry['structure']} on the glyph itself.")
        for layer in entry["readings"]:
            if (glyph, tuple(layer)) not in layers:
                out.append(
                    f"{selector}: the drawn IDS names the layer {'~'.join(layer) or '-'}, which no reading holds."
                )
    return out


def component_problems(row: Json) -> list[str]:
    """Where a row of the components table that passes the schema contradicts itself."""
    out = []
    kind, _ = I.split_component(row["component"])
    if kind not in COMPONENT_KINDS:
        return [f"{row['component']}: a {kind} reference has no row of its own."]
    if row["kind"] != COMPONENT_KINDS[kind]:
        out.append(f"{row['component']}: its kind is {COMPONENT_KINDS[kind]}.")
    if row["text"] != (I.written(row["component"]) or ""):
        out.append(f"{row['component']}: it is written {I.written(row['component']) or ''!r}.")
    if len({bool(row[key]) for key in ("relation", "target", "tier")}) != 1:
        out.append(f"{row['component']}: a relation has a target and a tier, and a row without one has neither.")
    return out


def class_problems(row: Json) -> list[str]:
    """Where a row of the classes table that passes the schema contradicts itself."""
    out = []
    if row["member"] == row["target"]:
        out.append(f"{row['member']}: a member is not its own target.")
    if row["basis"] == "editorial" and (row["tier"] != "editorial" or not row["note"]):
        out.append(f"{row['member']}: an editorial row has the tier editorial and a note.")
    elif row["basis"] != "editorial" and row["tier"] == "editorial":
        out.append(f"{row['member']}: only an editorial row has the tier editorial.")
    return out


def problems(kind: str, value: object, outlines: Json | None = None) -> list[str]:
    """Every problem of `value` as a file or row of `kind`: the schema's, then the invariants'."""
    found = schema_problems(kind, value)
    if found or not isinstance(value, dict):
        return found
    if kind == "outlines":
        return outline_problems(value)
    if kind == "cuts":
        return cut_problems(value, outlines)
    if kind == "component":
        return component_problems(value)
    if kind == "class":
        return class_problems(value)
    return []


def validate(kind: str, value: object, outlines: Json | None = None) -> None:
    """Raise `FormatError` unless `value` follows the format as a file or row of `kind`."""
    found = problems(kind, value, outlines)
    if found:
        raise FormatError(found)
