import { describe, expect, test } from "bun:test";
import type { Cut, Reading } from "../src/lib/format1";
import { allExpandableIds, buildReadingTree, flattenVisible, parseIdsTree, treePaints, visibleFrontier } from "../src/lib/tree.ts";

function makeCut(id: string, path: number[], component: string, contours: number[], status: Cut["status"] = "accepted"): Cut {
  return {
    id,
    sig: "00000000",
    path,
    place: "",
    component,
    text: "",
    contours,
    box: [0, 0, 100, 100],
    status,
    licence: { outline: "OFL-1.1", description: "CC-BY" },
  };
}

function makeReading(glyph: string, description: string, ids: string, tree: string, cuts: Cut[], opened?: Reading["opened"]): Reading {
  return {
    glyph,
    subject: "u:2A509",
    description,
    ids,
    tree,
    opened,
    method: { name: "deal" },
    complete: true,
    cuts,
  };
}

describe("IDS tree hierarchy and recursive refinement", () => {
  test("parses nested IDS expressions including {N} and &CDP-...; tokens", () => {
    const ast = parseIdsTree("⿳亠⿲刀丫𱍸鼎");
    expect(ast.get("0")?.text).toBe("亠");
    expect(ast.get("1")?.text).toBe("⿲刀丫𱍸");
    expect(ast.get("1.0")?.text).toBe("刀");
    expect(ast.get("1.1")?.text).toBe("丫");
    expect(ast.get("1.2")?.text).toBe("𱍸");
    expect(ast.get("2")?.text).toBe("鼎");
  });

  test("collapses nested reading to level 1 and redraws finer colours on expand", () => {
    const r = makeReading(
      "jigmo2@20250912/U+2A504",
      "babelstone.aaaa",
      "⿱土鼎",
      "⿱土⿶𤕰目",
      [
        makeCut("c0", [0], "u:571F", [0]),
        makeCut("c10", [1, 0], "u:24570", [1, 2]),
        makeCut("c11", [1, 1], "u:76EE", [3, 4, 5]),
      ],
      [{ path: [1], component: "u:9F0E", description: "babelstone.bbbb", ids: "⿶𤕰目" }],
    );

    const roots = buildReadingTree(r);
    expect(roots.map((n) => n.text)).toEqual(["土", "鼎"]);
    expect(roots[1]!.contours).toEqual([1, 2, 3, 4, 5]);
    expect(roots[1]!.children.map((c) => c.component)).toEqual(["u:24570", "u:76EE"]);

    // Collapsed: 2 coarse frontier paints
    const collapsedPaints = treePaints(roots, new Set());
    expect(collapsedPaints.length).toBe(2);
    expect(collapsedPaints[1]!.contours).toEqual([1, 2, 3, 4, 5]);

    // Expanded: 3 detailed frontier paints with distinct colours
    const expanded = new Set([roots[1]!.id]);
    const expandedPaints = treePaints(roots, expanded);
    expect(expandedPaints.length).toBe(3);
    expect(expandedPaints.map((p) => p.contours)).toEqual([[0], [1, 2], [3, 4, 5]]);
    expect(new Set(expandedPaints.map((p) => p.colour)).size).toBe(3);
  });

  test("refines U+2A509 (⿱{26}鼎) recursively across sibling readings to level 2 and level 3", () => {
    const babelstone = makeReading("plangothic-p1@2.9.5795/U+2A509", "babelstone.1111", "⿱{26}鼎", "⿱{26}鼎", [
      makeCut("b0", [0], "bs:26", [0, 2, 7, 9]),
      makeCut("b1", [1], "u:9F0E", [1, 3, 4, 5, 6, 8]),
    ]);
    const zitools = makeReading("plangothic-p1@2.9.5795/U+2A509", "zi-tools.2222", "⿳亠⿲刀丫𱍸鼎", "⿳亠⿲刀丫𱍸鼎", [
      makeCut("z0", [0], "u:4EA0", [7]),
      makeCut("z10", [1, 0], "u:5200", [2]),
      makeCut("z11", [1, 1], "u:4E2B", [0]),
      makeCut("z12", [1, 2], "u:31378", [9]),
      makeCut("z2", [2], "u:9F0E", [1, 3, 4, 5, 6, 8]),
    ]);

    const roots = buildReadingTree(babelstone, [babelstone, zitools]);
    // Level 1: {26} + 鼎 (2 frontier paints)
    expect(roots.map((n) => n.text)).toEqual(["{26}", "鼎"]);
    expect(treePaints(roots, new Set()).length).toBe(2);

    // Level 2: expand {26} -> 亠 + ⿲刀丫𱍸 (+ 鼎 = 3 frontier paints)
    const exp1 = new Set([roots[0]!.id]);
    const f2 = visibleFrontier(roots, exp1);
    expect(f2.map((n) => n.text)).toEqual(["亠", "⿲刀丫𱍸", "鼎"]);
    expect(treePaints(roots, exp1).length).toBe(3);

    // Level 3: expand ⿲刀丫𱍸 -> 刀 + 丫 + 𱍸 (+ 亠 + 鼎 = 5 frontier paints)
    const midGroup = roots[0]!.children[1]!;
    const exp2 = new Set([roots[0]!.id, midGroup.id]);
    const f3 = visibleFrontier(roots, exp2);
    expect(f3.map((n) => n.text)).toEqual(["亠", "刀", "丫", "𱍸", "鼎"]);
    expect(treePaints(roots, exp2).length).toBe(5);
    expect(allExpandableIds(roots).length).toBe(2);
    expect(flattenVisible(roots, exp2).map((r) => r.depth)).toEqual([1, 2, 2, 3, 3, 3, 1]);
  });
});
