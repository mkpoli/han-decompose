import { describe, expect, test } from "bun:test";
import type { FormsFile, LibraryFile } from "../src/lib/format1";
import { buildComponentIndex, hostsOfComponent } from "../src/lib/components.ts";

describe("component frequency index and host character list", () => {
  const formsFile: FormsFile = {
    format: "han-decompose/forms@1.0",
    chain: "sans",
    forms: {
      "bs:1": { cut: "plangothic-p1@2.9.5795/U+31AC3~babelstone.aaaa~1", sig: "11111111", basis: "agree", hosts: 6 },
      "bs:99": { cut: "plangothic-p1@2.9.5795/U+2D4FD~babelstone.bbbb~0", sig: "22222222", basis: "imported", hosts: 1 },
    },
  };

  const libraryFile: LibraryFile = {
    format: "han-decompose/library@1.0",
    chain: "sans",
    library: {
      "u:53E3": {
        L: [
          "noto-sans-cjk-jp@2.004/U+5403~babelstone.1111~0",
          "noto-sans-cjk-jp@2.004/U+5403~chise.2222~0",
          "noto-sans-cjk-jp@2.004/U+5404~babelstone.3333~0",
        ],
        R: ["noto-sans-cjk-jp@2.004/U+548C~babelstone.4444~1"],
      },
      "bs:1": {
        B: ["plangothic-p1@2.9.5795/U+31AC3~babelstone.aaaa~1", "plangothic-p1@2.9.5795/U+31AC4~babelstone.cccc~1"],
      },
    },
  };

  test("buildComponentIndex merges normal characters and custom parts, ranked by distinct host frequency", () => {
    const index = buildComponentIndex(formsFile, libraryFile);
    expect(index.map(([ref, freq]) => [ref, freq])).toEqual([
      ["u:53E3", 3],
      ["bs:1", 2],
      ["bs:99", 1],
    ]);
    expect(index[0]![2]).toBe("noto-sans-cjk-jp@2.004/U+5403~babelstone.1111~0");
    expect(index[1]![3]).toBe("agree");
  });

  test("hostsOfComponent deduplicates characters across sources and aggregates places", () => {
    const hosts = hostsOfComponent(libraryFile, "u:53E3");
    expect(hosts.map((h) => ({ selector: h.selector, places: h.places, cuts: h.cuts }))).toEqual([
      { selector: "U+5403", places: ["L"], cuts: 2 },
      { selector: "U+5404", places: ["L"], cuts: 1 },
      { selector: "U+548C", places: ["R"], cuts: 1 },
    ]);
  });
});
