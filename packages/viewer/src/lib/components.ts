/** What a release says about components: relations, frequency index, host characters, and reference glyphs. */
import type { FormEntry, FormsFile, LibraryFile } from "./format1";
import { chainFonts, componentIndexFile, componentsTable, drawn, forms, glyph, library, type Drawn, type Release } from "./data.ts";
import { componentText, parseCutId, parseSelector, refSelector } from "./ids.ts";

export interface Relation {
  component: string;
  kind: string;
  text: string;
  relation: string;
  target: string;
  basis: string;
  tier: string;
  source: string;
}

const relationIndexes = new Map<Release, Promise<Map<string, Relation[]>>>();

/** Every relation, filed under both of its components. */
export function relationIndex(rel: Release): Promise<Map<string, Relation[]>> {
  let held = relationIndexes.get(rel);
  if (!held) {
    held = (async () => {
      const index = new Map<string, Relation[]>();
      const tables = await Promise.all(rel.sources.sources.map((s) => componentsTable(s.id)));
      for (const t of tables) {
        for (const row of (t?.rows ?? []) as unknown as Relation[]) {
          if (!row.relation) continue;
          for (const key of new Set([row.component, row.target])) index.set(key, [...(index.get(key) ?? []), row]);
        }
      }
      return index;
    })();
    relationIndexes.set(rel, held);
  }
  return held;
}

const known = new Map<Release, Promise<Set<string>>>();

/** The references of the components in any chain (fast: reads prebuilt index or `forms/*.json.gz`). */
export function knownComponents(rel: Release): Promise<Set<string>> {
  let held = known.get(rel);
  if (!held) {
    held = (async () => {
      const chains = chainFonts(rel).map(({ chain }) => chain);
      const indexed = await Promise.all(chains.map((chain) => componentIndexFile(chain)));
      const set = new Set<string>();
      let anyIndex = false;
      for (const rows of indexed) {
        if (!rows) continue;
        anyIndex = true;
        for (const [ref] of rows) set.add(ref);
      }
      if (anyIndex) return set;
      const files = await Promise.all(chains.map((chain) => forms(chain)));
      for (const f of files) {
        for (const ref of Object.keys(f?.forms ?? {})) set.add(ref);
      }
      return set;
    })();
    known.set(rel, held);
  }
  return held;
}

export type ComponentKind = "u" | "bs" | "chise" | "ids" | "zi" | "other";

export interface ComponentCard {
  ref: string;
  text: string;
  kind: ComponentKind;
  /** Distinct host characters containing this component in this chain. */
  freq: number;
  /** Representative cut ID (chosen form cut if present, otherwise first library cut). */
  sampleCut: string;
  /** Chosen form basis when the component has a form entry; empty string otherwise. */
  basis: FormEntry["basis"] | "";
}

export type ComponentIndexTuple = readonly [ref: string, freq: number, sampleCut: string, basis: string];

export function componentKind(ref: string): ComponentKind {
  if (ref.startsWith("u:")) return "u";
  if (ref.startsWith("bs:") || ref.startsWith("bsp:")) return "bs";
  if (ref.startsWith("chise:")) return "chise";
  if (ref.startsWith("ids:")) return "ids";
  if (ref.startsWith("zi:")) return "zi";
  return "other";
}

/** Build a compact, frequency-ranked component index from `forms` and `library` files. */
export function buildComponentIndex(formsFile: FormsFile | null, libraryFile: LibraryFile | null): ComponentIndexTuple[] {
  const byRef = new Map<string, { freq: number; sampleCut: string; basis: string }>();

  for (const [ref, byPlace] of Object.entries(libraryFile?.library ?? {})) {
    const hosts = new Set<string>();
    let firstCut = "";
    for (const ids of Object.values(byPlace)) {
      for (const id of ids) {
        if (!firstCut) firstCut = id;
        const parsed = parseCutId(id);
        if (parsed) hosts.add(parsed.selector);
      }
    }
    byRef.set(ref, { freq: hosts.size, sampleCut: firstCut, basis: "" });
  }

  for (const [ref, form] of Object.entries(formsFile?.forms ?? {})) {
    const existing = byRef.get(ref);
    if (existing) {
      existing.sampleCut = form.cut || existing.sampleCut;
      existing.basis = form.basis;
      if (existing.freq === 0 && form.hosts) existing.freq = form.hosts;
    } else {
      byRef.set(ref, { freq: form.hosts ?? 0, sampleCut: form.cut, basis: form.basis });
    }
  }

  return [...byRef.entries()]
    .map(([ref, info]): ComponentIndexTuple => [ref, info.freq, info.sampleCut, info.basis])
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

const chainCardCache = new Map<string, Promise<ComponentCard[]>>();

/** All components (normal characters + unencoded parts) of a chain, ranked by host-character frequency. */
export function chainComponents(chain: string): Promise<ComponentCard[]> {
  let held = chainCardCache.get(chain);
  if (!held) {
    held = (async () => {
      const prebuilt = await componentIndexFile(chain);
      const tuples = prebuilt ?? buildComponentIndex(await forms(chain), await library(chain));
      return tuples.map(([ref, freq, sampleCut, basis]) => ({
        ref,
        text: componentText(ref),
        kind: componentKind(ref),
        freq,
        sampleCut,
        basis: basis as ComponentCard["basis"],
      }));
    })().catch((error: unknown) => {
      chainCardCache.delete(chain);
      throw error;
    });
    chainCardCache.set(chain, held);
  }
  return held;
}

export interface HostChar {
  selector: string;
  font: string;
  places: string[];
  cuts: number;
}

/** Distinct characters containing `ref` in a chain's library, sorted by codepoint/selector order. */
export function hostsOfComponent(libraryFile: LibraryFile | null, ref: string): HostChar[] {
  const byPlace = libraryFile?.library[ref];
  if (!byPlace) return [];
  const map = new Map<string, { font: string; places: Set<string>; cuts: number }>();
  for (const [place, ids] of Object.entries(byPlace)) {
    for (const id of ids) {
      const parsed = parseCutId(id);
      if (!parsed) continue;
      let entry = map.get(parsed.selector);
      if (!entry) {
        entry = { font: parsed.font, places: new Set(), cuts: 0 };
        map.set(parsed.selector, entry);
      }
      entry.places.add(place);
      entry.cuts++;
    }
  }
  return [...map.entries()]
    .map(([selector, info]) => ({
      selector,
      font: info.font,
      places: [...info.places].sort(),
      cuts: info.cuts,
    }))
    .sort((a, b) => {
      const ca = parseSelector(a.selector)?.cp ?? Number.MAX_SAFE_INTEGER;
      const cb = parseSelector(b.selector)?.cp ?? Number.MAX_SAFE_INTEGER;
      return ca - cb || a.selector.localeCompare(b.selector);
    });
}

/** The glyph that stands for a component: its own outline for a character, the reference font's for a component a source numbers. */
export async function referenceGlyph(rel: Release, ref: string): Promise<Drawn | null> {
  const own = refSelector(ref);
  if (own) {
    const found = await drawn(rel, own);
    if (found) return found;
  }
  const chained = new Set(Object.values(rel.fonts.chains).flat());
  const outside = rel.fonts.fonts.filter((f) => !chained.has(f.id));
  const relations = (await relationIndex(rel)).get(ref) ?? [];
  for (const r of relations) {
    const other = r.component === ref ? r.target : r.component;
    const selector = refSelector(other);
    if (!selector) continue;
    for (const font of outside) {
      const g = await glyph(font.id, selector);
      if (g) return { font: font.id, selector, glyph: g };
    }
  }
  return null;
}
