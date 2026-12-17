import { expect, test } from "bun:test";
import { cutsPath, cutsTablePath, skippedTablePath, componentsTablePath } from "../src/lib/addressing.ts";
import { defaultSourcesV2, normalizeCutsFile, normalizeFonts, normalizeManifest, V2_SOURCE } from "../src/lib/format2.ts";
import { isCutId, parseCutId } from "../src/lib/ids.ts";

test("Format 2.0 manifest, fonts, and sources normalize cleanly for the viewer", () => {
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

  const fonts = normalizeFonts({
    format: "han-decompose/fonts@2.0",
    fonts: [
      {
        id: "noto-sans-cjk-jp@2.004",
        name: "Noto Sans",
        version: "2.004",
        file: "Noto.ttf",
        url: "",
        sha256: "",
        upem: 1000,
        licence: "OFL-1.1",
        copyright: "Adobe",
        style: "sans",
        design: "source-han-sans",
      },
    ],
  });
  expect(fonts.chains).toEqual({ "source-han-sans": ["noto-sans-cjk-jp@2.004"] });
  expect(defaultSourcesV2().sources[0]?.id).toBe(V2_SOURCE);
});

test("Format 2.0 cuts shard preserves synthetic sub-piece outlines and normalizes fields", () => {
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
          layer: [],
          structure: "s.deadbeef",
          text: "⿱十口",
          tree: "⿱十口",
          method: { name: "deal", tool: "han-decompose", grain: "subpiece" },
          complete: true,
          chosen: true,
          cuts: [
            {
              id: "noto-sans-cjk-jp@2.004/U+53E4~deadbeef-deal:0",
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
  expect(cuts.readings[0]?.description).toBe("s.deadbeef");
  expect(cuts.readings[0]?.ids).toBe("⿱十口");
  expect(cuts.readings[0]?.cuts[0]?.component).toBe("u:5341");
  expect(cuts.readings[0]?.cuts[0]?.text).toBe("十");
  expect(cuts.readings[0]?.cuts[0]?.outline).toEqual(top);
  expect(cuts.readings[0]?.cuts[0]?.licence.outline).toBe("OFL-1.1");
});

test("Format 2.0 cut IDs and shard paths parse and address cleanly alongside Format 1.0", () => {
  const v2Id = "noto-sans-cjk-jp@2.004/U+53E4~deadbeef-deal:0";
  expect(isCutId(v2Id)).toBe(true);
  expect(parseCutId(v2Id)).toEqual({
    font: "noto-sans-cjk-jp@2.004",
    selector: "U+53E4",
    description: "s.deadbeef",
    source: "all",
    path: "0",
  });
  expect(cutsPath("noto-sans-cjk-jp@2.004", "all", "053")).toBe("cuts/noto-sans-cjk-jp@2.004/053.json.gz");
  expect(cutsTablePath("all")).toBe("cuts.tsv.gz");
  expect(skippedTablePath("all")).toBe("skipped.tsv.gz");
  expect(componentsTablePath("all")).toBe("components.tsv");
});
