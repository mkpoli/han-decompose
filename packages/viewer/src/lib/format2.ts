/** Adapts Format 2.0 (`han-decompose/*@2.0`) release files into the viewer's internal types
 *  while keeping Format 1.0 releases working unchanged. */
import type {
  Contour,
  Counts,
  Cut,
  CutsFile,
  FontEntry,
  FontsFile,
  Manifest,
  Reading,
  Skipped,
  SourcesFile,
} from "./format1";
import { componentText } from "./ids.ts";

/** Synthetic source bucket used when a Format 2.0 release has no separate `sources.json`. */
export const V2_SOURCE = "all";

interface RawV2Font extends FontEntry {
  design?: string;
}

interface RawV2Count {
  readings?: number;
  skipped?: number;
  classes?: number;
  components?: number;
  cuts?: Partial<Record<Cut["status"], number>>;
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

export function isFormat2(format: string | undefined): boolean {
  return typeof format === "string" && format.includes("@2.");
}

/** Normalize either a Format 1.0 or Format 2.0 `manifest.json`. */
export function normalizeManifest(raw: Manifest & { counts: Record<string, unknown> }): {
  manifest: Manifest;
  format2: boolean;
} {
  if (!isFormat2(raw.format)) return { manifest: raw, format2: false };
  const counts: Record<string, Record<string, Partial<Counts>>> = {};
  for (const [font, entry] of Object.entries(raw.counts ?? {})) {
    const row = (entry ?? {}) as RawV2Count;
    counts[font] = {
      [V2_SOURCE]: {
        readings: row.readings ?? 0,
        skipped: row.skipped ?? 0,
        components: row.classes ?? row.components ?? 0,
        cuts: row.cuts ?? {},
      },
    };
  }
  return { manifest: { ...raw, counts }, format2: true };
}

/** Normalize either a Format 1.0 (`chains`) or Format 2.0 (`design` per font) `fonts.json`. */
export function normalizeFonts(raw: { format: string; chains?: Record<string, string[]>; fonts: RawV2Font[] }): FontsFile {
  if (raw.chains && Object.keys(raw.chains).length > 0) {
    return { format: raw.format, chains: raw.chains, fonts: raw.fonts };
  }
  const chains: Record<string, string[]> = {};
  for (const font of raw.fonts) {
    const design = font.design ?? "default";
    (chains[design] ??= []).push(font.id);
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
export function normalizeCutsFile(
  raw: CutsFile | { format: string; font: string; design?: string; readings: RawV2Reading[]; skipped: RawV2Skipped[] },
  fontLicence = "",
): CutsFile {
  if (!isFormat2(raw.format)) return raw as CutsFile;
  const v2 = raw as { format: string; font: string; readings: RawV2Reading[]; skipped: RawV2Skipped[] };
  const readings: Reading[] = v2.readings.map((row) => ({
    glyph: row.glyph,
    subject: row.subject,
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
    readings,
    skipped,
  };
}
