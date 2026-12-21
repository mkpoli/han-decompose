<script lang="ts">
  import { chainComponents, type ComponentCard, type ComponentKind } from "../lib/components.ts";
  import { chainFonts, release, type Release } from "../lib/data.ts";
  import { n, t } from "../lib/i18n.svelte.ts";
  import { routeHref } from "../lib/router.ts";
  import ComponentTile from "../ui/ComponentTile.svelte";
  import Loading from "../ui/Loading.svelte";
  import MenuSelect from "../ui/MenuSelect.svelte";
  import ReleaseGate from "../ui/ReleaseGate.svelte";
  import Segmented from "../ui/controls/Segmented.svelte";

  const PAGE = 48;
  type Sort = "freq" | "ref";

  let selectedChain = $state("");
  let kind = $state<"all" | ComponentKind>("all");
  let basis = $state("all");
  let sort = $state<Sort>("freq");
  let filter = $state("");
  let shown = $state(PAGE);

  let items = $state.raw<ComponentCard[]>([]);
  let loadingChain = $state(true);
  let loadedChain = "";
  let currentRel = $state<Release | null>(null);

  $effect(() => {
    void release().then((r) => {
      currentRel = r;
    });
  });

  function activeChainOf(rel: Release): string {
    const chains = chainFonts(rel).map((c) => c.chain);
    return selectedChain && chains.includes(selectedChain) ? selectedChain : (chains[0] ?? "");
  }

  $effect(() => {
    if (!currentRel) return;
    const chain = activeChainOf(currentRel);
    if (!chain || chain === loadedChain) return;
    loadedChain = chain;
    loadingChain = true;
    shown = PAGE;
    void chainComponents(chain).then((list) => {
      if (loadedChain === chain) {
        items = list;
        loadingChain = false;
      }
    });
  });

  const bases = $derived([...new Set(items.map((i) => i.basis).filter((b): b is Exclude<ComponentCard["basis"], ""> => b !== ""))].sort());
  const kinds = $derived([...new Set(items.map((i) => i.kind))]);

  const filtered = $derived.by(() => {
    const q = filter.trim().toLowerCase();
    const out = items.filter((item) => {
      if (kind !== "all" && item.kind !== kind) return false;
      if (basis !== "all" && item.basis !== basis) return false;
      if (q && !item.text.toLowerCase().includes(q) && !item.ref.toLowerCase().includes(q)) return false;
      return true;
    });
    if (sort === "freq") {
      return [...out].sort((a, b) => b.freq - a.freq || a.ref.localeCompare(b.ref));
    }
    return [...out].sort((a, b) => a.ref.localeCompare(b.ref));
  });

  function totals(rel: Release): { readings: number; cuts: number } {
    let readings = 0;
    let cuts = 0;
    for (const sources of Object.values(rel.manifest.counts))
      for (const c of Object.values(sources)) {
        readings += c.readings ?? 0;
        cuts += Object.values(c.cuts ?? {}).reduce((a, b) => a + (b ?? 0), 0);
      }
    return { readings, cuts };
  }
</script>

<ReleaseGate>
  {#snippet children(rel)}
    {@const chains = chainFonts(rel)}
    {@const activeChain = activeChainOf(rel)}
    {@const sum = totals(rel)}

    <section class="section">
      <div class="library-head">
        <div class="title-row">
          <h1>{t("nav.library")}</h1>
          <span class="ui-chip num">{n(filtered.length)}</span>
        </div>
        <div class="toolbar">
          {#if chains.length > 1}
            <Segmented
              label={t("home.chains")}
              value={activeChain}
              options={chains.map(({ chain }) => ({ value: chain, label: chain }))}
              onchange={(v) => {
                selectedChain = v;
                shown = PAGE;
              }}
            />
          {/if}
          {#if kinds.length > 1}
            <MenuSelect
              label={t("filter.kind")}
              value={kind}
              options={[
                { value: "all", label: t("filter.all") },
                ...kinds.map((k) => ({ value: k, label: t(`compKind.${k}`) })),
              ]}
              onchange={(v) => {
                kind = v as "all" | ComponentKind;
                shown = PAGE;
              }}
            />
          {/if}
          {#if bases.length > 1}
            <MenuSelect
              label={t("filter.basis")}
              value={basis}
              options={[
                { value: "all", label: t("filter.all") },
                ...bases.map((b) => ({ value: b, label: t(`basis.${b}`) })),
              ]}
              onchange={(v) => {
                basis = v;
                shown = PAGE;
              }}
            />
          {/if}
          <Segmented
            label={t("library.sort")}
            value={sort}
            options={[
              { value: "freq", label: t("filter.frequency") },
              { value: "ref", label: t("filter.ref") },
            ]}
            onchange={(v) => {
              sort = v as Sort;
            }}
          />
          <input
            class="ui-input filter-input"
            type="search"
            bind:value={filter}
            placeholder={t("library.filterPlaceholder")}
            aria-label={t("library.filterPlaceholder")}
            autocomplete="off"
            spellcheck={false}
            oninput={() => (shown = PAGE)}
          />
        </div>
      </div>

      {#if loadingChain && !items.length}
        <Loading />
      {:else if !filtered.length}
        <div class="empty-note">{t("home.none")}</div>
      {:else}
        <div class="grid">
          {#each filtered.slice(0, shown) as item, i (activeChain + "|" + item.ref)}
            <ComponentTile {item} eager={i < 12} />
          {/each}
        </div>
        {#if shown < filtered.length}
          <div class="row more">
            <button type="button" class="ui-button" onclick={() => (shown += PAGE)}>
              {t("library.more", { count: Math.min(PAGE, filtered.length - shown) })}
            </button>
          </div>
        {/if}
      {/if}
    </section>

    <section class="section">
      <h2>{t("home.chains")}</h2>
      <div class="chains">
        {#each chains as { chain, fonts } (chain)}
          <div class="ui-card chain">
            <h3>{chain}</h3>
            <ol class="ui-list">
              {#each fonts as font (font.id)}
                <li>
                  <a class="ui-list-row" data-interactive href={routeHref({ name: "font", id: font.id })}>
                    <span class="ui-list-row-label">{font.name}</span>
                    <span class="mono muted">{font.version}</span>
                    <span class="ui-chip">{font.licence}</span>
                  </a>
                </li>
              {/each}
            </ol>
          </div>
        {/each}
      </div>
    </section>

    <section class="section">
      <h2>{t("home.release")}</h2>
      <dl class="stats">
        <div class="stat"><dt>{t("home.name")}</dt><dd class="mono">{rel.manifest.release}</dd></div>
        <div class="stat"><dt>{t("home.fonts")}</dt><dd class="num">{n(rel.fonts.fonts.length)}</dd></div>
        <div class="stat"><dt>{t("home.sources")}</dt><dd class="num">{n(rel.sources.sources.length)}</dd></div>
        <div class="stat"><dt>{t("count.readings")}</dt><dd class="num">{n(sum.readings)}</dd></div>
        <div class="stat"><dt>{t("count.cuts")}</dt><dd class="num">{n(sum.cuts)}</dd></div>
      </dl>
    </section>
  {/snippet}
</ReleaseGate>

<style>
  .library-head {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-md);
  }
  .title-row {
    display: flex;
    align-items: center;
    gap: var(--ui-space-sm);
  }
  .filter-input {
    inline-size: min(100%, 220px);
    margin-inline-start: auto;
    font-family: var(--ids-font);
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(104px, 1fr));
    gap: var(--ui-space-sm);
  }
  .more {
    justify-content: center;
  }
  .chains {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr));
    gap: var(--ui-space-xl);
  }
  .chain {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-md);
  }
  .stats {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 180px), 1fr));
    align-items: stretch;
    gap: var(--ui-space-md);
    margin: 0;
  }
  .stat {
    display: flex;
    flex-direction: column;
    justify-content: flex-start;
    gap: var(--ui-space-2xs);
    padding: var(--ui-space-md) var(--ui-space-lg);
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-lg);
    background: var(--ui-color-surface);
    min-inline-size: 0;
  }
  .stat dd {
    margin: 0;
    font-size: var(--ui-text-lg);
    font-weight: var(--ui-weight-semibold);
    overflow-wrap: anywhere;
  }
  .stat dt {
    color: var(--ui-color-ink-muted);
    font-size: var(--ui-text-xs);
  }
  @media (max-width: 719px) {
    .filter-input {
      inline-size: 100%;
      margin-inline-start: 0;
    }
    .grid {
      grid-template-columns: repeat(auto-fill, minmax(88px, 1fr));
    }
  }
</style>
