/** What a release holds for one glyph selector: per font, its outline and, per source, its readings and skipped attempts. */
import type { FontEntry, Glyph, Reading, Skipped } from "./format1";
import { blockOf } from "./addressing.ts";
import { chainFonts, cutsShard, glyph, sourcesOfFont, type Release } from "./data.ts";
import { selectorRef } from "./ids.ts";

export interface SourceCell {
  source: string;
  readings: Reading[];
  skipped: Skipped[];
}

export interface FontRow {
  font: FontEntry;
  chain: string;
  glyph: Glyph | null;
  cells: SourceCell[];
}

export interface FontTarget {
  chain: string;
  font: FontEntry;
}

export function charFontTargets(rel: Release, only?: string): FontTarget[] {
  return chainFonts(rel).flatMap(({ chain, fonts }) =>
    fonts.filter((font) => only === undefined || font.id === only).map((font) => ({ chain, font })),
  );
}

export async function charFontRow(rel: Release, target: FontTarget, selector: string): Promise<FontRow | null> {
  const block = blockOf(selector);
  if (!block) return null;
  const ref = selectorRef(selector);
  const { chain, font } = target;
  const here = `${font.id}/${selector}`;
  const [g, cells] = await Promise.all([
    glyph(font.id, selector),
    Promise.all(
      sourcesOfFont(rel, font.id).map(async (source): Promise<SourceCell> => {
        const shard = await cutsShard(font.id, source, block);
        return {
          source,
          readings: shard?.readings.filter((r) => r.glyph === here) ?? [],
          skipped: shard?.skipped.filter((s) => s.glyph === here || (s.glyph === undefined && ref !== null && s.subject === ref)) ?? [],
        };
      }),
    ),
  ]);
  const row: FontRow = { font, chain, glyph: g, cells };
  return row.glyph || row.cells.some((c) => c.readings.length || c.skipped.length) ? row : null;
}

export async function charRows(rel: Release, selector: string, only?: string): Promise<FontRow[]> {
  const rows = await Promise.all(charFontTargets(rel, only).map((target) => charFontRow(rel, target, selector)));
  return rows.filter((row): row is FontRow => row !== null);
}
