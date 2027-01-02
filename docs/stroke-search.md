# Finding a real stroke of a given size

`han-decompose find-strokes` lists the strokes one font draws nearest a wanted size. A stroke cut
out of a glyph carries the seam it was cut along; a stroke the font draws clear of every other has
none, and can be used as it is.

```sh
uv run han-decompose find-strokes regular 一 --width 626 --height 101 --thickness 58 --slope 3.6
```

```
character  selector  contour  width   height  thickness  slope  gap   touches  distance
拦         U+62E6    4        628.9   98.63   51.2       4.7    12.8  no       0.1283
亼         U+4EBC    1        561.52  107.42  53.4       6.3    50.0  no       0.1564
垣         U+57A3    0        649.42  99.61   49.4       5.0    50.0  no       0.1669
```

| Option | Meaning |
|---|---|
| `--width`, `--height`, `--thickness` | Sizes in units of the 1000-unit em; at least one |
| `--slope` | Degrees counter-clockwise from level |
| `--limit`, `-n` | How many to list; 10 |
| `--touching` | Also strokes that touch other ink, marked `yes` |
| `--font` | Another font of the same design, as `tw-kai-ext-b@11510.2` |
| `--json` | JSON with each stroke's box, its contour in the form of [format.md](format.md) (4.3), and SVG path data, y up |
| `--html FILE` | Also a page with a picture of each stroke in its glyph and against the size asked for |

From Python:

```python
from han_decompose.stroke_search import find

for hit in find("regular", "一", width=626, height=101, thickness=58, slope=3.6):
    print(hit.stroke.selector, hit.stroke.contour, hit.distance, hit.outline)
```

## Fonts

A search reads one font and never mixes two. A style is the first font of its design in
[pins/fonts.json](../pins/fonts.json); `--font` names another of the same design.

| Style | Design |
|---|---|
| `sans` | `source-han-sans` |
| `serif` | `source-han-serif` |
| `woodblock` | `nom-na-tong` |
| `fangsong` | `zhuque-fangsong` |
| `regular` | `tw-kai` |
| `pen-writing` | `kureedo` |

Only glyphs of ideographs are read, each glyph once.

## What is listed

- **Contour.** The stroke is a whole contour of the font, named by its index in the glyph. A stroke
  the font has merged with another into one contour is never listed, with or without `--touching`, nor is a contour with a counter cut out of it.
- **Free.** No other ink comes within 1 unit of it; a gap up to 1.4 may be counted as touching. `gap` is the distance to the nearest
  ink, measured up to 50 units.
- **Thickness.** The median across the body, from 15% to 80% of the length, or the middle half of an upright.
- **Distance.** The natural logarithm of each size over the size asked for, and the slope's
  difference over 60°, as the root of the sum of their squares. 0.1 is about a tenth off in one
  size, or 6° off.

## Kinds

The kind is read from the outline alone: its direction, its taper and its bow.

| Kind | Read as |
|---|---|
| 一 | Within 20° of level, at least three times as long as thick |
| 丨 | Within 12° of upright, no hook; within 4° when shorter than 340 units |
| 亅 | Upright, with a hook to the left at the foot |
| 丿 | Falling to the left, pressed at the top or bowed to the lower right |
| ㇀ | Rising to the right, pressed at the lower left |
| ㇏ | Falling to the right, 260 units or longer |
| 丶 | Falling to the right and shorter or fuller than ㇏, or a short steep dot as at the left of 忄 or in 灬 |

Strokes that turn (㇕, ㇄, ㇂, ㇁) are not listed. In `sans`, where strokes do not taper, a straight 丿
and a ㇀ look alike and may be listed as either. Of the slanting kinds, one with a short stub joined
to it, or a shallow bend as in 巛, can still be listed. The long dot of 不 in a regular style can be
read as ㇏, and a short falling stroke as 丿 where the eye sees a dot: when a search finds little,
try the other kind.

## The index

The first search of a font measures all of it, which takes minutes, and writes
`<cache>/strokes/<version>/<font>.tsv.gz`, 0.3 to 6 MB. Building it again gives the same bytes. It
holds measurements only; outlines are read from the font. A change to the measurements raises
`VERSION` in `src/han_decompose/stroke_search.py`, and old indexes can then be removed.
