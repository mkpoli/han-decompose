<script lang="ts">
  // One reading: hierarchical IDS tree with recursive expand/collapse. Collapsed nodes paint as one
  // unified colour; expanding a node reveals its sub-components and redraws the glyph in finer colours.
  import type { Cut, Glyph, Reading } from "../lib/format1";
  import { n, t, tx } from "../lib/i18n.svelte.ts";
  import { buildStandaloneSvg, downloadSvg } from "../lib/svg.ts";
  import { allExpandableIds, buildReadingTree, flattenVisible, treePaints, type TreeNode } from "../lib/tree.ts";
  import ComponentLabel from "./ComponentLabel.svelte";
  import CopySvgButton from "./CopySvgButton.svelte";
  import GlyphSvg from "./GlyphSvg.svelte";
  import Icon from "./Icon.svelte";
  import Ids from "./Ids.svelte";

  let {
    reading,
    glyph,
    siblingReadings = [],
  }: {
    reading: Reading;
    glyph: Glyph | null;
    siblingReadings?: readonly Reading[];
  } = $props();

  let hover = $state<string | null>(null);
  let pinned = $state<string | null>(null);
  let expanded = $state<Set<string>>(new Set());

  const tree = $derived(buildReadingTree(reading, siblingReadings));
  const expandableIds = $derived(allExpandableIds(tree));
  const allExpanded = $derived(expandableIds.length > 0 && expandableIds.every((id) => expanded.has(id)));
  const paints = $derived(treePaints(tree, expanded));
  const rows = $derived(flattenVisible(tree, expanded));
  const active = $derived(hover ?? pinned);
  const pinnedNode = $derived<TreeNode | null>(pinned ? rows.find((r) => r.node.id === pinned)?.node ?? null : null);

  function frontierIdsUnder(node: TreeNode): string[] {
    if (node.children.length > 0 && expanded.has(node.id)) {
      return node.children.flatMap((c) => frontierIdsUnder(c));
    }
    return [node.id];
  }

  const hotIds = $derived.by<ReadonlySet<string> | null>(() => {
    if (!active) return null;
    const found = rows.find((r) => r.node.id === active)?.node;
    return found ? new Set(frontierIdsUnder(found)) : null;
  });

  function clearHiddenPin(nextExpanded: ReadonlySet<string>): void {
    if (!pinned) return;
    const nextRows = flattenVisible(tree, nextExpanded);
    if (!nextRows.some((r) => r.node.id === pinned)) pinned = null;
  }

  function toggleExpand(id: string): void {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    expanded = next;
    clearHiddenPin(next);
  }

  function toggleAll(): void {
    const next = allExpanded ? new Set<string>() : new Set(expandableIds);
    expanded = next;
    clearHiddenPin(next);
  }

  function togglePin(id: string): void {
    pinned = pinned === id ? null : id;
  }

  function svgForSelection(): string {
    if (!glyph) return "";
    if (pinnedNode) {
      return buildStandaloneSvg({
        glyph,
        contours: pinnedNode.contours,
        outline: pinnedNode.outline,
        box: pinnedNode.box,
        crop: true,
      });
    }
    return buildStandaloneSvg({ glyph, crop: false });
  }

  const evidence = (cut: Cut | null): [string, number][] => {
    const e = cut?.evidence ?? {};
    const out: [string, number | undefined][] = [["fit", e.fit], ["match", e.match], ["margin", e.margin], ["agree", e.agree], ["reference", e.reference]];
    return out.filter((x): x is [string, number] => x[1] !== undefined);
  };
</script>

<article class="reading">
  <header class="head">
    <div class="head-top">
      <span class="ids"><Ids text={reading.ids} /></span>
      <div class="head-actions">
        {#if expandableIds.length > 0}
          <button
            type="button"
            class="ui-button"
            data-size="sm"
            aria-pressed={allExpanded}
            onclick={toggleAll}
          >
            {allExpanded ? t("tree.collapseAll") : t("tree.expandAll")}
          </button>
        {/if}
        {#if glyph}
          <CopySvgButton compact label={pinnedNode ? t("action.copyCutSvg") : t("action.copySvg")} text={svgForSelection} />
          <button
            type="button"
            class="ui-button"
            data-size="sm"
            aria-label={t("action.downloadSvg")}
            title={t("action.downloadSvg")}
            onclick={() => downloadSvg(svgForSelection(), pinnedNode ? pinnedNode.component.replace(/[:/]/g, "-") : reading.glyph.replace(/[:/]/g, "-"))}
          >
            <Icon name="download" size={15} />
          </button>
        {/if}
      </div>
    </div>
    <span class="chips">
      {#each (reading.tags ?? "").split(" ").filter(Boolean) as tag (tag)}<span class="ui-chip">{tag}</span>{/each}
      <span class="ui-chip">{reading.method.name}</span>
      {#if reading.method.grain}<span class="ui-chip">{t(`grain.${reading.method.grain}`)}</span>{/if}
      <span class="ui-chip" data-variant={reading.complete ? "accent" : undefined}>{reading.complete ? t("reading.complete") : t("reading.partial")}</span>
    </span>
  </header>

  <div class="body">
    {#if glyph}
      <div class="draw"><GlyphSvg {glyph} base="faint" {paints} {hotIds} onhot={(id) => (hover = id)} label={reading.ids} /></div>
    {/if}
    <ul class="cuts" role="tree" aria-label={reading.ids}>
      {#each rows as row (row.node.id)}
        {@const node = row.node}
        <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
        <li
          class="cut"
          class:on={active === node.id}
          class:pinned={pinned === node.id}
          class:expanded-parent={row.expanded}
          role="treeitem"
          aria-level={row.depth}
          aria-expanded={row.expandable ? row.expanded : undefined}
          aria-selected={pinned === node.id}
          tabindex="0"
          style:--depth={row.depth}
          onpointerenter={() => (hover = node.id)}
          onpointerleave={() => (hover = null)}
          onfocus={() => (hover = node.id)}
          onblur={() => (hover = null)}
          onclick={(e) => {
            if ((e.target as HTMLElement).closest("a, button")) return;
            togglePin(node.id);
          }}
          onkeydown={(e) => {
            if ((e.target as HTMLElement).closest("a, button")) return;
            if (e.key === "ArrowRight" && row.expandable && !row.expanded) {
              e.preventDefault();
              toggleExpand(node.id);
            } else if (e.key === "ArrowLeft" && row.expandable && row.expanded) {
              e.preventDefault();
              toggleExpand(node.id);
            } else if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              togglePin(node.id);
            }
          }}
        >
          {#if row.expandable}
            <button
              type="button"
              class="twisty"
              class:open={row.expanded}
              aria-expanded={row.expanded}
              aria-label={row.expanded ? t("tree.collapse") : t("tree.expand")}
              onclick={() => toggleExpand(node.id)}
            >
              <Icon name="chevron" size={14} />
            </button>
          {:else}
            <span class="twisty-pad" aria-hidden="true"></span>
          {/if}

          <span
            class="swatch"
            class:refused={node.refused && row.colour !== null}
            class:group={row.colour === null}
            style:--swatch={row.colour ?? "transparent"}
            aria-hidden="true"
          ></span>

          <span class="what">
            <span class="text"><ComponentLabel ref={node.component} text={node.text} /></span>
            <span class="meta">
              {#if row.expandable && !row.expanded}
                <span class="ui-chip num" title={t("tree.subcomponents", { count: node.children.length })}>+{node.children.length}</span>
              {/if}
              {#if node.place}<span class="ui-chip mono">{node.place}</span>{/if}
              {#if node.cut}
                <span class="ui-chip status" data-variant={node.refused ? "danger" : node.cut.status.startsWith("reviewed") ? "accent" : undefined}>{t(`status.${node.cut.status}`)}</span>
              {/if}
            </span>
          </span>

          {#if evidence(node.cut).length}
            <span class="evidence num">
              {#each evidence(node.cut) as [name, value] (name)}<span title={tx(`evidence.${name}`)}>{tx(`evidence.${name}`)} {n(value)}</span>{/each}
            </span>
          {/if}
        </li>
      {/each}
    </ul>
  </div>
  {#if !reading.cuts.length}<p class="muted">{t("reading.noCuts")}</p>{/if}
</article>

<style>
  .reading {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-md);
    padding: var(--ui-space-lg);
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-lg);
    background: var(--ui-color-surface);
    min-inline-size: 0;
  }
  .head {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-xs);
  }
  .head-top {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--ui-space-sm);
  }
  .head-actions {
    display: flex;
    flex: none;
    align-items: center;
    gap: var(--ui-space-2xs);
  }
  .ids {
    font-size: var(--ui-text-lg);
    overflow-wrap: anywhere;
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--ui-space-xs);
  }
  .body {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--ui-space-md);
  }
  .draw {
    inline-size: min(100%, 220px);
    color: var(--ui-color-ink);
  }
  .cuts {
    display: flex;
    flex-direction: column;
    gap: 1px;
    margin: 0;
    padding: 0;
    list-style: none;
  }
  .cut {
    display: grid;
    grid-template-columns: 20px 14px minmax(0, 1fr);
    align-items: start;
    gap: var(--ui-space-xs) var(--ui-space-xs);
    padding: var(--ui-space-xs) var(--ui-space-sm);
    padding-inline-start: calc(var(--ui-space-xs) + (var(--depth) - 1) * var(--ui-space-lg));
    border-radius: var(--ui-radius-sm);
    font-size: var(--ui-text-md);
    cursor: pointer;
  }
  .cut:hover,
  .cut.on {
    background: var(--ui-color-surface-hover);
  }
  .cut.pinned {
    outline: 1px solid var(--ui-color-accent);
    outline-offset: -1px;
    background: var(--ui-color-accent-soft);
  }
  .cut.expanded-parent {
    color: var(--ui-color-ink-soft);
  }
  .twisty {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    inline-size: 20px;
    block-size: 22px;
    padding: 0;
    border: 0;
    border-radius: var(--ui-radius-xs);
    background: transparent;
    color: var(--ui-color-ink-muted);
    cursor: pointer;
    transform: rotate(-90deg);
    transition: transform var(--ui-duration-fast) var(--ui-ease), color var(--ui-duration-fast) var(--ui-ease);
  }
  .twisty:hover {
    background: var(--ui-color-surface-active);
    color: var(--ui-color-ink);
  }
  .twisty.open {
    transform: rotate(0deg);
  }
  .twisty-pad {
    inline-size: 20px;
    block-size: 22px;
  }
  .swatch {
    inline-size: 14px;
    block-size: 14px;
    margin-block-start: 4px;
    border-radius: var(--ui-radius-xs);
    background: var(--swatch);
  }
  .swatch.group {
    border: 1.5px dashed var(--ui-color-border-strong);
    background: transparent;
  }
  .swatch.refused {
    background: repeating-linear-gradient(45deg, var(--ui-color-danger) 0 2px, var(--ui-color-danger-soft) 2px 5px);
    outline: 1px dashed var(--ui-color-danger);
    outline-offset: -1px;
  }
  .what {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: var(--ui-space-xs) var(--ui-space-md);
  }
  .text {
    font-size: var(--ui-text-lg);
  }
  .meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--ui-space-xs);
  }
  .evidence {
    grid-column: 3;
    display: flex;
    flex-wrap: wrap;
    gap: 0 var(--ui-space-lg);
    color: var(--ui-color-ink-muted);
    font-size: var(--ui-text-xs);
  }
  @media (min-width: 520px) and (max-width: 899px) {
    .body {
      grid-template-columns: 200px minmax(0, 1fr);
      align-items: start;
    }
  }
</style>
