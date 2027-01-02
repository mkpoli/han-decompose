"""The `han-decompose` command."""

from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Annotated, Literal

import typer

from . import __version__, aj1, descriptions, numbered, pins, stroke_search, tsv
from . import glyphwiki as wiki
from . import identifiers as I
from . import outlines as outline_files
from .cutters import kage_run
from .cutters import library as libraries
from .cutters import lift as lifts
from .cutters import survey as surveys
from .importers import composer_export, numbered_forms
from .outline import Chain, Face
from .pieces import Drawing
from .release import Release, pack
from .schema import Json
from .sealie import cluster as sealie_cluster
from .sealie import cutter as sealie_cutter
from .store import Store
from .stroke_page import page, path_of

#: The designs glyphs are read in when none is named: Source Han Sans, then Plangothic where it lacks one.
DESIGNS = ["source-han-sans", "plangothic"]

app = typer.Typer(no_args_is_help=True, add_completion=False, help=__doc__)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Print the version and exit.")
    ] = False,
) -> None:
    """Which contours of a font's Han glyph belong to which component of its description."""


@app.command()
def fetch(
    names: Annotated[
        list[str] | None, typer.Argument(help="Font or source identifiers; all when none is given.")
    ] = None,
    cache: Annotated[
        Path | None, typer.Option(help=f"The cache folder; ${pins.ENV_CACHE} or ~/.cache/han-decompose.")
    ] = None,
) -> None:
    """Fetch the pinned fonts and source tables into the cache and check each against its SHA-256."""
    try:
        for identifier, path in pins.fetch_all(set(names) if names else None, cache):
            typer.echo(f"{identifier}\t{path}")
    except (pins.PinError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error


@app.command()
def citations() -> None:
    """Print `pins/README.md`: every pinned font and source with its version, digest and terms."""
    typer.echo(pins.citations(), nl=False)


@app.command()
def parity(
    export: Annotated[Path, typer.Argument(help="A han-compose web export folder.")],
    design: Annotated[
        list[str] | None, typer.Option(help="A design of the fonts the export was written from, in order.")
    ] = None,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned fonts are in.")] = None,
) -> None:
    """Check that every glyph record of a han-compose export is the outline read here from the
    same fonts: the same contours in the same order, point for point on the export's grid."""
    try:
        with Chain.pinned(design or DESIGNS, cache) as fonts:
            result = composer_export.parity(export, fonts)
    except (pins.PinError, KeyError, ValueError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"shards\t{result.shards}\tof {result.stated[0]}")
    typer.echo(f"records\t{result.records}\tof {result.stated[1]}")
    typer.echo(f"glyph records\t{result.glyphs}")
    typer.echo(f"compared\t{result.compared}")
    typer.echo(f"identical\t{result.same}")
    typer.echo(f"different\t{len(result.different)}\t{' '.join(result.different[:20])}")
    typer.echo(f"from another font\t{len(result.other_face)}\t{' '.join(result.other_face[:20])}")
    if not result.exact:
        raise typer.Exit(1)


@app.command()
def survey(
    component: Annotated[str, typer.Argument(help="The component to cut out, as one character.")],
    design: Annotated[
        list[str] | None, typer.Option(help="A design whose fonts the glyphs are read in, in order of preference.")
    ] = None,
    source: Annotated[str, typer.Option(help="The description source.")] = "babelstone",
    grain: Annotated[
        Literal["piece", "contour", "subpiece", "auto"],
        typer.Option(
            help="Unit grain: merged pieces, individual contours, neck-cut sub-pieces, or the font's declared grain."
        ),
    ] = "piece",
    allow_subpiece: Annotated[
        bool,
        typer.Option(help="Fall back to sub-piece neck cutting when a fused glyph cannot be dealt whole."),
    ] = False,
    out: Annotated[Path | None, typer.Option(help="A folder to write outline and cut files into.")] = None,
    workers: Annotated[int, typer.Option(help="How many processes cut at once.")] = 4,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Cut one component out of every character whose description reaches it, and count what was
    found: characters read, cuts of the component that passed both checks, cuts refused, and
    characters skipped by reason."""
    if out is not None and out.exists() and any(out.iterdir()):
        typer.echo(f"{out} is not empty.", err=True)
        raise typer.Exit(1)
    designs = design or DESIGNS
    store = Store()
    read = accepted = characters = refused = 0
    reasons: dict[str, int] = {}
    try:
        for outcome in surveys.run(
            component, designs, source, workers, cache, grain=grain, allow_subpiece=allow_subpiece
        ):
            for glyph, record in outcome.glyphs.items():
                store.record(*I.split_glyph_id(glyph), record)
            if outcome.readings is not None:
                read += 1
                found = surveys.instances(outcome.readings, component)
                accepted += len(found)
                characters += bool(found)
                refused += sum(
                    cut["class"] == I.component_of(component) and cut["status"] == "refused"
                    for row in outcome.readings
                    for cut in row["cuts"]
                )
                for row in outcome.readings:
                    store.reading(row)
            elif outcome.skipped is not None:
                code = outcome.skipped["reason"]["code"]
                reasons[code] = reasons.get(code, 0) + 1
                font = (
                    outcome.skipped["glyph"].split("/")[0]
                    if "glyph" in outcome.skipped
                    else pins.chain(designs[0])[0]["id"]
                )
                store.skip(outcome.skipped, font)
    except (pins.PinError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"read\t{read}")
    typer.echo(f"characters with {component}\t{characters}")
    typer.echo(f"cuts of {component} accepted\t{accepted}")
    typer.echo(f"cuts of {component} refused\t{refused}")
    for code, total in sorted(reasons.items()):
        typer.echo(f"skipped: {code}\t{total}")
    if out is not None:
        typer.echo(f"files\t{len(store.write(out))}\t{out}")


@app.command()
def lift(
    design: Annotated[
        list[str] | None, typer.Option(help="A design whose fonts the glyphs are read in, in order of preference.")
    ] = None,
    out: Annotated[Path | None, typer.Option(help="A folder to write the files into.")] = None,
    workers: Annotated[int, typer.Option(help="How many processes cut at once.")] = 4,
    grain: Annotated[
        Literal["piece", "contour", "auto"],
        typer.Option(help="Unit grain: merged pieces, individual contours, or piece with contour fallback."),
    ] = "auto",
    include_chains: Annotated[
        bool, typer.Option("--include-chains", help="Also lift zi.tools stroke chains keyed by their &X-NNNNN; id.")
    ] = False,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Lift every CHISE entity and numbered component of the component registry that the corpus
    names out of the characters written with it, and count the forms that stand, by kind, and the
    cuts in their libraries. A form is filed under the design of the font its host glyph is in. Stroke chains
    and entities the corpus has no identifier for are counted and left out. The glyph BabelStone Han
    PUA draws for a numbered component is written with the outlines where a cut was held against
    it."""
    if out is not None and out.exists() and any(out.iterdir()):
        typer.echo(f"{out} is not empty.", err=True)
        raise typer.Exit(1)
    designs = design or DESIGNS
    store = Store()
    tried: dict[str, int] = {}
    held: set[str] = set()
    stand: dict[str, int] = {}
    hosts = readings = skipped = 0
    try:
        for outcome in lifts.run(designs, workers, cache, grain=grain, include_chains=include_chains):
            tried[outcome.kind] = tried.get(outcome.kind, 0) + 1
            for glyph, record in outcome.glyphs.items():
                store.record(*I.split_glyph_id(glyph), record)
            for row in outcome.readings:
                store.reading(row)
                held.update(
                    cut["evidence"]["referenceGlyph"]
                    for cut in row["cuts"]
                    if cut.get("evidence", {}).get("referenceGlyph", "").startswith(numbered.FONT)
                )
            for row, font in outcome.skipped:
                store.skip(row, font)
            readings += len(outcome.readings)
            skipped += len(outcome.skipped)
            if outcome.form is not None:
                stand[outcome.kind] = stand.get(outcome.kind, 0) + 1
                hosts += sum(len(cuts) for cuts in outcome.library.values())
                store.lifted(outcome.component, outcome.component, outcome.form, outcome.library)
        # The glyphs BabelStone Han PUA draws for the numbered components that were lifted.
        for reference in numbered.glyphs(descriptions.table("babelstone", cache), cache).values():
            if I.glyph_id(reference.font, reference.selector) in held:
                store.glyph(reference)
        left = lifts.registry(cache, include_chains=include_chains)[1]
    except BrokenProcessPool as error:
        typer.echo("A process could not start: run `han-decompose fetch` and check the cache.", err=True)
        raise typer.Exit(1) from error
    except (pins.PinError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    for kind in sorted(tried):
        typer.echo(f"forms: {kind}\t{stand.get(kind, 0)}\tof {tried[kind]}")
    typer.echo(f"library cuts\t{hosts}")
    typer.echo(f"hosts read\t{readings}")
    typer.echo(f"hosts skipped\t{skipped}")
    typer.echo(f"unnamed-component: left out\t{len(left)}")
    if out is not None:
        typer.echo(f"files\t{len(store.write(out))}\t{out}")


@app.command()
def read(
    out: Annotated[Path, typer.Argument(help="A folder to write the outline and cut files into.")],
    design: Annotated[
        list[str] | None, typer.Option(help="A design whose fonts the glyphs are read in, in order of preference.")
    ] = None,
    source: Annotated[str, typer.Option(help="The description source.")] = "babelstone",
    grain: Annotated[
        Literal["piece", "contour", "subpiece", "auto"],
        typer.Option(
            help="Unit grain: merged pieces, individual contours, neck-cut sub-pieces, or the font's declared grain."
        ),
    ] = "piece",
    allow_subpiece: Annotated[
        bool,
        typer.Option(help="Fall back to sub-piece neck cutting when a fused glyph cannot be dealt whole."),
    ] = False,
    workers: Annotated[int, typer.Option(help="How many processes cut at once.")] = 4,
    blocks: Annotated[list[str] | None, typer.Option(help="Blocks of 256 code points to read, as `04e`.")] = None,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Read every description of a source in a design: each glyph dealt to the components of its
    description, and deeper where they can be told apart. A block already written under the
    folder is left as it is, so a run that stopped goes on where it was."""
    designs = design or DESIGNS
    total = libraries.Counts()
    try:
        for block, counts in libraries.run(
            designs, source, out, workers, cache, blocks, grain=grain, allow_subpiece=allow_subpiece
        ):
            total.add(counts)
            typer.echo(f"{block}\t{counts.readings}\t{sum(counts.skipped.values())}", err=True)
        added = libraries.named(out, designs, cache)
    except (pins.PinError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    summary = total.summary()
    typer.echo(f"readings\t{summary['readings']}")
    for status, number in summary["cuts"].items():
        typer.echo(f"cuts {status}\t{number}\tof {summary['components'][status]} components")
    for code, number in summary["skipped"].items():
        typer.echo(f"skipped: {code}\t{number}")
    typer.echo(f"reference outlines added\t{added}")


def component_rows(cache: Path | None) -> list[Json]:
    """The rows of the component table: the Adobe-Japan1 glyphs that descriptions name, and the
    numbered components with their code points in BabelStone Han PUA."""
    table = descriptions.table("babelstone", cache)
    names = descriptions.corpus_names(cache)
    left = numbered.unnamed(table, names)
    if left:
        typer.echo(f"no identifier in the corpus, left out: {' '.join(left)}", err=True)
    return [*aj1.pinned(cache), *numbered.rows(table, names)]


@app.command()
def outlines(
    out: Annotated[Path, typer.Argument(help="A folder to write the outline files into.")],
    font: Annotated[list[str] | None, typer.Option(help="A pinned font; every pinned font when none is given.")] = None,
    workers: Annotated[int, typer.Option(help="How many processes read at once.")] = 4,
    blocks: Annotated[list[str] | None, typer.Option(help="Blocks of 256 code points to write, as `04e`.")] = None,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned fonts are in.")] = None,
) -> None:
    """Write the outline files of every glyph the pinned fonts map: contours as the font draws them
    at its pinned instance, and the pieces they divide into. A block already written is left as it
    is, so a run that stopped goes on where it was."""
    names = font or [row["id"] for row in pins.fonts()["fonts"]]
    failures: list[str] = []
    try:
        for name in names:
            written = empty = kept = 0
            for block in outline_files.run(name, out, workers, cache, blocks):
                written, empty, kept = written + block.written, empty + block.empty, kept + block.kept
                failures += [f"{name}/{selector}: {error}" for selector, error in block.failed]
                typer.echo(f"{name}\t{block.block}\t{block.written}", err=True)
            typer.echo(f"{name}\tglyphs {written}\twithout ink {empty}\tblocks kept {kept}")
    except (pins.PinError, KeyError, ValueError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    for failure in failures[:50]:
        typer.echo(failure, err=True)
    if failures:
        typer.echo(f"unreadable glyphs\t{len(failures)}", err=True)
        raise typer.Exit(1)


@app.command("find-strokes")
def find_strokes(
    style: Annotated[str, typer.Argument(help=f"The style to search: {', '.join(stroke_search.STYLES)}.")],
    kind: Annotated[str, typer.Argument(help=f"The stroke: {' '.join(stroke_search.KINDS)}.")],
    width: Annotated[float | None, typer.Option(help="Its width, in units of the em's 1000.")] = None,
    height: Annotated[float | None, typer.Option(help="Its height, in units.")] = None,
    thickness: Annotated[float | None, typer.Option(help="How thick it is, in units.")] = None,
    slope: Annotated[
        float | None, typer.Option(help="Its slope in degrees, counter-clockwise from level.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", min=1, help="How many to list.")] = 10,
    touching: Annotated[bool, typer.Option("--touching", help="Also list strokes that touch other ink.")] = False,
    font: Annotated[
        str | None, typer.Option(help="Another font of the style's design, as tw-kai-ext-b@11510.2.")
    ] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON, with each stroke's outline.")] = False,
    html: Annotated[Path | None, typer.Option("--html", help="Also write a page with a picture of each.")] = None,
    workers: Annotated[int, typer.Option(help="How many processes measure a font on its first search.")] = 4,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned fonts are in.")] = None,
) -> None:
    """List the real strokes of one font nearest a wanted size, nearest first. Only strokes drawn as
    contours of their own and clear of all other ink are listed, unless --touching is given. The
    first search of a font measures all of it, which takes minutes; later ones take a second."""
    import json

    wish = {"width": width, "height": height, "thickness": thickness, "slope": slope}
    try:
        name = stroke_search.font_of(style, font)
        if not stroke_search.index_path(name, cache).exists():
            typer.echo(f"Measuring every stroke of {name}, once.", err=True)
        hits = stroke_search.find(
            style, kind, **wish, limit=limit, touching=touching, font=font, workers=workers, cache=cache
        )
        if html is not None:
            face = Face.pinned(name, cache)
            try:
                asked = " ".join(f"{key} {value:g}" for key, value in wish.items() if value is not None)
                html.parent.mkdir(parents=True, exist_ok=True)
                html.write_text(page(f"{kind} {asked}", hits, wish, face), encoding="utf-8")
            finally:
                face.close()
    except BrokenProcessPool as error:
        typer.echo("A process could not start: run `han-decompose fetch` and check the cache.", err=True)
        raise typer.Exit(1) from error
    except (pins.PinError, KeyError, ValueError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    rows = [
        {
            "character": hit.stroke.character,
            "selector": hit.stroke.selector,
            "contour": hit.stroke.contour,
            "width": hit.stroke.width,
            "height": hit.stroke.height,
            "thickness": hit.stroke.thickness,
            "slope": hit.stroke.slope,
            "gap": hit.stroke.gap,
            "touches": hit.stroke.touches,
            "distance": hit.distance,
        }
        for hit in hits
    ]
    if as_json:
        for row, hit in zip(rows, hits, strict=True):
            row |= {"box": hit.stroke.box, "outline": hit.outline, "path": path_of(hit.outline)}
        typer.echo(json.dumps({"font": name, "kind": kind, "wish": wish, "strokes": rows}, ensure_ascii=False))
        return
    columns = "character selector contour width height thickness slope gap touches distance".split()
    typer.echo("\t".join(columns))
    for row in rows:
        row["touches"] = "yes" if row["touches"] else "no"
        typer.echo("\t".join(str(row[column]) for column in columns))


@app.command()
def kage(
    out: Annotated[Path, typer.Argument(help="A folder to write the outline and cut files into.")],
    source: Annotated[
        list[str] | None, typer.Option(help="A description source; all three when none is given.")
    ] = None,
    workers: Annotated[int, typer.Option(help="How many processes cut at once; each holds the dump.")] = 2,
    blocks: Annotated[list[str] | None, typer.Option(help="Blocks of 256 code points to read, as `04e`.")] = None,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Write the outline files of every Han glyph of the GlyphWiki dump, and read each under the
    structures of its character from the components GlyphWiki placed to draw it. A block already
    written is left as it is, so a run that stopped goes on where it was."""
    try:
        dump = wiki.fetch_dump(cache)
        for block, counts in kage_run.run(dump, out, workers, source or kage_run.SOURCES, cache, blocks):
            typer.echo(f"{block}\t{counts.glyphs}\t{counts.readings}", err=True)
    except (pins.PinError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    total = kage_run.totals(out)
    typer.echo(f"font\tglyphwiki@{dump.date}")
    typer.echo(f"glyphs\t{total.glyphs}")
    typer.echo(f"glyphs with a candidate structure\t{total.attempted}")
    typer.echo(f"glyphs with a reading\t{total.divided}")
    typer.echo(f"readings\t{total.readings}")
    typer.echo(f"cuts\t{total.cuts}")
    for code, number in sorted(total.skipped.items()):
        typer.echo(f"skipped: {code}\t{number}")
    for reason, number in sorted(total.failed.items()):
        typer.echo(f"not drawn: {reason}\t{number}")
    typer.echo(f"names without a selector\t{total.unspelled}")


@app.command()
def strokes(
    out: Annotated[Path, typer.Argument(help="A folder to write `strokes@2.0` (and `outlines`) shards into.")],
    run: Annotated[
        Path | None, typer.Option(help="An existing run folder containing `cuts/` and `outlines/` shards.")
    ] = None,
    chars: Annotated[
        str | None, typer.Option(help="Characters to reconstruct strokes for directly from pinned fonts.")
    ] = None,
    design: Annotated[
        list[str] | None, typer.Option(help="Designs to search when `--chars` is given.")
    ] = None,
    blocks: Annotated[list[str] | None, typer.Option(help="Blocks to process when `--run` is given, as `04e`.")] = None,
    raster_size: Annotated[int, typer.Option(min=16, help="Rasterization resolution for skeleton extraction.")] = 256,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Reconstruct overlapping strokes into Schema 2.0 `strokes@2.0` shards from an existing cuts run
    (`--run`) or directly from pinned fonts (`--chars`). Requires the optional `strokes` extra."""
    if (run is None) == (chars is None):
        typer.echo("Pass exactly one of --run or --chars.", err=True)
        raise typer.Exit(1)
    if out.exists() and any(out.iterdir()):
        typer.echo(f"{out} is not empty.", err=True)
        raise typer.Exit(1)
    try:
        from .cutters import stroke_run
    except ModuleNotFoundError as error:
        typer.echo(
            f"Missing optional dependency ({error.name}); install with `uv sync --extra strokes`.",
            err=True,
        )
        raise typer.Exit(1) from error
    try:
        if run is not None:
            stats = stroke_run.run_from_cuts(run, out, blocks=blocks, raster_size=raster_size)
        else:
            assert chars is not None
            stats = stroke_run.run_chars(chars, out, design or DESIGNS, cache=cache, raster_size=raster_size)
    except (pins.PinError, ValueError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"glyphs\t{stats.glyphs}")
    typer.echo(f"cuts\t{stats.cuts}")
    typer.echo(f"strokes\t{stats.strokes}")
    typer.echo(f"skipped\t{stats.skipped}")
    typer.echo(f"shards\t{stats.shards}")


@app.command()
def release(
    out: Annotated[Path, typer.Argument(help="An empty folder to build the release in.")],
    version: Annotated[str, typer.Argument(help="The release's name, as `v1.0.0`.")],
    run: Annotated[
        list[Path], typer.Option(help="A folder of outline and cut files; the first given takes precedence.")
    ],
    dist: Annotated[
        Path | None, typer.Option(help="A folder to pack the release into, one archive per font and kind.")
    ] = None,
    commit: Annotated[str | None, typer.Option(help="The commit the runs were made from.")] = None,
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Build a data release from cutting runs: their files merged and checked, the flat tables, the
    registry, a README with every font and licence, the licence texts, a manifest and checksums.
    Nothing is published."""
    try:
        built = Release(out, version)
        built.shards(run)
        built.indexes()
        built.flat(component_rows(cache))
        manifest = built.finish(commit)
    except (pins.PinError, ValueError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    for problem in built.problems[:50]:
        typer.echo(problem, err=True)
    typer.echo(f"files\t{len(manifest['files'])}")
    for font, count in manifest["counts"].items():
        cuts = " ".join(f"{status} {number}" for status, number in count["cuts"].items())
        typer.echo(f"{font}\treadings {count['readings']}\t{cuts}\tclasses {count['classes']}")
    if built.problems:
        typer.echo(f"problems\t{len(built.problems)}", err=True)
        raise typer.Exit(1)
    if dist is not None:
        try:
            typer.echo(f"assets\t{len(pack(out, dist))}\t{dist}")
        except ValueError as error:
            typer.echo(str(error), err=True)
            raise typer.Exit(1) from error


@app.command()
def components(
    out: Annotated[Path, typer.Argument(help="A folder to write the component table into.")],
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Write the component table: each Adobe-Japan1 glyph that descriptions name, with the
    character Adobe's kanji table makes it a glyph of, and BabelStone's numbered components with
    their code points in BabelStone Han PUA."""
    try:
        rows = component_rows(cache)
    except (pins.PinError, ValueError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    out.mkdir(parents=True, exist_ok=True)
    (out / "components.tsv").write_text(tsv.write_table("components", rows), encoding="utf-8")
    typer.echo(f"components.tsv\t{len(rows)}")


@app.command("import-numbered")
def import_numbered(
    out: Annotated[Path, typer.Argument(help="An empty folder to write the files into.")],
    cache: Annotated[Path | None, typer.Option(help="The cache folder the pinned files are in.")] = None,
) -> None:
    """Take over the numbered components han-compose cut for its Sans style: each form that is
    whole contours of a host glyph becomes a reading of that host and the component's form."""
    if out.exists() and any(out.iterdir()):
        typer.echo(f"{out} is not empty.", err=True)
        raise typer.Exit(1)
    store = Store()
    found = 0
    try:
        file, registry = numbered_forms.pinned(cache)
        table = descriptions.table("babelstone", cache)
        with Chain.pinned(numbered_forms.DESIGNS, cache) as chain:
            drawings = [Drawing(face) for face in chain.faces]
            references = lifts.numbered(table, Drawing(Face.pinned(numbered.FONT, cache)))
            for outcome in numbered_forms.imports(file, table, registry, drawings, references):
                found += 1
                for glyph, record in outcome.glyphs.items():
                    store.record(*I.split_glyph_id(glyph), record)
                for row in outcome.readings:
                    store.reading(row)
                assert outcome.form is not None
                store.lifted(outcome.component, outcome.component, outcome.form, outcome.library)
            total = len(numbered_forms.forms(file, table))
    except (pins.PinError, KeyError, OSError) as error:
        typer.echo(str(error.args[0]) if isinstance(error, KeyError) else str(error), err=True)
        raise typer.Exit(1) from error
    typer.echo(f"forms imported\t{found}\tof {total} cut from a host")
    typer.echo(f"files\t{len(store.write(out))}\t{out}")


sealie_app = typer.Typer(no_args_is_help=True, help="Sealie Small Seal centerline extraction, export, and clustering.")
app.add_typer(sealie_app, name="sealie")


@sealie_app.command("build")
def sealie_build(
    sealie_repo: Annotated[Path, typer.Option(help="Path to the Sealie repository checkout.")],
    seal_sources: Annotated[Path, typer.Option(help="Path to UCD SealSources.txt.")],
    ids_table: Annotated[Path, typer.Option(help="Path to han-ids.tsv or BabelStone IDS.TXT.")],
    db: Annotated[Path, typer.Option(help="Output SQLite database path.")],
    export_dir: Annotated[Path | None, typer.Option(help="Optional Schema 2.0 export directory.")] = None,
    git_ref: Annotated[str | None, typer.Option(help="Git ref in Sealie repo (default: working tree).")] = None,
    font_id: Annotated[str, typer.Option(help="Schema 2.0 font identifier.")] = "sealie@1.4.0",
) -> None:
    """Extract recursive stroke-grain Sealie cuts into SQLite and optional Schema 2.0 shards."""
    glyph_strokes = sealie_cutter.load_sealie_svgs(sealie_repo, git_ref=git_ref)
    templates = sealie_cutter.load_sealie_templates(sealie_repo, git_ref=git_ref)
    modern, _ = sealie_cutter.load_seal_sources(seal_sources)
    ids_map = sealie_cutter.load_ids_table(ids_table)
    cuts = sealie_cutter.extract_sealie_cuts(glyph_strokes, modern, ids_map, templates_by_cp=templates)
    sealie_cutter.build_sqlite(cuts, db)
    editorial = sum(1 for c in cuts if c.tier == "editorial")
    reviewed = sum(1 for c in cuts if c.tier == "reviewed")
    derived = len(cuts) - editorial - reviewed
    typer.echo(f"glyphs\t{len(glyph_strokes)}")
    typer.echo(f"cuts\t{len(cuts)}\teditorial={editorial}\treviewed={reviewed}\tderived={derived}")
    typer.echo(f"sqlite\t{db}")
    if export_dir is not None:
        stats = sealie_cutter.export_han_decompose(export_dir, glyph_strokes, cuts, modern, font_id=font_id)
        typer.echo(
            f"exported\t{export_dir}\toutlines={stats['outline_shards']}\tcuts={stats['cut_shards']}\t"
            f"readings={stats['readings']}\tcorresponds={stats['corresponds_rows']}"
        )


@sealie_app.command("find")
def sealie_find(
    part: Annotated[str, typer.Argument(help="Component character to search.")],
    db: Annotated[Path, typer.Option(help="Path to sealie_parts.sqlite.")],
    aspect: Annotated[float | None, typer.Option(help="Target width/height aspect ratio.")] = None,
    parent: Annotated[str | None, typer.Option(help="Filter by parent character.")] = None,
    slot: Annotated[str | None, typer.Option(help="Filter by slot path (e.g. L, R, B).")] = None,
    tier: Annotated[str | None, typer.Option(help="Filter by provenance tier (editorial, reviewed, derived).")] = None,
    top: Annotated[int, typer.Option(help="Maximum rows to print.")] = 20,
) -> None:
    """Query best-fitting Sealie component cuts from SQLite."""
    rows = sealie_cutter.find_parts(db, part, aspect=aspect, parent=parent, slot=slot, tier=tier, top=top)
    for r in rows:
        typer.echo(
            f"U+{r['cp']}\t{r['modern']}\t{r['seal_component']}\t{r['slot']}\t"
            f"{r['w']}x{r['h']} (ar={r['aspect']})\tsim={r['proto_sim']}\t{r['tier']}\t{r['strokes_json']}"
        )


@sealie_app.command("cluster")
def sealie_cluster_cmd(
    part: Annotated[str, typer.Argument(help="Component character to cluster.")],
    db: Annotated[Path, typer.Option(help="Path to sealie_parts.sqlite.")],
    sealie_repo: Annotated[Path, typer.Option(help="Path to the Sealie repository checkout.")],
    max_dist: Annotated[float, typer.Option(help="Average-linkage cosine distance threshold.")] = 0.42,
    git_ref: Annotated[str | None, typer.Option(help="Git ref in Sealie repo (default: working tree).")] = None,
) -> None:
    """Cluster extracted Sealie component cuts by 512-dim HOG shape and stroke topology."""
    import json
    import sqlite3

    canon_part = sealie_cutter.CANON.get(part, part)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("SELECT * FROM cuts WHERE part = ?", (canon_part,)).fetchall()]
    con.close()
    if not rows:
        typer.echo(f"No cuts found for {canon_part}.", err=True)
        raise typer.Exit(1)
    svg_map = sealie_cutter.load_sealie_svgs(sealie_repo, git_ref=git_ref)
    items = [(str(r["cp"]), [int(i) for i in json.loads(r["strokes_json"])]) for r in rows]
    res = sealie_cluster.analyze_part_clusters(canon_part, items, svg_map, max_dist=max_dist)
    typer.echo(
        f"part={res.part}\ttotal={res.total}\tclusters={len(res.clusters)}\t"
        f"dominant_topo={res.dominant_topology} ({res.dominant_topology_count}/{res.total})"
    )
    for cl in res.clusters[:15]:
        med = rows[cl.medoid_index]
        sample = ", ".join(f"U+{rows[i]['cp']}({rows[i]['modern']})" for i in cl.member_indices[:5])
        typer.echo(
            f"C{cl.rank:02d}\t{cl.tag}\tn={cl.size}\tcoh={cl.cohesion}\t"
            f"medoid=U+{med['cp']}({med['modern']})\t{sample}"
        )
