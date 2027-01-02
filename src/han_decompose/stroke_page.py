"""The strokes a search found, as one HTML page that needs no other file."""

from collections.abc import Sequence
from html import escape

from .outline import Contour, Face, Q
from .stroke_search import FAR, Hit, turn

STYLE = """
:root{color-scheme:light dark;--canvas:light-dark(#f3f3f6,#111114);--surface:light-dark(#fff,#1b1b20);
--ink:light-dark(#1c1c22,#ececf2);--muted:light-dark(#5c5c68,#a5a5b2);--rest:light-dark(#c2c2cc,#4a4a55);
--line:light-dark(#e1e1e8,#2e2e36);--accent:light-dark(#2944c7,#8ea8ff);--bar:light-dark(#8a8a96,#6f6f7e)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box}
html{scrollbar-width:thin;scrollbar-color:var(--bar) transparent}
body{margin:0;padding:24px;background:var(--canvas);color:var(--ink);
font:14px/1.5 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}
header{display:flex;align-items:flex-start;gap:16px;margin-bottom:24px}
h1{margin:0;font-size:20px;line-height:1.3}header p{margin:4px 0 0;color:var(--muted)}
button{margin-left:auto;padding:8px;border:1px solid var(--bar);border-radius:8px;background:var(--surface);
color:var(--ink);cursor:pointer;line-height:0}
button:hover{border-color:var(--ink)}button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
ol{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,320px),1fr));gap:16px;margin:0;padding:0;list-style:none}
li{padding:16px;border:1px solid var(--line);border-radius:12px;background:var(--surface)}
h2{display:flex;align-items:baseline;gap:8px;margin:0 0 8px;font-size:20px;font-weight:500;line-height:1.3}
h2 span{font-size:13px;color:var(--muted)}h2 b{margin-left:auto;font-size:14px;font-variant-numeric:tabular-nums}
svg{display:block;width:100%;height:auto}.rest{fill:var(--rest)}.hit{fill:var(--accent)}
.wish{fill:none;stroke:var(--muted);stroke-width:4;stroke-dasharray:14 10}
dl{display:grid;grid-template-columns:repeat(3,1fr);gap:8px 16px;margin:16px 0 0}
dt{font-size:12px;color:var(--muted)}dd{margin:0;font-variant-numeric:tabular-nums}
dd small{font-size:12px;color:var(--muted)}
"""
SWITCH = (
    "const r=document.documentElement;document.querySelector('button').onclick=()=>{"
    "const d=r.dataset.theme?r.dataset.theme==='dark':matchMedia('(prefers-color-scheme:dark)').matches;"
    "r.dataset.theme=d?'light':'dark'}"
)
ICON = (
    '<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" style="width:18px">'
    '<circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/>'
    '<path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/></svg>'
)


def path_of(contour: Contour) -> str:
    """A contour as SVG path data in units, y up."""
    letters, flat = contour
    points = [(flat[i] / Q, flat[i + 1] / Q) for i in range(0, len(flat), 2)]
    out: list[str] = []
    at = index = 0

    def put(letter: str, *run: tuple[float, float]) -> None:
        out.append(letter + " ".join(f"{x:g} {y:g}" for x, y in run))

    while index < len(letters):
        letter = letters[index]
        index += 1
        count = {"M": 1, "L": 1, "C": 3}.get(letter, 0)
        if letter == "Q":
            end = index
            while end < len(letters) and letters[end].isdigit():
                end += 1
            count, index = int(letters[index:end]), end
        run = points[at : at + count]
        at += count
        if letter != "Q":
            put(letter, *run)
            continue
        if letters[index : index + 1] == "*":
            index += 1
            start = ((run[-1][0] + run[0][0]) / 2, (run[-1][1] + run[0][1]) / 2)
            put("M", start)
            run = [*run, start]
        # Between two points off the curve lies one on it, halfway.
        for here, after in zip(run[:-2], run[1:-1], strict=True):
            put("Q", here, ((here[0] + after[0]) / 2, (here[1] + after[1]) / 2))
        put("Q", *run[-2:])
    return "".join(out) + "Z"


def _signed(value: float, unit: str = "") -> str:
    near = round(value)
    return f"{near:+d}{unit}".replace("-", "−") if near else f"±0{unit}"


def page(title: str, hits: Sequence[Hit], wish: dict[str, float | None], face: Face) -> str:
    """The hits side by side: each stroke coloured in the glyph it was drawn for, and alone under it
    at the same scale, over a dashed box of the size asked for."""
    cards = []
    for hit in hits:
        stroke = hit.stroke
        whole = "".join(path_of(contour) for contour in face.contours(stroke.selector) or [])
        own = path_of(hit.outline)
        x0, y0, x1, y1 = stroke.box
        width, height = wish.get("width") or stroke.width, wish.get("height") or stroke.height
        across, tall = max(width, stroke.width), max(height, stroke.height) + 80
        facts = [
            ("Width", stroke.width, wish.get("width"), ""),
            ("Height", stroke.height, wish.get("height"), ""),
            ("Thickness", stroke.thickness, wish.get("thickness"), ""),
            ("Slope", stroke.slope, wish.get("slope"), "°"),
        ]
        rows = "".join(
            f"<div><dt>{name}</dt><dd>{round(have, 1):g}{unit}"
            + ("" if want is None else f" <small>{_signed(turn(have, want) if unit else have - want, unit)}</small>")
            + "</dd></div>"
            for name, have, want, unit in facts
        )
        gap = "touches" if stroke.touches else f"≥{FAR:g}" if stroke.gap >= FAR else f"{stroke.gap:g}"
        rows += f"<div><dt>Gap</dt><dd>{gap}</dd></div><div><dt>Contour</dt><dd>{stroke.contour}</dd></div>"
        middle_x, middle_y = (x0 + x1) / 2, (y0 + y1) / 2
        left = min(0.0, 500 - across / 2)
        view = f"{left:g} {-tall / 2:g} {max(1000.0, across):g} {tall:g}"
        cards.append(
            f'<li><h2>{escape(stroke.character)} <span>{stroke.selector}</span><b title="Distance">'
            f"{hit.distance:.3f}</b></h2>"
            f'<svg viewBox="0 -900 1000 1080" role="img" aria-label="{stroke.selector}, contour {stroke.contour}">'
            f'<g transform="scale(1 -1)"><path class="rest" d="{whole}"/><path class="hit" d="{own}"/></g></svg>'
            f'<svg viewBox="{view}" aria-hidden="true">'
            f'<g transform="translate({500 - middle_x:g} {middle_y:g}) scale(1 -1)">'
            f'<path class="hit" d="{own}"/></g><rect class="wish" x="{500 - width / 2:g}" y="{-height / 2:g}" '
            f'width="{width:g}" height="{height:g}"/></svg><dl>{rows}</dl></li>'
        )
    listed = f"<ol>{''.join(cards)}</ol>" if cards else "<p>No strokes found</p>"
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body><header><div><h1>{escape(title)}</h1>"
        f"<p>{escape(face.row.get('name', face.id))} {escape(str(face.row.get('version', '')))}</p></div>"
        f'<button type="button" aria-label="Light or dark">{ICON}</button></header>'
        f"{listed}<script>{SWITCH}</script></body></html>\n"
    )
