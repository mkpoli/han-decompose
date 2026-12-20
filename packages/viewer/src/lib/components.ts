/** What a release says about components: relations, which components have forms, and reference glyphs. */
import type { FormEntry } from "./format1";
import { chainFonts, componentsTable, drawn, forms, glyph, type Drawn, type Release } from "./data.ts";
import { componentText, refSelector } from "./ids.ts";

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

/** The references of the components that have a form in any chain (fast: reads only `forms/*.json.gz`). */
export function knownComponents(rel: Release): Promise<Set<string>> {
  let held = known.get(rel);
  if (!held) {
    held = (async () => {
      const files = await Promise.all(chainFonts(rel).map(({ chain }) => forms(chain)));
      const set = new Set<string>();
      for (const f of files) {
        for (const ref of Object.keys(f?.forms ?? {})) set.add(ref);
      }
      return set;
    })();
    known.set(rel, held);
  }
  return held;
}

export type ComponentKind = "u" | "bs" | "chise" | "ids" | "other";

export interface ComponentCard {
  ref: string;
  text: string;
  kind: ComponentKind;
  form: FormEntry;
  styleCount: number;
}

export function componentKind(ref: string): ComponentKind {
  if (ref.startsWith("u:")) return "u";
  if (ref.startsWith("bs:") || ref.startsWith("bsp:")) return "bs";
  if (ref.startsWith("chise:")) return "chise";
  if (ref.startsWith("ids:")) return "ids";
  return "other";
}

/** All chosen component forms of a chain, ready for fast browsing in the component library. */
export async function chainComponents(chain: string): Promise<ComponentCard[]> {
  const file = await forms(chain);
  if (!file) return [];
  return Object.entries(file.forms).map(([ref, form]) => ({
    ref,
    text: componentText(ref),
    kind: componentKind(ref),
    form,
    styleCount: Object.keys(file.styles?.[ref] ?? {}).length,
  }));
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
