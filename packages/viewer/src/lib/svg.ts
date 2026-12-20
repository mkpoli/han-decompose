/** Standalone SVG serialization and file download for glyph outlines and cuts. */
import type { Box, Contour, Glyph } from "./format1";
import { boxViewBox, contoursPath, EM_VIEWBOX, outlinePath } from "./path.ts";

export interface SvgExportInput {
  glyph: Glyph;
  contours?: readonly number[] | undefined;
  outline?: readonly Contour[] | undefined;
  box?: Box | undefined;
  crop?: boolean;
}

/** Serialize a glyph or cut to a clean standalone `<svg>` document. */
export function buildStandaloneSvg({ glyph, contours, outline, box, crop = true }: SvgExportInput): string {
  const d = outline ? outlinePath(outline) : contoursPath(glyph, contours);
  const viewBox = crop && box ? boxViewBox(box) : EM_VIEWBOX;
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}"><path d="${d}" fill="currentColor"/></svg>\n`;
}

/** Trigger a browser download of an SVG file. */
export function downloadSvg(svg: string, filename: string): void {
  const blob = new Blob([svg], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename.endsWith(".svg") ? filename : `${filename}.svg`;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
