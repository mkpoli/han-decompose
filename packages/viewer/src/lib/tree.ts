/** Hierarchical IDS tree for a reading: recursive expand/collapse and dynamic frontier colouring. */
import type { Box, Contour, Cut, Reading } from "./format1";
import { componentRef, componentText } from "./ids.ts";
import { byPath, isRefused, nodeColour, pathKey, type Paint } from "./reading.ts";

export interface TreeNode {
  id: string;
  path: number[];
  component: string;
  text: string;
  place?: string | undefined;
  cut: Cut | null;
  contours: number[];
  outline?: Contour[] | undefined;
  box?: Box | undefined;
  refused: boolean;
  children: TreeNode[];
  /** Source hint when children were refined from another reading on the same glyph. */
  refinedFrom?: string | undefined;
}

export interface VisibleRow {
  node: TreeNode;
  depth: number;
  expandable: boolean;
  expanded: boolean;
  /** Frontier colour when this node is currently painted; null when expanded (its children paint instead). */
  colour: string | null;
}

interface IdsAst {
  text: string;
  children: IdsAst[];
}

function arityOf(token: string): number {
  if (token === "⿲" || token === "⿳") return 3;
  if (token === "⿾" || token === "⿿" || token === "〾") return 1;
  if (token.length === 1) {
    const cp = token.codePointAt(0)!;
    if ((cp >= 0x2ff0 && cp <= 0x2fff) || cp === 0x31ef) return 2;
  }
  return 0;
}

function isVariation(cp: number): boolean {
  return (cp >= 0xfe00 && cp <= 0xfe0f) || (cp >= 0xe0100 && cp <= 0xe01ef);
}

/** Tokenize an IDS expression, stripping trailing source tags/notes like `(.,J)` or `[...]`. */
function tokenizeIds(raw: string): string[] {
  const cleaned = raw.replace(/\[[^\]]*\]/g, "").replace(/(?<!#)\([.,0-9A-Za-z]*\)$/g, "").trim();
  const out: string[] = [];
  let at = 0;
  while (at < cleaned.length) {
    const ch = cleaned[at]!;
    if (ch === "{" || ch === "&") {
      const end = cleaned.indexOf(ch === "{" ? "}" : ";", at);
      if (end < 0) return [];
      out.push(cleaned.slice(at, end + 1));
      at = end + 1;
    } else if (ch === "#" && cleaned[at + 1] === "(") {
      let depth = 0;
      let end = at + 1;
      while (end < cleaned.length) {
        if (cleaned[end] === "(") depth++;
        else if (cleaned[end] === ")") depth--;
        end++;
        if (depth === 0) break;
      }
      if (depth !== 0) return [];
      out.push(cleaned.slice(at, end));
      at = end;
    } else {
      const cp = cleaned.codePointAt(at)!;
      const step = cp > 0xffff ? 2 : 1;
      if (isVariation(cp)) {
        if (out.length) out[out.length - 1] += cleaned.slice(at, at + step);
      } else if (!/\s/.test(ch)) {
        out.push(cleaned.slice(at, at + step));
      }
      at += step;
    }
  }
  return out;
}

/** Parse an IDS expression into a map of `pathKey -> IdsAst`. */
export function parseIdsTree(expr: string): Map<string, IdsAst> {
  const tokens = tokenizeIds(expr);
  const byKey = new Map<string, IdsAst>();
  if (!tokens.length) return byKey;
  let at = 0;
  function read(path: number[]): IdsAst | null {
    const tok = tokens[at++];
    if (!tok) return null;
    const arity = arityOf(tok);
    if (arity === 0) {
      const node: IdsAst = { text: tok, children: [] };
      byKey.set(pathKey(path), node);
      return node;
    }
    const children: IdsAst[] = [];
    for (let i = 0; i < arity; i++) {
      const child = read([...path, i]);
      if (!child) return null;
      children.push(child);
    }
    const node: IdsAst = { text: tok + children.map((c) => c.text).join(""), children };
    byKey.set(pathKey(path), node);
    return node;
  }
  read([]);
  return byKey;
}

function unionContours(nodes: TreeNode[]): number[] {
  const set = new Set<number>();
  for (const n of nodes) for (const idx of n.contours) set.add(idx);
  return [...set].sort((a, b) => a - b);
}

function unionBox(nodes: TreeNode[]): Box | undefined {
  let x0 = Infinity;
  let y0 = Infinity;
  let x1 = -Infinity;
  let y1 = -Infinity;
  let any = false;
  for (const n of nodes) {
    if (!n.box) continue;
    any = true;
    x0 = Math.min(x0, n.box[0]);
    y0 = Math.min(y0, n.box[1]);
    x1 = Math.max(x1, n.box[2]);
    y1 = Math.max(y1, n.box[3]);
  }
  return any ? [x0, y0, x1, y1] : undefined;
}

function buildOwnTree(reading: Reading): TreeNode[] {
  const ordered = byPath(reading.cuts);
  if (!ordered.length) return [];

  const astByPath = parseIdsTree(reading.tree || reading.ids);
  const openedByPath = new Map((reading.opened ?? []).map((o) => [pathKey(o.path), o]));
  const cutByPath = new Map(ordered.map((c) => [pathKey(c.path), c]));

  // Ensure every non-empty prefix of every cut path exists.
  const allPaths = new Map<string, number[]>();
  for (const cut of ordered) {
    if (cut.path.length === 0) {
      allPaths.set("", []);
      continue;
    }
    for (let len = 1; len <= cut.path.length; len++) {
      const p = cut.path.slice(0, len);
      allPaths.set(pathKey(p), p);
    }
  }

  const nodeMap = new Map<string, TreeNode>();
  const sortedPaths = [...allPaths.values()].sort((a, b) => a.length - b.length || pathKey(a).localeCompare(pathKey(b)));

  for (const path of sortedPaths) {
    const key = pathKey(path);
    const cut = cutByPath.get(key) ?? null;
    const opened = openedByPath.get(key);
    const ast = astByPath.get(key);
    const component = cut?.component ?? opened?.component ?? (ast ? componentRef(ast.text) ?? `ids:${ast.text}` : `ids:${key}`);
    const text = cut ? cut.text || componentText(cut.component) : opened ? componentText(opened.component) : (ast?.text ?? componentText(component));

    nodeMap.set(key, {
      id: cut?.id ?? `group:${reading.description}:${key}`,
      path,
      component,
      text,
      place: cut?.place,
      cut,
      contours: cut ? [...cut.contours].sort((a, b) => a - b) : [],
      outline: cut?.outline,
      box: cut?.box,
      refused: cut ? isRefused(cut) : false,
      children: [],
    });
  }

  const roots: TreeNode[] = [];
  for (const path of sortedPaths) {
    const node = nodeMap.get(pathKey(path))!;
    if (path.length <= 1) {
      roots.push(node);
    } else {
      const parent = nodeMap.get(pathKey(path.slice(0, -1)));
      if (parent) parent.children.push(node);
      else roots.push(node);
    }
  }

  // Sort children by last path index and fill synthesized contours/boxes bottom-up.
  function finalize(list: TreeNode[]): void {
    list.sort((a, b) => (a.path[a.path.length - 1] ?? 0) - (b.path[b.path.length - 1] ?? 0));
    for (const node of list) {
      if (node.children.length) {
        finalize(node.children);
        if (!node.contours.length) node.contours = unionContours(node.children);
        if (!node.outline && node.children.every((c) => c.outline && c.outline.length > 0)) {
          node.outline = node.children.flatMap((c) => c.outline ?? []);
        }
        if (!node.box) node.box = unionBox(node.children);
        if (!node.cut) node.refused = node.children.every((c) => c.refused);
      }
    }
  }
  finalize(roots);
  return roots;
}

function contourKey(contours: readonly number[]): string {
  return contours.join(",");
}

function cloneWithPrefix(node: TreeNode, prefix: string, depthOffset: number, refinedFrom?: string): TreeNode {
  return {
    ...node,
    id: `${prefix}>${node.id}`,
    path: [...Array<number>(depthOffset).fill(0), ...node.path],
    refinedFrom: node.refinedFrom ?? refinedFrom,
    children: node.children.map((c) => cloneWithPrefix(c, prefix, depthOffset, refinedFrom)),
  };
}

/** Find a subset of nodes in `candidates` whose disjoint contours union exactly to `target`. */
function findExactPartition(target: readonly number[], candidates: TreeNode[]): TreeNode[] | null {
  if (target.length < 2) return null;
  const targetSet = new Set(target);
  const fitting = candidates.filter((c) => c.contours.length > 0 && c.contours.length < target.length && c.contours.every((i) => targetSet.has(i)));
  if (fitting.length < 2) return null;

  const picked: TreeNode[] = [];
  const covered = new Set<number>();
  for (const cand of fitting) {
    if (cand.contours.some((i) => covered.has(i))) continue;
    picked.push(cand);
    for (const i of cand.contours) covered.add(i);
  }
  return picked.length >= 2 && covered.size === target.length ? picked : null;
}

/** Build the full hierarchical tree for a reading, optionally refining leaf cuts from sibling readings of the same glyph. */
export function buildReadingTree(reading: Reading, siblingReadings: readonly Reading[] = []): TreeNode[] {
  const roots = buildOwnTree(reading);
  if (!siblingReadings.length) return roots;

  const siblingTrees = siblingReadings
    .filter((other) => other !== reading && other.glyph === reading.glyph && other.cuts.length > 0)
    .map((other) => ({ reading: other, roots: buildOwnTree(other) }))
    .filter((entry) => entry.roots.length > 0);

  if (!siblingTrees.length) return roots;

  function refine(nodes: TreeNode[], seenKeys: Set<string>): void {
    for (const node of nodes) {
      const ck = contourKey(node.contours);
      if (node.children.length > 0) {
        const nextSeen = new Set(seenKeys);
        nextSeen.add(ck);
        refine(node.children, nextSeen);
        continue;
      }
      if (seenKeys.has(ck)) continue;
      for (const sib of siblingTrees) {
        // 1. Format 2.0 layered reading explicitly refining this exact cut (works even on single-contour sub-piece cuts)
        const layerId = sib.reading.layer?.length ? `${sib.reading.glyph}~${sib.reading.layer.join("~")}` : null;
        if (layerId !== null && node.cut?.id === layerId) {
          node.children = sib.roots.map((c) => cloneWithPrefix(c, node.id, node.path.length, sib.reading.ids));
          const nextSeen = new Set(seenKeys);
          nextSeen.add(ck);
          refine(node.children, nextSeen);
          break;
        }
        // 2. Same-glyph sibling reading that partitions this leaf's exact contours into >= 2 sub-components
        if (node.contours.length < 2) continue;
        const part = findExactPartition(node.contours, sib.roots);
        if (part) {
          node.children = part.map((c) => cloneWithPrefix(c, node.id, node.path.length, sib.reading.ids));
          const nextSeen = new Set(seenKeys);
          nextSeen.add(ck);
          refine(node.children, nextSeen);
          break;
        }
      }
    }
  }

  refine(roots, new Set());
  return roots;
}

/** Nodes currently on the visible frontier (collapsed parents + visible leaves). */
export function visibleFrontier(roots: readonly TreeNode[], expanded: ReadonlySet<string>): TreeNode[] {
  const out: TreeNode[] = [];
  function walk(nodes: readonly TreeNode[]): void {
    for (const node of nodes) {
      if (node.children.length > 0 && expanded.has(node.id)) walk(node.children);
      else out.push(node);
    }
  }
  walk(roots);
  return out;
}

/** Paints for `GlyphSvg` based on the current expand/collapse frontier, preserving parent residual contours. */
export function treePaints(roots: readonly TreeNode[], expanded: ReadonlySet<string>): Paint[] {
  const frontier = visibleFrontier(roots, expanded);
  const paints: Paint[] = frontier
    .map((node, i): Paint => ({
      id: node.id,
      contours: node.contours,
      outline: node.outline,
      refused: node.refused,
      colour: nodeColour(i),
    }))
    .filter((p) => (p.outline && p.outline.length > 0) || p.contours.length > 0);

  // Preserve parent-owned residual contours when an expanded parent holds contours not covered by its children.
  let colourIdx = frontier.length;
  function addResiduals(nodes: readonly TreeNode[]): void {
    for (const node of nodes) {
      if (node.children.length > 0 && expanded.has(node.id)) {
        const covered = new Set<number>();
        for (const child of node.children) for (const idx of child.contours) covered.add(idx);
        const residual = node.contours.filter((idx) => !covered.has(idx));
        if (residual.length > 0) {
          paints.push({
            id: node.id,
            contours: residual,
            refused: node.refused,
            colour: nodeColour(colourIdx++),
          });
        }
        addResiduals(node.children);
      }
    }
  }
  addResiduals(roots);
  return paints;
}

/** Flat display rows for the interactive tree list, with frontier colours matching `treePaints`. */
export function flattenVisible(roots: readonly TreeNode[], expanded: ReadonlySet<string>): VisibleRow[] {
  const frontier = visibleFrontier(roots, expanded);
  const colourById = new Map(frontier.map((node, i) => [node.id, nodeColour(i)]));
  const out: VisibleRow[] = [];
  function walk(nodes: readonly TreeNode[], depth: number): void {
    for (const node of nodes) {
      const expandable = node.children.length > 0;
      const isExpanded = expandable && expanded.has(node.id);
      out.push({
        node,
        depth,
        expandable,
        expanded: isExpanded,
        colour: colourById.get(node.id) ?? null,
      });
      if (isExpanded) walk(node.children, depth + 1);
    }
  }
  walk(roots, 1);
  return out;
}

/** All expandable node IDs in the tree (for Expand all / Collapse all). */
export function allExpandableIds(roots: readonly TreeNode[]): string[] {
  const out: string[] = [];
  function walk(nodes: readonly TreeNode[]): void {
    for (const node of nodes) {
      if (node.children.length > 0) {
        out.push(node.id);
        walk(node.children);
      }
    }
  }
  walk(roots);
  return out;
}
