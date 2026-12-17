/** Adapts Format 2.0 (`han-decompose/*@2.0`) release files into the viewer's internal types
 *  while keeping Format 1.0 releases working unchanged. */
import type {
  Contour,
  Counts,
  Cut,
  CutsFile,
  FontEntry,
  FontsFile,
  FormEntry,
  FormsFile,
  LibraryFile,
  Manifest,
  Reading,
  Skipped,
  SourcesFile,
} from "./format1";
import { componentText } from "./ids.ts";
import type { Table } from "./tsv.ts";

/** Synthetic source bucket used when a Format 2.0 release has no separate `sources.json`. */
export const V2_SOURCE = "all";

interface RawV2Font extends FontEntry {
  design?: string;
}

interface RawV2Design {
  id: string;
  chain?: string[];
}

interface RawV2Count {
  readings?: number;
  skipped?: number;
  classes?: number;
  components?: number;
  cuts?: Partial<Record<Cut["status"], number>>;
}

export interface RawV2Manifest {
  format: string;
  release: string;
  tool: Manifest["tool"];
  fonts: unknown;
  sources?: unknown;
  counts: Record<string, RawV2Count>;
  files: Manifest["files"];
}

export type RawManifest = Manifest | RawV2Manifest;

export interface RawFontsFile {
  format: string;
  chains?: Record<string, string[]>;
  designs?: RawV2Design[];
  fonts: RawV2Font[];
}

export interface RawV2FormsFile {
  format: string;
  design: string;
  forms: Record<string, Record<string, FormEntry>>;
}

export interface RawV2LibraryFile {
  format: string;
  design: string;
  library: Record<string, Record<string, Record<string, string[]>>>;
}

interface RawV2Cut {
  id: string;
  sig: string;
  path: number[];
  place: string;
  class: string;
  contours: number[];
  outline?: Contour[];
  box: Cut["box"];
  frame?: Cut["box"];
  gap?: number;
  area?: number;
  ink?: number;
  evidence?: Cut["evidence"];
  checks?: Cut["checks"];
  calibrated?: Cut["calibrated"];
  status: Cut["status"];
}

interface RawV2Reading {
  glyph: string;
  subject: string;
  layer?: string[];
  structure: string;
  text: string;
  tree: string;
  opened?: { path: number[]; member: string; structure: string; text: string }[];
  method: Reading["method"];
  complete: boolean;
  chosen: boolean;
  evidence?: Reading["evidence"];
  cuts: RawV2Cut[];
}

interface RawV2Skipped {
  glyph?: string;
  subject: string;
  structure?: string;
  text: string;
  reason: Skipped["reason"];
}

export interface RawV2CutsFile {
  format: string;
  font: string;
  design?: string;
  readings: RawV2Reading[];
  skipped: RawV2Skipped[];
}

export function isFormat2(format: string | undefined): boolean {
  return typeof format === "string" && format.includes("@2.");
}

/** Normalize either a Format 1.0 or Format 2.0 `manifest.json`. */
export function normalizeManifest(raw: RawManifest): {
  manifest: Manifest;
  format2: boolean;
} {
  if (!isFormat2(raw.format)) return { manifest: raw as Manifest, format2: false };
  const v2 = raw as RawV2Manifest;
  const counts: Record<string, Record<string, Partial<Counts>>> = {};
  for (const [font, entry] of Object.entries(v2.counts ?? {})) {
    const row = entry ?? {};
    counts[font] = {
      [V2_SOURCE]: {
        readings: row.readings ?? 0,
        skipped: row.skipped ?? 0,
        components: row.classes ?? row.components ?? 0,
        cuts: row.cuts ?? {},
      },
    };
  }
  return {
    manifest: {
      format: v2.format,
      release: v2.release,
      tool: v2.tool,
      fonts: v2.fonts,
      sources: v2.sources ?? [],
      counts,
      files: v2.files,
    },
    format2: true,
  };
}

/** Normalize either a Format 1.0 (`chains`) or Format 2.0 (`designs[].chain` / `design` per font) `fonts.json`. */
export function normalizeFonts(raw: RawFontsFile): FontsFile {
  if (raw.chains && Object.keys(raw.chains).length > 0) {
    return { format: raw.format, chains: raw.chains, fonts: raw.fonts };
  }
  const chains: Record<string, string[]> = {};
  if (raw.designs && raw.designs.length > 0) {
    for (const design of raw.designs) {
      if (design.chain && design.chain.length > 0) {
        chains[design.id] = [...design.chain];
      }
    }
  }
  for (const font of raw.fonts) {
    const design = font.design ?? "default";
    const list = (chains[design] ??= []);
    if (!list.includes(font.id)) list.push(font.id);
  }
  return { format: raw.format, chains, fonts: raw.fonts };
}

/** Fallback `sources.json` for Format 2.0 releases, which are source-agnostic. */
export function defaultSourcesV2(): SourcesFile {
  return {
    format: "han-decompose/sources@2.0",
    sources: [
      {
        id: V2_SOURCE,
        name: "All descriptions",
        role: "description",
        url: "",
        pin: "",
        retrieved: "",
        licence: "CC0-1.0",
        attribution: "han-decompose",
      },
    ],
  };
}

/** Normalize a Format 2.0 `cuts/<font>/<block>.json.gz` shard into the viewer's `CutsFile`. */
export function normalizeCutsFile(raw: CutsFile | RawV2CutsFile, fontLicence = ""): CutsFile {
  if (!isFormat2(raw.format)) return raw as CutsFile;
  const v2 = raw as RawV2CutsFile;
  const readings: Reading[] = v2.readings.map((row) => ({
    glyph: row.glyph,
    subject: row.subject,
    ...(row.layer ? { layer: row.layer } : {}),
    description: row.structure,
    ids: row.text,
    tree: row.tree,
    opened: row.opened?.map((o) => ({
      path: o.path,
      component: o.member,
      description: o.structure,
      ids: o.text,
    })),
    method: row.method,
    complete: row.complete,
    chosen: row.chosen,
    evidence: row.evidence,
    cuts: row.cuts.map((c) => ({
      id: c.id,
      sig: c.sig,
      path: c.path,
      place: c.place,
      component: c.class,
      text: componentText(c.class),
      contours: c.contours,
      ...(c.outline ? { outline: c.outline } : {}),
      box: c.box,
      ...(c.frame ? { frame: c.frame } : {}),
      ...(c.gap !== undefined ? { gap: c.gap } : {}),
      ...(c.area !== undefined ? { area: c.area } : {}),
      ...(c.ink !== undefined ? { ink: c.ink } : {}),
      ...(c.evidence ? { evidence: c.evidence } : {}),
      ...(c.checks ? { checks: c.checks } : {}),
      ...(c.calibrated !== undefined ? { calibrated: c.calibrated } : {}),
      status: c.status,
      licence: { outline: fontLicence, description: "" },
    })),
  }));
  const skipped: Skipped[] = v2.skipped.map((row) => ({
    glyph: row.glyph,
    subject: row.subject,
    description: row.structure ?? "",
    ids: row.text,
    reason: row.reason,
  }));
  return {
    format: v2.format,
    font: v2.font,
    source: V2_SOURCE,
    terms: { outline: fontLicence, description: "", notices: [] },
    readings,
    skipped,
  };
}

/** Normalize a Format 2.0 `forms/<design>.json.gz` (class → style → FormEntry) into Format 1.0 `FormsFile`. */
export function normalizeFormsFile(raw: FormsFile | RawV2FormsFile): FormsFile {
  if (!isFormat2(raw.format)) return raw as FormsFile;
  const v2 = raw as RawV2FormsFile;
  const forms: Record<string, FormEntry> = {};
  for (const [cls, styles] of Object.entries(v2.forms ?? {})) {
    const picked =
      styles[cls] ??
      Object.entries(styles)
        .sort(([ak, a], [bk, b]) => (b.hosts ?? 0) - (a.hosts ?? 0) || ak.localeCompare(bk))
        .map(([, entry]) => entry)[0];
    if (picked) forms[cls] = picked;
  }
  return { format: v2.format, chain: v2.design, forms, styles: v2.forms ?? {} };
}

/** Normalize a Format 2.0 `library/<design>.json.gz` (class → style → place → cutIds) into Format 1.0 `LibraryFile`. */
export function normalizeLibraryFile(raw: LibraryFile | RawV2LibraryFile): LibraryFile {
  if (!isFormat2(raw.format)) return raw as LibraryFile;
  const v2 = raw as RawV2LibraryFile;
  const library: Record<string, Record<string, string[]>> = {};
  for (const [cls, byStyle] of Object.entries(v2.library ?? {})) {
    const merged: Record<string, string[]> = {};
    const seen: Record<string, Set<string>> = {};
    for (const byPlace of Object.values(byStyle ?? {})) {
      for (const [place, ids] of Object.entries(byPlace ?? {})) {
        const out = (merged[place] ??= []);
        const set = (seen[place] ??= new Set());
        for (const id of ids) {
          if (!set.has(id)) {
            set.add(id);
            out.push(id);
          }
        }
      }
    }
    if (Object.keys(merged).length > 0) library[cls] = merged;
  }
  return { format: v2.format, chain: v2.design, library, byStyle: v2.library ?? {} };
}

/** Normalize a Format 2.0 `skipped.tsv.gz` table so `ids`, `description`, and `source` are populated. */
export function normalizeSkippedTable(table: Table): Table {
  if (!isFormat2(table.meta) && table.columns.includes("ids")) return table;
  const columns = [...new Set([...table.columns, "ids", "description", "source"])];
  const rows = table.rows.map((row) => ({
    ...row,
    ids: row.ids ?? row.text ?? "",
    description: row.description ?? row.structure ?? "",
    source: row.source || V2_SOURCE,
  }));
  return { ...table, columns, rows };
}
