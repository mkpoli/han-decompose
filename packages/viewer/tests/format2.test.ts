import { expect, test } from "bun:test";
import { blockOf, componentsTablePath, cutsPath, cutsTablePath, skippedTablePath } from "../src/lib/addressing.ts";
import {
  defaultSourcesV2,
  normalizeCutsFile,
  normalizeFonts,
  normalizeFormsFile,
  normalizeLibraryFile,
  normalizeManifest,
  normalizeSkippedTable,
  V2_SOURCE,
} from "../src/lib/format2.ts";
import { componentRef, componentText, isCutId, isCutIdV2, parseCutId, parseSelector } from "../src/lib/ids.ts";
import { parseTable } from "../src/lib/tsv.ts";
import { readVerdict, VERDICT_HEADER_V2, verdictHeader, verdictLine } from "../server/verdicts.ts";

test("Format 2.0 manifest, fonts (including designs[].chain order), and sources normalize cleanly", () => {
  const { manifest, format2 } = normalizeManifest({
    format: "han-decompose/manifest@2.0",
    release: "2026.12.17",
    tool: { name: "han-decompose", version: "0.0.1" },
    fonts: [],
    counts: {
      "noto-sans-cjk-jp@2.004": { readings: 12, skipped: 3, classes: 9, cuts: { accepted: 24 } },
    },
    files: [],
  });
  expect(format2).toBe(true);
  expect(manifest.counts["noto-sans-cjk-jp@2.004"]?.[V2_SOURCE]).toEqual({
    readings: 12,
    skipped: 3,
    components: 9,
    cuts: { accepted: 24 },
  });

  const baseFont = {
    name: "Noto Sans",
    version: "2.004",
    file: "Noto.ttf",
    url: "",
    sha256: "",
    upem: 1000,
    licence: "OFL-1.1",
    copyright: "Adobe",
    style: "sans" as const,
    design: "source-han-sans",
  };
  const fonts = normalizeFonts({
    format: "han-decompose/fonts@2.0",
    designs: [
      { id: "source-han-sans", chain: ["noto-sans-cjk-jp@2.004", "babelstone-han@16.0"] },
    ],
    fonts: [
      { ...baseFont, id: "babelstone-han@16.0" },
      { ...baseFont, id: "noto-sans-cjk-jp@2.004" },
    ],
  });
  expect(fonts.chains).toEqual({
    "source-han-sans": ["noto-sans-cjk-jp@2.004", "babelstone-han@16.0"],
  });
  expect(defaultSourcesV2().sources[0]?.id).toBe(V2_SOURCE);
});

test("Format 2.0 cuts shard preserves synthetic sub-piece outlines, layer, terms, and component text", () => {
  const top: [string, number[]][] = [["MLLL", [0, 50000, 10000, 50000, 10000, 80000, 0, 80000]]];
  const cuts = normalizeCutsFile(
    {
      format: "han-decompose/cuts@2.0",
      font: "noto-sans-cjk-jp@2.004",
      design: "source-han-sans",
      readings: [
        {
          glyph: "noto-sans-cjk-jp@2.004/U+53E4",
          subject: "u:53E4",
          layer: ["11111111-deal:0"],
          structure: "s.deadbeef",
          text: "⿱十口",
          tree: "⿱十口",
          method: { name: "deal", tool: "han-decompose", grain: "subpiece" },
          complete: true,
          chosen: true,
          cuts: [
            {
              id: "noto-sans-cjk-jp@2.004/U+53E4~11111111-deal:0~deadbeef-deal:0",
              sig: "12345678",
              path: [0],
              place: "top",
              class: "u:5341",
              contours: [0],
              outline: top,
              box: [0, 500, 100, 800],
              status: "accepted",
            },
          ],
        },
      ],
      skipped: [],
    },
    "OFL-1.1",
  );
  expect(cuts.source).toBe(V2_SOURCE);
  expect(cuts.terms).toEqual({ outline: "OFL-1.1", description: "", notices: [] });
  expect(cuts.readings[0]?.layer).toEqual(["11111111-deal:0"]);
  expect(cuts.readings[0]?.description).toBe("s.deadbeef");
  expect(cuts.readings[0]?.ids).toBe("⿱十口");
  expect(cuts.readings[0]?.cuts[0]?.component).toBe("u:5341");
  expect(cuts.readings[0]?.cuts[0]?.text).toBe("十");
  expect(cuts.readings[0]?.cuts[0]?.outline).toEqual(top);
  expect(cuts.readings[0]?.cuts[0]?.licence.outline).toBe("OFL-1.1");
});

test("Format 2.0 forms and library flatten the style level cleanly", () => {
  const forms = normalizeFormsFile({
    format: "han-decompose/forms@2.0",
    design: "source-han-sans",
    forms: {
      "u:793A": {
        "u:793B": { cut: "f@1/U+793E~aaaa0000-deal:0", sig: "11111111", basis: "agree", hosts: 40 },
        "u:793A": { cut: "f@1/U+793A~bbbb0000-deal:0", sig: "22222222", basis: "reference", hosts: 10 },
      },
      "u:5341": {
        "u:5341-alt": { cut: "f@1/U+53E4~cccc0000-deal:0", sig: "33333333", basis: "kage", hosts: 5 },
      },
    },
  });
  expect(forms.chain).toBe("source-han-sans");
  expect(forms.forms["u:793A"]?.cut).toBe("f@1/U+793A~bbbb0000-deal:0");
  expect(forms.forms["u:5341"]?.basis).toBe("kage");
  expect(Object.keys(forms.styles?.["u:793A"] ?? {}).sort()).toEqual(["u:793A", "u:793B"]);

  const library = normalizeLibraryFile({
    format: "han-decompose/library@2.0",
    design: "source-han-sans",
    library: {
      "u:793A": {
        "u:793B": { left: ["f@1/U+793E~aaaa0000-deal:0"] },
        "u:793A": { left: ["f@1/U+793E~aaaa0000-deal:0", "f@1/U+795E~dddd0000-deal:0"], bottom: ["f@1/U+796D~eeee0000-deal:1"] },
      },
    },
  });
  expect(library.chain).toBe("source-han-sans");
  expect(library.library["u:793A"]).toEqual({
    left: ["f@1/U+793E~aaaa0000-deal:0", "f@1/U+795E~dddd0000-deal:0"],
    bottom: ["f@1/U+796D~eeee0000-deal:1"],
  });
  expect(Object.keys(library.byStyle?.["u:793A"] ?? {}).sort()).toEqual(["u:793A", "u:793B"]);
});

test("Format 2.0 cut IDs, named GlyphWiki selectors, component text, and shard paths work cleanly", () => {
  const v2Id = "noto-sans-cjk-jp@2.004/U+53E4~deadbeef-deal:0";
  expect(isCutId(v2Id)).toBe(true);
  expect(isCutIdV2(v2Id)).toBe(true);
  expect(parseCutId(v2Id)).toEqual({
    font: "noto-sans-cjk-jp@2.004",
    selector: "U+53E4",
    description: "s.deadbeef",
    source: "all",
    path: "0",
  });

  const namedId = "glyphwiki@20261115/name.u793e-j~0a1c0fdb-kage:0";
  expect(parseSelector("name.u793e-j")).toEqual({ cp: null, vs: null, gid: null, name: "u793e-j" });
  expect(blockOf("name.u793e-j")).toBe("079");
  expect(blockOf("name.cdp-8bf9")).toBe("name");
  expect(isCutId(namedId)).toBe(true);
  expect(isCutIdV2(namedId)).toBe(true);

  expect(componentText("bsp:42")).toBe("{42}");
  expect(componentText("x:X-00777")).toBe("&X-00777;");
  expect(componentText("seal:s001")).toBe("&seal:s001;");
  expect(componentText("ucv:12a.1")).toBe("ucv:12a.1");
  expect(componentRef("bsp:42")).toBe("bsp:42");

  expect(cutsPath("noto-sans-cjk-jp@2.004", "all", "053")).toBe("cuts/noto-sans-cjk-jp@2.004/053.json.gz");
  expect(cutsTablePath("all")).toBe("cuts.tsv.gz");
  expect(skippedTablePath("all")).toBe("skipped.tsv.gz");
  expect(componentsTablePath("all")).toBe("components.tsv");
});

test("Format 2.0 skipped table and verdicts serialize and normalize cleanly", () => {
  const raw = parseTable(
    "# format=han-decompose/skipped-tsv@2.0\n" +
      "font\tglyph\tchar\tlayer\tstructure\ttext\treason_code\treason\n" +
      "noto-sans-cjk-jp@2.004\tU+53E4\t古\t\ts.deadbeef\t⿱十口\tfused\tfused glyph\n",
  );
  const norm = normalizeSkippedTable(raw);
  expect(norm.rows[0]?.ids).toBe("⿱十口");
  expect(norm.rows[0]?.description).toBe("s.deadbeef");
  expect(norm.rows[0]?.source).toBe(V2_SOURCE);

  const v2Verdict = {
    cut_id: "noto-sans-cjk-jp@2.004/U+53E4~deadbeef-deal:0",
    sig: "12345678",
    verdict: "right" as const,
    style: "u:5341",
    note: "clean",
    release: "2026.12.17",
  };
  const parsed = readVerdict(v2Verdict);
  expect(parsed).toEqual({ ok: true, value: v2Verdict });
  expect(verdictHeader(true)).toBe(VERDICT_HEADER_V2);
  expect(
    verdictLine({ ...v2Verdict, reviewer: "mkpoli", at: "2026-12-17T00:00:00Z" }, true),
  ).toBe(`${v2Verdict.cut_id}\t12345678\tright\tu:5341\tclean\tmkpoli\t2026-12-17T00:00:00Z\t2026.12.17\n`);
});
