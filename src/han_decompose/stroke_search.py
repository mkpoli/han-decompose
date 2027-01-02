"""Single strokes a font draws as contours of their own, measured, and looked up by size.

A stroke cut out of a glyph carries the seam it was cut along; one the font draws free of every
other stroke has none. This module measures each contour that is one plain stroke, notes whether it
touches other ink, and answers which of them come nearest a wanted size in one font.

A font's strokes are kept in `<cache>/strokes/<version>/<font>.tsv.gz`, written on the first
question and the same bytes on every build. Outlines are read from the font when a hit is listed.
"""

import csv
import gzip
import io
import math
from collections.abc import Iterator, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from fontTools.pens.basePen import decomposeQuadraticSegment

from . import identifiers as I
from . import pins
from .geometry import Array, Box
from .outline import Contour, Face, Q
from .store import compressed

#: The design each style is read in.
STYLES = {
    "sans": "source-han-sans",
    "serif": "source-han-serif",
    "woodblock": "nom-na-tong",
    "fangsong": "zhuque-fangsong",
    "regular": "tw-kai",
    "pen-writing": "kureedo",
}
#: The kinds of stroke told apart. A stroke that turns (㇕, ㇄, ㇂) is none of them.
KINDS = ("一", "丨", "丿", "㇏", "丶", "㇀", "亅")
#: The version of the measurements; a change to them or to the columns makes another index.
VERSION = 1
COLUMNS = ("selector", "contour", "kind", "x0", "y0", "x1", "y1", "thickness", "slope", "gap")

#: How far, in units, a flattened curve may run from the curve.
FLAT = 0.2
#: Ink nearer than this, in units, touches.
TOUCH = 1.0
#: Ink shorter or thinner than this is a speck: an artefact of how the font was merged.
SPECK_LENGTH, SPECK_THICKNESS = 40.0, 10.0
#: Gaps are measured up to this many units.
FAR = 50.0
#: Degrees of slope that count as much as a size wrong by a factor of e.
SLOPE = 60.0
#: The sections a stroke is measured at, as shares of its length.
STATIONS = np.linspace(0.03, 0.97, 48)


@dataclass(frozen=True)
class Measure:
    """One contour read as a stroke: its kind, its thickness in units, and its slope in degrees,
    counter-clockwise from level."""

    kind: str
    thickness: float
    slope: float


@dataclass(frozen=True)
class Stroke:
    """One stroke of a font: the contour of a glyph, in units of the 1000-unit em."""

    selector: str
    contour: int
    kind: str
    box: Box
    thickness: float
    slope: float
    #: The distance to the nearest other ink, 0 where it touches, at most `FAR`.
    gap: float

    @property
    def width(self) -> float:
        return round(self.box[2] - self.box[0], 2)

    @property
    def height(self) -> float:
        return round(self.box[3] - self.box[1], 2)

    @property
    def touches(self) -> bool:
        return self.gap == 0

    @property
    def character(self) -> str:
        return "".join(chr(int(part.removeprefix("U+"), 16)) for part in self.selector.split("."))


@dataclass(frozen=True)
class Hit:
    """A stroke found for a wish, and how far it is from it: 0 is the wish itself, 0.1 about a
    tenth off in one measure."""

    font: str
    stroke: Stroke
    distance: float
    outline: Contour


def ring_of(contour: Contour) -> Array:
    """A contour flattened to a closed polyline in units, the first point repeated at the end."""
    letters, flat = contour
    points = [(flat[i] / Q, flat[i + 1] / Q) for i in range(0, len(flat), 2)]
    out: list[tuple[float, float]] = []
    at = 0

    def curve(control: Sequence[tuple[float, float]]) -> None:
        # A chord over 1/n of a curve is off it by at most its second derivative over 8 n².
        bend = max(
            math.hypot(a[0] - 2 * b[0] + c[0], a[1] - 2 * b[1] + c[1])
            for a, b, c in zip(control, control[1:], control[2:], strict=False)
        )
        degree = len(control) - 1
        steps = math.ceil(math.sqrt(degree * (degree - 1) * bend / (8 * FLAT))) or 1
        for step in range(1, steps + 1):
            t = step / steps
            u = 1 - t
            if len(control) == 3:
                weights: tuple[float, ...] = (u * u, 2 * u * t, t * t)
            else:
                weights = (u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t)
            out.append(
                (
                    sum(w * x for w, (x, _) in zip(weights, control, strict=True)),
                    sum(w * y for w, (_, y) in zip(weights, control, strict=True)),
                )
            )

    index = 0
    while index < len(letters):
        letter = letters[index]
        index += 1
        if letter in "ML":
            out.append(points[at])
            at += 1
        elif letter == "C":
            curve([out[-1], *points[at : at + 3]])
            at += 3
        else:
            end = index
            while end < len(letters) and letters[end].isdigit():
                end += 1
            count = int(letters[index:end])
            index = end
            run = points[at : at + count]
            at += count
            if letters[index : index + 1] == "*":
                index += 1
                start = ((run[-1][0] + run[0][0]) / 2, (run[-1][1] + run[0][1]) / 2)
                out.append(start)
                run = [*run, start]
            for control, end_point in decomposeQuadraticSegment(run):
                curve([out[-1], control, end_point])
    if out[0] != out[-1]:
        out.append(out[0])
    return np.asarray(out, dtype=np.float64)


def _sections(ring: Array) -> tuple[float, float, Array, Array, bool, Array] | None:
    """The stroke cut across its long axis: the axis's angle, its length, and the lower and upper
    edge at each of `STATIONS` as points, and whether a section near an end is more than one run of
    ink, as where a hook curls back, and the outline
    itself along the axis; None where one along the body is."""
    a, b = ring[:-1], ring[1:]
    cross = a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]
    area = cross.sum() / 2
    if abs(area) < 1:
        return None
    centre = ((a + b) * cross[:, None]).sum(0) / (6 * area)
    p, q = a - centre, b - centre
    cross = p[:, 0] * q[:, 1] - q[:, 0] * p[:, 1]
    xx = (cross * (p[:, 0] ** 2 + p[:, 0] * q[:, 0] + q[:, 0] ** 2)).sum() / (12 * area)
    yy = (cross * (p[:, 1] ** 2 + p[:, 1] * q[:, 1] + q[:, 1] ** 2)).sum() / (12 * area)
    xy = (cross * (p[:, 0] * q[:, 1] + 2 * p[:, 0] * p[:, 1] + 2 * q[:, 0] * q[:, 1] + q[:, 0] * p[:, 1])).sum() / (
        24 * area
    )
    angle = 0.5 * math.atan2(2 * xy, xx - yy)  # in (-90°, 90°]: u runs to the right
    along = np.array([math.cos(angle), math.sin(angle)])
    across = np.array([-along[1], along[0]])
    u, v = (ring - centre) @ along, (ring - centre) @ across
    low, length = float(u.min()), float(np.ptp(u))
    lower, upper = [], []
    curls = False
    for station in STATIONS:
        at = low + station * length
        crossing = np.nonzero((u[:-1] <= at) != (u[1:] <= at))[0]
        if len(crossing) != 2:
            if 0.25 < station < 0.75 or len(crossing) < 2:
                return None
            curls = True
        share = (at - u[crossing]) / (u[crossing + 1] - u[crossing])
        ends = np.sort(v[crossing] + share * (v[crossing + 1] - v[crossing]))
        lower.append((at, ends[0]))
        upper.append((at, ends[-1]))
    # The first and last sections also take in the ink beyond them, where a thin bar can lie.
    for edge, beyond in ((0, u <= lower[0][0]), (-1, u >= lower[-1][0])):
        at = lower[edge][0]
        lower[edge] = (at, min(lower[edge][1], v[beyond].min()))
        upper[edge] = (at, max(upper[edge][1], v[beyond].max()))
    return math.degrees(angle), length, np.array(lower), np.array(upper), curls, np.column_stack([u, v])


def _stub(outward: Array) -> bool:
    """Whether ink stands out from a level or upright stroke short of its end: a section much wider than the body
    and beyond it a run as wide as the body. The sections run from the middle outward, their widths
    in units of the stroke's thickness. The pressed head of a brush stroke and the triangle of a
    serif narrow to the end without such a run."""
    wide = np.flatnonzero(outward > 1.6)
    if not len(wide):
        return False
    plain = (outward[wide[0] :] > 0.8) & (outward[wide[0] :] < 1.2)
    return bool((np.convolve(plain, np.ones(4)) == 4).any())


def measure(ring: Array) -> Measure | None:
    """A closed outline read as one plain stroke, or None where it is not one: it branches, turns,
    or is as broad as it is long."""
    cut = _sections(ring)
    if cut is None:
        return None
    angle, length, lower, upper, curls, outline = cut
    widths = upper[:, 1] - lower[:, 1]
    middle = (lower + upper) / 2
    # A hook can curl back over the foot of an upright, so an upright's body is read further in.
    inner = (STATIONS > 0.27) & (STATIONS < 0.73) if abs(angle) >= 75 else (STATIONS >= 0.15) & (STATIONS <= 0.8)
    first, last = middle[inner][0], middle[inner][-1]
    lean = math.degrees(math.atan2(last[1] - first[1], last[0] - first[0]))
    line = first[1] + (middle[:, 0] - first[0]) * (last[1] - first[1]) / (last[0] - first[0])
    off = (middle[:, 1] - line)[inner]
    bow = float(off[np.argmax(np.abs(off))]) / length
    across = widths * math.cos(math.radians(lean))
    thickness = float(np.median(across[inner]))
    # A branch thinner than the step between two sections shows in the corners of the outline.
    at, side = outline[(outline[:, 0] > first[0]) & (outline[:, 0] < last[0])].T
    under = np.interp(at, lower[:, 0], lower[:, 1]) - side
    over = side - np.interp(at, upper[:, 0], upper[:, 1])
    if len(at) and max(under.max(), over.max()) > 0.6 * thickness:
        return None
    slope = (angle + lean + 90) % 180 - 90
    aspect = length / thickness
    body = across[inner]
    even = float(body.max() / max(body.min(), 1e-6)) <= 1.9 and abs(bow) <= 0.06
    start, end = (
        float(across[(STATIONS > 0.12) & (STATIONS < 0.35)].mean()),
        float(across[(STATIONS > 0.65) & (STATIONS < 0.88)].mean()),
    )
    half = len(STATIONS) // 2
    low, high = across[:half][::-1] / thickness, across[half:] / thickness
    kind = None
    if length < SPECK_LENGTH or thickness < SPECK_THICKNESS:
        return None
    if float(body.max()) > 2.5 * thickness or abs(bow) > 0.15:
        return None
    if abs(slope) <= 20 and aspect >= 3 and even:
        # A hook (乛) hangs below the line at the right end; the triangle of a serif stands above.
        hook = float((line - lower[:, 1])[STATIONS > 0.85].max())
        # Ink across the left end, or the full height of the right one, is another stroke: the
        # triangle of a serif has come down by then.
        crossed = float(max(across[STATIONS < 0.15].max(), across[-1])) > 2.6 * thickness
        kind = None if crossed or hook > 1.6 * thickness or _stub(low) or _stub(high) else "一"
    elif abs(slope) >= 78 and (aspect >= 3 or length >= 220) and even:
        # Station 0 is the foot where the axis points up, and the head where it points down; the
        # left is above the axis in the first case and below it in the second.
        foot = STATIONS < 0.28 if angle > 0 else STATIONS > 0.72
        left = (upper[:, 1] - line) if angle > 0 else (line - lower[:, 1])
        right = (line - lower[:, 1]) if angle > 0 else (upper[:, 1] - line)
        head = STATIONS > 0.72 if angle > 0 else STATIONS < 0.28
        if float(right[foot].max()) > 1.6 * thickness or float(across[head].max()) > 2.6 * thickness:
            return None
        # The long arm of a corner (冂) pulls the axis over, and no section shows its full reach.
        rise = math.tan(math.radians(lean))
        reach = (outline[:, 1] - first[1] - (outline[:, 0] - first[0]) * rise) * (-1 if angle > 0 else 1)
        if float(reach.max()) > 2.2 * thickness or _stub(high if angle > 0 else low):
            return None
        if float(left[foot].max()) <= 1.25 * thickness:
            # A short one that leans is a dot, as at the left of 忄 or in 灬.
            kind = "丶" if length < 340 and abs(slope) < 86 else "丨"
            if _stub(low if angle > 0 else high):
                return None
        else:
            # A section through a hook spans the upright and the hook; a falling stroke, as the left
            # leg of 月, is nowhere much wider than its body. The last section is left out, since it
            # takes in all the ink beyond it. A hook on a bowed body is the ㇁ of 犭.
            inward = across[foot][1:] if angle > 0 else across[foot][:-1]
            hooked = curls or float(inward.max()) > 1.7 * thickness
            falls = slope > 0 or slope < -86
            if abs(slope) >= 86 and hooked:
                kind = "亅" if abs(bow) <= 0.03 else None
            else:
                kind = "丿" if falls else None
    elif aspect < 1.5 or -12 < slope < 8 or float(across.max()) > 3 * thickness:
        return None
    elif abs(slope) >= 78:
        # Too short for an upright it is a dot; one that thins to a point is still an upright.
        kind = "丶" if aspect < 3 else "丨" if abs(bow) <= 0.03 else "丿" if slope > 0 else None
    elif slope < 0:
        # Falling to the right: a press is long, a dot short or full.
        kind = "丶" if length < 260 or aspect < 4.5 else "㇏"
    else:
        # `start` is the lower left end. A rise is pressed there and thins upward, and so is
        # the left dot of 忄, short and steep; a falling stroke is pressed at the top and bows to
        # the lower right.
        if start > 1.2 * end:
            kind = "丶" if slope > 55 and length < 230 else "㇀"
        elif end > 1.2 * start or bow < -0.012 or slope > 62:
            kind = "丿"
        else:
            kind = "㇀"
        # One that bows the other way bends, as the strokes of 巛 do.
        if bow > 0.05 or (kind == "㇀" and bow < -0.08):
            return None
    if kind is None or (curls and kind != "亅"):
        return None
    return Measure(kind, round(thickness, 1), round(slope % 180 if kind in "丨亅" else slope, 1))


def _winding(points: Array, ring: Array) -> Array:
    """How often a closed outline runs round each point."""
    a, b = ring[:-1], ring[1:]
    x, y = points[:, :1], points[:, 1:]
    side = (b[:, 0] - a[:, 0]) * (y - a[:, 1]) - (x - a[:, 0]) * (b[:, 1] - a[:, 1])
    up = (a[:, 1] <= y) & (b[:, 1] > y) & (side > 0)
    down = (a[:, 1] > y) & (b[:, 1] <= y) & (side < 0)
    return np.asarray(up.sum(1) - down.sum(1), dtype=np.float64)


def _distance(points: Array, ring: Array, most: float) -> float:
    """The least distance from the points to the outline, or `most` where none is nearer."""
    a, b = ring[:-1], ring[1:]
    low, high = points.min(0) - most, points.max(0) + most
    near = ((np.maximum(a, b) >= low) & (np.minimum(a, b) <= high)).all(1)
    if not near.any():
        return most
    a, d = a[near], (b - a)[near]
    size = np.maximum((d**2).sum(1), 1e-12)
    t = np.clip(((points[:, None] - a) * d).sum(2) / size, 0, 1)
    return min(most, float(np.sqrt((((a + t[..., None] * d) - points[:, None]) ** 2).sum(2).min())))


def _area(ring: Array) -> float:
    """The area inside a closed outline, negative where it runs clockwise."""
    a, b = ring[:-1], ring[1:]
    return float((a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]).sum() / 2)


def _box(ring: Array) -> Box:
    (x0, y0), (x1, y1) = ring.min(0).tolist(), ring.max(0).tolist()
    return x0, y0, x1, y1


def _crosses(first: Array, second: Array) -> bool:
    """Whether an edge of one outline crosses an edge of the other."""
    a, b = first[:-1, None], first[1:, None]
    c, d = second[None, :-1], second[None, 1:]

    def side(p: Array, q: Array, r: Array) -> Array:
        pq, pr = q - p, r - p
        out: Array = pq[..., 0] * pr[..., 1] - pq[..., 1] * pr[..., 0]
        return out

    return bool(((side(a, b, c) * side(a, b, d) < 0) & (side(c, d, a) * side(c, d, b) < 0)).any())


def gap_of(rings: Sequence[Array], index: int) -> float | None:
    """How far one contour's ink is from the rest of the glyph's: 0 where they touch, `FAR` where
    nothing is nearer; None where the contour is a counter, which has no ink, or has one cut out of it."""
    own, others = rings[index], [ring for at, ring in enumerate(rings) if at != index and np.ptp(ring, 0).all()]
    points = own[:-1]
    around = sum((_winding(points, ring) for ring in others), np.zeros(len(points)))
    turn = 1 if _area(own) > 0 else -1
    # A counter runs against the ink it is cut out of.
    if np.median(around) * turn < 0:
        return None
    x0, y0, x1, y1 = _box(own)
    gap = 0.0 if around.any() else FAR
    for ring in others:
        u0, v0, u1, v1 = _box(ring)
        if max(u0 - x1, x0 - u1, v0 - y1, y0 - v1) > gap:
            continue
        within = _winding(ring[:-1], own) != 0
        if within.all() and turn * _area(ring) < 0:
            return None
        if within.any() or _crosses(own, ring):
            gap = 0.0
            continue
        # Outlines that do not cross are nearest at a corner of one of them.
        gap = _distance(ring[:-1], own, _distance(points, ring, gap))
    # Each of two flattened curves may have drawn back by `FLAT`.
    return 0.0 if gap < TOUCH + 2 * FLAT else round(gap, 1)


def strokes_of(selector: str, contours: Sequence[Contour]) -> list[Stroke]:
    """The contours of a glyph that are one plain stroke each."""
    rings = [ring_of(contour) for contour in contours]
    out = []
    for index, ring in enumerate(rings):
        found = measure(ring)
        gap = None if found is None else gap_of(rings, index)
        if found is None or gap is None:
            continue
        x0, y0, x1, y1 = (round(value, 2) for value in _box(ring))
        out.append(Stroke(selector, index, found.kind, (x0, y0, x1, y1), found.thickness, found.slope, gap))
    return out


def _han(selector: str) -> bool:
    point = int(selector.removeprefix("U+").split(".")[0], 16)
    return (
        0x3400 <= point <= 0x4DBF
        or 0x4E00 <= point <= 0x9FFF
        or 0xF900 <= point <= 0xFAFF
        or 0x20000 <= point <= 0x3FFFF
    )


def ideographs(face: Face) -> list[str]:
    """One selector for each glyph a font draws an ideograph with, in code point order."""
    seen: set[str] = set()
    out = []
    for selector in sorted(filter(_han, face.selectors()), key=I.order):
        name = face.glyph_name(selector)
        if name is not None and name not in seen:
            seen.add(name)
            out.append(selector)
    return out


_STATE: dict[str, Face] = {}


def _open(font: str, cache: Path | None) -> None:
    _STATE["face"] = Face.pinned(font, cache)


def _work(selectors: list[str]) -> list[Stroke]:
    face = _STATE["face"]
    return [stroke for selector in selectors for stroke in strokes_of(selector, face.contours(selector) or [])]


def build(font: str, workers: int = 4, cache: Path | None = None) -> Iterator[Stroke]:
    """Every plain stroke of a pinned font, in code point order whatever the number of processes."""
    face = Face.pinned(font, cache)
    try:
        selectors = ideographs(face)
    finally:
        face.close()
    jobs = [selectors[at : at + 256] for at in range(0, len(selectors), 256)]
    with ProcessPoolExecutor(workers, initializer=_open, initargs=(font, cache)) as pool:
        for rows in pool.map(_work, jobs):
            yield from rows


def index_path(font: str, cache: Path | None = None) -> Path:
    """Where a font's strokes are kept."""
    return (cache or pins.cache_root()) / "strokes" / str(VERSION) / f"{font}.tsv.gz"


def write_index(path: Path, strokes: Iterator[Stroke]) -> None:
    """A font's strokes as a table, written whole."""
    text = io.StringIO()
    writer = csv.writer(text, delimiter="\t", lineterminator="\n")
    writer.writerow(COLUMNS)
    for s in strokes:
        numbers = (f"{value:g}" for value in (*s.box, s.thickness, s.slope, s.gap))
        writer.writerow((s.selector, s.contour, s.kind, *numbers))
    pins._write(path, compressed(text.getvalue()))


@lru_cache(maxsize=len(STYLES))
def _read(path: Path, _changed: int) -> tuple[Stroke, ...]:
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        rows = csv.reader(file, delimiter="\t")
        next(rows)
        return tuple(
            Stroke(r[0], int(r[1]), r[2], (float(r[3]), float(r[4]), float(r[5]), float(r[6])), *map(float, r[7:10]))
            for r in rows
        )


def index(font: str, workers: int = 4, cache: Path | None = None) -> tuple[Stroke, ...]:
    """A pinned font's strokes, measured and kept on the first call."""
    path = index_path(font, cache)
    if not path.exists():
        write_index(path, build(font, workers, cache))
    return _read(path, path.stat().st_mtime_ns)


def turn(have: float, want: float) -> float:
    """The degrees between two slopes, as lines without a direction: from −90 up to 90."""
    return (have - want + 90) % 180 - 90


def distance(
    stroke: Stroke,
    width: float | None = None,
    height: float | None = None,
    thickness: float | None = None,
    slope: float | None = None,
) -> float:
    """How far a stroke is from a wish: the natural logarithm of its ratio to each size asked for,
    and its slope's difference over `SLOPE` degrees, as the root of the sum of their squares. A tenth
    too wide counts as much as a tenth too thick."""
    parts = [
        math.log(max(have, 0.1) / want)
        for have, want in ((stroke.width, width), (stroke.height, height), (stroke.thickness, thickness))
        if want is not None
    ]
    if slope is not None:
        parts.append(turn(stroke.slope, slope) / SLOPE)
    return math.hypot(*parts)


def font_of(style: str, font: str | None = None) -> str:
    """The one font a style is searched in: the first of its design, or the named one of that design."""
    if style not in STYLES:
        raise ValueError(f"{style!r} is not a style: {', '.join(STYLES)}.")
    chain = [str(row["id"]) for row in pins.chain(STYLES[style])]
    if font is not None and font not in chain:
        raise ValueError(f"{font} is not a font of {style}: {', '.join(chain)}.")
    return font or chain[0]


def find(
    style: str,
    kind: str,
    width: float | None = None,
    height: float | None = None,
    thickness: float | None = None,
    slope: float | None = None,
    *,
    limit: int = 10,
    touching: bool = False,
    font: str | None = None,
    workers: int = 4,
    cache: Path | None = None,
) -> list[Hit]:
    """The strokes of one kind nearest a wanted size in one font, nearest first: those that stand
    free of other ink, and with `touching` also those that do not. Sizes are in units of the
    1000-unit em, `slope` in degrees counter-clockwise from level."""
    if kind not in KINDS:
        raise ValueError(f"{kind!r} is not a kind of stroke: {' '.join(KINDS)}.")
    sizes = [size for size in (width, height, thickness) if size is not None]
    if not sizes:
        raise ValueError("Name a width, a height or a thickness.")
    if not all(math.isfinite(size) and size > 0 for size in sizes):
        raise ValueError("A size is a number above 0.")
    if slope is not None and not math.isfinite(slope):
        raise ValueError("A slope is a number of degrees.")
    name = font_of(style, font)
    ranked = sorted(
        (distance(stroke, width, height, thickness, slope), at, stroke)
        for at, stroke in enumerate(index(name, workers, cache))
        if stroke.kind == kind and (touching or not stroke.touches)
    )[: max(limit, 0)]
    face = Face.pinned(name, cache)
    try:
        return [
            Hit(name, stroke, round(far, 4), (face.contours(stroke.selector) or [])[stroke.contour])
            for far, _, stroke in ranked
        ]
    finally:
        face.close()
