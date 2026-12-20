import { describe, expect, test } from "bun:test";
import { search } from "../src/lib/search.ts";
import { buildStandaloneSvg } from "../src/lib/svg.ts";

describe("viewer search upgrades", () => {
  const ctx = {
    fonts: [{ id: "plangothic-p1@2.9.5795", name: "Plangothic P1" }] as never[],
    components: new Set(["u:660E", "u:65E5", "bs:42", "chise:CDP-8958"]),
  };

  test("bare hex codepoint resolves to char and known component", () => {
    const hits = search("660e", ctx);
    expect(hits[0]).toEqual({ kind: "char", id: "U+660E", text: "明" });
    expect(hits[1]).toEqual({ kind: "component", ref: "u:660E", text: "明" });
  });

  test("multi-character and IDS paste returns each distinct character", () => {
    const hits = search("⿰日月", ctx);
    const ids = hits.filter((h) => h.kind === "char").map((h) => h.id);
    expect(ids).toEqual(["U+65E5", "U+6708"]);
    expect(hits.some((h) => h.kind === "component" && h.ref === "u:65E5")).toBe(true);
  });

  test("substring search matches component refs", () => {
    const hits = search("cdp-8958", ctx);
    expect(hits.some((h) => h.kind === "component" && h.ref === "chise:CDP-8958")).toBe(true);
  });
});

describe("standalone SVG export", () => {
  test("serializes cropped cut SVG with box viewBox", () => {
    const svg = buildStandaloneSvg({
      glyph: { contours: [["MLLL", [0, 0, 10000, 0, 10000, 10000, 0, 10000]]], pieces: [[0]], box: [0, 0, 100, 100], advance: 1000 },
      contours: [0],
      box: [0, 0, 100, 100],
      crop: true,
    });
    expect(svg).toContain('xmlns="http://www.w3.org/2000/svg"');
    expect(svg).toContain('viewBox="-40 -140 180 180"');
    expect(svg).toContain('fill="currentColor"');
  });
});
