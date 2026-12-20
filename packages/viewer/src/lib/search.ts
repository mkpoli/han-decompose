/** The search field: what a piece of text names — character, hex codepoint, component, multi-char string, or font. */
import type { FontEntry } from "./format1";
import { componentRef, componentText, parseSelector, selectorOfChar, selectorText } from "./ids.ts";

export type Hit =
  | { kind: "char"; id: string; text: string }
  | { kind: "component"; ref: string; text: string }
  | { kind: "font"; id: string; name: string };

export interface SearchContext {
  fonts: FontEntry[];
  /** References of the components the release has forms for. */
  components: ReadonlySet<string>;
}

const BARE_HEX = /^[0-9A-F]{4,6}$/;
const IDC = /[\u2FF0-\u2FFF\u31EF\s]/;

/** The pages a query leads to, best first. */
export function search(query: string, ctx: SearchContext): Hit[] {
  const q = query.trim();
  if (!q) return [];
  const hits: Hit[] = [];
  const seen = new Set<string>();
  const add = (hit: Hit): void => {
    const key = hit.kind === "char" ? `c${hit.id}` : hit.kind === "component" ? `k${hit.ref}` : `f${hit.id}`;
    if (!seen.has(key)) {
      seen.add(key);
      hits.push(hit);
    }
  };

  const upper = q.toUpperCase();
  const withPrefix = upper.startsWith("U+") ? upper : BARE_HEX.test(upper) ? `U+${upper}` : upper.replace(/^U(?=[0-9A-F]{4,6}$)/, "U+");
  const selector = parseSelector(withPrefix) ? withPrefix : selectorOfChar(q);
  if (selector) {
    add({ kind: "char", id: selector, text: selectorText(selector) });
    const ref = `u:${selector.slice(2)}`;
    if (ctx.components.has(ref)) add({ kind: "component", ref, text: componentText(ref) });
  }

  const ref = componentRef(q);
  if (ref && !selector) add({ kind: "component", ref, text: componentText(ref) });
  else if (ref && !ref.startsWith("u:")) add({ kind: "component", ref, text: componentText(ref) });

  // Multi-character input (e.g. pasting a word or IDS expression like ⿰日月): offer each character.
  if (!selector && [...q].length > 1) {
    const chars = [...q].filter((ch) => !IDC.test(ch) && ch.codePointAt(0)! >= 0x2e80);
    for (const ch of chars.slice(0, 12)) {
      const sel = selectorOfChar(ch);
      if (!sel) continue;
      add({ kind: "char", id: sel, text: ch });
      const cref = `u:${sel.slice(2)}`;
      if (ctx.components.has(cref)) add({ kind: "component", ref: cref, text: ch });
    }
  }

  const needle = q.toLowerCase();
  // Substring match against known component refs (e.g. "bs:42", "cdp", "8958").
  if (needle.length >= 2) {
    let matched = 0;
    for (const known of ctx.components) {
      if (known.toLowerCase().includes(needle)) {
        add({ kind: "component", ref: known, text: componentText(known) });
        if (++matched >= 10) break;
      }
    }
  }

  for (const font of ctx.fonts) {
    if (font.id.toLowerCase().includes(needle) || font.name.toLowerCase().includes(needle)) add({ kind: "font", id: font.id, name: font.name });
  }
  return hits;
}
