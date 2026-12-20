<script lang="ts">
  // A single component card in the Component Library: renders its label immediately from `forms/*.json.gz`
  // and lazily resolves the standalone cut SVG only when scrolled near the viewport.
  import { onMount } from "svelte";
  import type { ComponentCard } from "../lib/components.ts";
  import { resolveCut, type ResolvedCut } from "../lib/data.ts";
  import { n } from "../lib/i18n.svelte.ts";
  import { boxViewBox } from "../lib/path.ts";
  import { routeHref } from "../lib/router.ts";
  import ComponentLabel from "./ComponentLabel.svelte";
  import GlyphSvg from "./GlyphSvg.svelte";

  let { item, eager = false }: { item: ComponentCard; eager?: boolean } = $props();

  let hostEl: HTMLAnchorElement | null = $state(null);
  let visible = $state(false);
  let resolved = $state<ResolvedCut | null>(null);

  onMount(() => {
    if (eager || typeof IntersectionObserver === "undefined") {
      visible = true;
      return;
    }
    const el = hostEl;
    if (!el) return;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          visible = true;
          io.disconnect();
        }
      },
      { rootMargin: "60px" },
    );
    io.observe(el);
    return () => io.disconnect();
  });

  $effect(() => {
    const cutId = item.form.cut;
    if (!visible || !cutId) return;
    let alive = true;
    void resolveCut(cutId).then((res) => {
      if (alive) resolved = res;
    });
    return () => {
      alive = false;
    };
  });
</script>

<a bind:this={hostEl} class="tile" class:deferred={!eager} href={routeHref({ name: "component", ref: item.ref })} title={`${item.text} (${item.ref})`}>
  <span class="preview">
    {#if resolved?.glyph}
      <GlyphSvg
        glyph={resolved.glyph}
        viewBox={boxViewBox(resolved.cut.box)}
        base="none"
        paints={[{ id: resolved.cut.id, contours: resolved.cut.contours, outline: resolved.cut.outline, colour: "currentColor", refused: false }]}
      />
    {:else}
      <span class="fallback"><ComponentLabel ref={item.ref} text={item.text} plain /></span>
    {/if}
  </span>
  <span class="meta">
    <span class="label"><ComponentLabel ref={item.ref} text={item.text} plain /></span>
    {#if item.form.hosts !== undefined}
      <span class="hosts num muted">{n(item.form.hosts)}</span>
    {/if}
  </span>
</a>

<style>
  .tile {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-2xs);
    padding: var(--ui-space-sm);
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-md);
    background: var(--ui-color-surface);
    color: var(--ui-color-ink);
    text-decoration: none;
    transition: border-color var(--ui-duration-fast) var(--ui-ease), background-color var(--ui-duration-fast) var(--ui-ease);
  }
  .tile.deferred {
    content-visibility: auto;
    contain-intrinsic-size: auto 128px;
  }
  .tile:hover {
    border-color: var(--ui-color-border-strong);
    background: var(--ui-color-surface-hover);
  }
  .preview {
    display: flex;
    align-items: center;
    justify-content: center;
    aspect-ratio: 1;
    inline-size: 100%;
    padding: var(--ui-space-2xs);
    color: var(--ui-color-ink);
  }
  .fallback {
    font-size: var(--ui-text-xl);
    line-height: 1;
    opacity: 0.45;
  }
  .meta {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: var(--ui-space-2xs);
    min-inline-size: 0;
  }
  .label {
    font-size: var(--ui-text-sm);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .hosts {
    flex: none;
    font-size: var(--ui-text-xs);
  }
</style>
