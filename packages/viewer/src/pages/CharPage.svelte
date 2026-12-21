<script lang="ts">
  import { charFontRow, charFontTargets, type FontRow } from "../lib/char.ts";
  import { release, sourceOf } from "../lib/data.ts";
  import { selectorRef, selectorText } from "../lib/ids.ts";
  import { t } from "../lib/i18n.svelte.ts";
  import { routeHref } from "../lib/router.ts";
  import { buildStandaloneSvg, downloadSvg } from "../lib/svg.ts";
  import CopySvgButton from "../ui/CopySvgButton.svelte";
  import Glyph from "../ui/Glyph.svelte";
  import GlyphSvg from "../ui/GlyphSvg.svelte";
  import Help from "../ui/Help.svelte";
  import Icon from "../ui/Icon.svelte";
  import Loading from "../ui/Loading.svelte";
  import MenuSelect from "../ui/MenuSelect.svelte";
  import ReadingCard from "../ui/ReadingCard.svelte";
  import ReleaseGate from "../ui/ReleaseGate.svelte";
  import SkippedCard from "../ui/SkippedCard.svelte";

  let { id, font }: { id: string; font?: string | undefined } = $props();
  const componentRef = $derived(selectorRef(id));

  let rows = $state.raw<FontRow[]>([]);
  let pending = $state(1);
  let chainFilter = $state("all");
  let sourceFilter = $state("all");

  /** Progressive per-font fetch: each font renders as soon as its shards arrive. */
  $effect(() => {
    const selector = id;
    const onlyFont = font;
    let alive = true;
    rows = [];
    pending = 1;
    void release()
      .then((rel) => {
        if (!alive) return;
        const targets = charFontTargets(rel, onlyFont);
        pending = targets.length;
        const order = new Map(targets.map((tgt, i) => [tgt.font.id, i]));
        for (const target of targets) {
          void charFontRow(rel, target, selector).then((row) => {
            if (!alive) return;
            pending = Math.max(0, pending - 1);
            if (row) {
              rows = [...rows, row].sort((a, b) => (order.get(a.font.id) ?? 0) - (order.get(b.font.id) ?? 0));
            }
          });
        }
      })
      .catch(() => {
        if (alive) pending = 0;
      });
    return () => {
      alive = false;
    };
  });

  const allChains = $derived([...new Set(rows.map((r) => r.chain))]);
  const allSources = $derived([...new Set(rows.flatMap((r) => r.cells.filter((c) => c.readings.length || c.skipped.length).map((c) => c.source)))]);
  const visibleRows = $derived(chainFilter === "all" ? rows : rows.filter((r) => r.chain === chainFilter));
  const visibleSources = $derived(sourceFilter === "all" ? allSources : allSources.filter((s) => s === sourceFilter));
</script>

<div class="page-head">
  {#if componentRef}<h1 class="character"><Glyph selector={id} text={selectorText(id)} /></h1>{:else}<h1 class="mono">{id}</h1>{/if}
  <span class="ui-chip mono">{id}</span>
  {#if componentRef}
    <a class="ui-button" href={routeHref({ name: "component", ref: componentRef })}>{t("char.asComponent")}<Icon name="arrow-right" size={16} /></a>
  {/if}
  <Help>
    <p>{t("help.char.colours")}</p>
    <p>{t("help.char.refused")}</p>
  </Help>
</div>

<ReleaseGate>
  {#snippet children(rel)}
    {#if rows.length > 0 && (allChains.length > 1 || allSources.length > 1)}
      <div class="toolbar">
        {#if allChains.length > 1}
          <MenuSelect
            label={t("home.chains")}
            value={chainFilter}
            options={[{ value: "all", label: t("filter.all") }, ...allChains.map((c) => ({ value: c, label: c }))]}
            onchange={(v) => (chainFilter = v)}
          />
        {/if}
        {#if allSources.length > 1}
          <MenuSelect
            label={t("filter.source")}
            value={sourceFilter}
            options={[{ value: "all", label: t("filter.all") }, ...allSources.map((s) => ({ value: s, label: s }))]}
            onchange={(v) => (sourceFilter = v)}
          />
        {/if}
      </div>
    {/if}

    {#if !rows.length && pending > 0}
      <Loading />
    {:else if !rows.length}
      <div class="empty-note">{t("char.none")}</div>
    {:else}
      {#each visibleRows as row (row.font.id)}
        <section class="section font">
          <div class="section-head">
            <a class="font-name" href={routeHref({ name: "font", id: row.font.id })}>{row.font.name}</a>
            <span class="ui-chip">{row.chain}</span>
            <span class="ui-chip mono">{row.font.version}</span>
          </div>
          <div class="grid" style:--cols={visibleSources.length}>
            <div class="cell plain-cell">
              <div class="source-row">
                <h3 class="source">{t("char.outline")}</h3>
                {#if row.glyph}
                  {@const g = row.glyph}
                  <div class="outline-actions">
                    <CopySvgButton compact label={t("action.copySvg")} text={() => buildStandaloneSvg({ glyph: g, crop: false })} />
                    <button
                      type="button"
                      class="ui-button"
                      data-size="sm"
                      aria-label={t("action.downloadSvg")}
                      title={t("action.downloadSvg")}
                      onclick={() => downloadSvg(buildStandaloneSvg({ glyph: g, crop: false }), `${id}-${row.font.id}`)}
                    >
                      <Icon name="download" size={15} />
                    </button>
                  </div>
                {/if}
              </div>
              <div class="plain">
                {#if row.glyph}
                  <GlyphSvg glyph={row.glyph} label={`${selectorText(id)} ${row.font.name}`} />
                {:else}
                  <div class="ui-empty">{t("char.noOutline")}</div>
                {/if}
              </div>
            </div>
            {#each visibleSources as source (source)}
              {@const cell = row.cells.find((c) => c.source === source)}
              {@const siblingReadings = row.cells.flatMap((c) => c.readings)}
              <div class="cell">
                <h3 class="source" title={sourceOf(rel, source)?.name}>{source}</h3>
                {#each cell?.readings ?? [] as reading, idx (`${reading.description}|${reading.method.name}|${(reading.layer ?? []).join("~")}|${idx}`)}
                  <ReadingCard {reading} glyph={row.glyph} {siblingReadings} />
                {/each}
                {#each cell?.skipped ?? [] as skipped, idx (`${skipped.description}|${skipped.reason.code}|${idx}`)}
                  <SkippedCard {skipped} />
                {/each}
                {#if !cell?.readings.length && !cell?.skipped.length}<span class="muted dash">–</span>{/if}
              </div>
            {/each}
          </div>
        </section>
      {/each}
      {#if pending > 0}
        <Loading />
      {/if}
    {/if}
  {/snippet}
</ReleaseGate>

<style>
  .character {
    font-size: var(--ui-text-2xl);
    line-height: 1;
  }
  .font-name {
    color: var(--ui-color-ink);
    font-size: var(--ui-text-lg);
    font-weight: var(--ui-weight-semibold);
    text-decoration: none;
  }
  .font-name:hover {
    color: var(--ui-color-accent);
  }
  .grid {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--ui-space-xl);
    align-items: start;
  }
  .source-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--ui-space-xs);
    inline-size: min(100%, 200px);
  }
  .outline-actions {
    display: flex;
    align-items: center;
    gap: var(--ui-space-2xs);
  }
  .plain {
    inline-size: min(100%, 200px);
    padding: var(--ui-space-sm);
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-lg);
    background: var(--ui-color-surface);
  }
  .cell {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-md);
    min-inline-size: 0;
  }
  .source {
    color: var(--ui-color-ink-muted);
    font-family: var(--ui-font-mono);
    font-size: var(--ui-text-sm);
    font-weight: var(--ui-weight-medium);
  }
  .dash {
    padding-inline: var(--ui-space-sm);
  }
  @media (min-width: 720px) {
    .grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
    .plain-cell {
      grid-column: 1 / -1;
    }
  }
  @media (min-width: 1200px) {
    .grid {
      grid-template-columns: 200px repeat(var(--cols), minmax(0, 1fr));
    }
    .plain-cell {
      grid-column: auto;
    }
  }
</style>
