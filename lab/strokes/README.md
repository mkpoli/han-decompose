# Stroke lab

Experiments in dividing a glyph's outline into its strokes, kept as they were run. They are the
starting point for the stroke layer below components and are not part of the package.

## `donor/` — eight ways to cut a donor glyph into strokes

From an `ids-input` worktree on `8916be817` (2026-11-07), run 2026-11-02.

| File | What it is |
|---|---|
| `lab_donor_strokes.py` | Runs eight methods on 25 donor glyphs and writes `donor-strokes-lab.json`: nearest centreline, skeleton, KanjiVG-shaped band, warp, notch-pair neck cut, neck watershed, hybrid, geodesic. |
| `cut_donor_strokes.py`, `split_donor_strokes.py` | The earlier single-method cutters the lab grew from. |
| `adopt_neck_cut.py` | Writes the neck cut's strokes back as the chosen result. |
| `donor-strokes-lab.html`, `donor-strokes-lab.json.gz` | The comparison page and its data. Unzip the data beside the page to view it. |
| `leaf-stroke-types.json`, `stroke-paths/` | Stroke types per leaf component and the KanjiVG-guided stroke paths drawn for review. |

Every method tiles the ink exactly by construction. The notch-pair neck cut gave the cleanest
strokes of the eight. None was clean enough to adopt: joins come out as rounded blobs and curves
lose their shape.

## `mountain/` — 山 in three strokes

From an `ids-input` worktree on `97724d4db` (2026-11-03).

| File | What it is |
|---|---|
| `split_mountain_strokes.py` | Neck-cuts each 山 instance into ㇑㇄㇑ along KanjiVG and writes `strokes` and `tiling` into the instance data. `STROKE_LAB` names the checkout holding the neck cut. |
| `build_mountain_instances.py`, `check_mountain_instances.py` | Build and check the 山 instance data (`data/mountain-instances.json.gz` in `ids-input`). |
| `split_wan.py` | The same for 萬's 山. |
| `build_donor_parts.diff` | The uncommitted change to `scripts/build_donor_parts.py` these scripts expect. |

All 2,220 instances in the data split into three strokes covering the ink once (area 1.0,
overlap 0).

## `overlap/` — overlapping stroke reconstruction (method 9)

Clean-room geometric stroke reconstruction inspired by Berio et al. (2022, *StrokeStyles*, ACM TOG),
using only `shapely`, `scipy`, `scikit-image`, `numpy`, and `pillow` (no GPL code, no CGAL).

| File | What it is |
|---|---|
| `overlap_cut.py` | Notch-pair neck cuts + medial-axis junction graph (X/T/L/Y) + host-vs-stem overlapping bridge reconstruction (`extract_strokes_guided` and `extract_strokes_unguided`), plus strict 1-to-1 Hungarian stroke & deletion IoU metrics. |
| `bench_overlap.py` | Benchmarks against all 8 archived methods on the 25 山 donors, artificially unioned Noto Sans/Serif (`十 土 木 大 口 日 田 永 豕`), and real fused `豕` across static styles (Fangsong, Kai, WenKai, Woodblock, Plangothic), writing JSON + SVG comparison HTML. |
| `test_overlap_cut.py` | Unit tests on synthetic `+`, `T`, and `山` geometries. |

On the 25 archived 山 donors, `overlap_guided` beats `neckcut` in 25/25 donors (mean stroke IoU
0.9793 vs 0.9414; deletion IoU 0.9845 vs 0.9635; union fidelity 1.0000). On artificially unioned
Noto Sans/Serif (`十 土 木 大 口 日 田 永 豕`), mean stroke IoU reaches 0.9319 (del 0.9772) in Sans
and 0.9603 (del 0.9872) in Serif.

## Elsewhere

The code that reached `main` in other repositories:

- han-compose `src/han_compose/kanjivg_cuts.py`: `Cutter.owners` and `groups` map each contour to the
  KanjiVG strokes whose centrelines run inside it, and mark contours two strokes share; `less` and
  `taken` remove a component or a stroke at contour grain.
- han-compose `js/src/strokes.js`: `splitStroke` lifts a stroke that owns all its contours.
- ids-input `docs/enclosure-graft.md` (#512): `graftTail` cuts a fused contour along a scanline at the
  same places in both masters.
