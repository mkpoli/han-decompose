<script lang="ts">
  import { hostsOfComponent, referenceGlyph, relationIndex, type HostChar, type Relation } from "../lib/components.ts";
  import { chainFonts, fontOf, forms, library, release, resolveCut, type Drawn, type Release, type ResolvedCut } from "../lib/data.ts";
  import type { FormEntry } from "../lib/format1";
  import { n, t, tx } from "../lib/i18n.svelte.ts";
  import { componentText, refSelector } from "../lib/ids.ts";
  import { charHref, routeHref } from "../lib/router.ts";
  import { buildStandaloneSvg, downloadSvg } from "../lib/svg.ts";
  import ComponentLabel from "../ui/ComponentLabel.svelte";
  import CopySvgButton from "../ui/CopySvgButton.svelte";
  import CutTile from "../ui/CutTile.svelte";
  import Glyph from "../ui/Glyph.svelte";
  import GlyphSvg from "../ui/GlyphSvg.svelte";
  import Help from "../ui/Help.svelte";
  import Icon from "../ui/Icon.svelte";
  import LibrarySection from "../ui/LibrarySection.svelte";
  import Loading from "../ui/Loading.svelte";
  import ReleaseGate from "../ui/ReleaseGate.svelte";
  import Segmented from "../ui/controls/Segmented.svelte";

  let { ref }: { ref: string } = $props();

  const HOSTS_PAGE = 60;
  const PLACES = ["L", "C", "R", "T", "M", "B"];

  interface ChosenEntry {
    key: string;
    chain: string;
    style: string | null;
    form: FormEntry;
    resolved: ResolvedCut | null;
  }

  interface LibraryEntry {
    key: string;
    label: string;
    byPlace: Record<string, string[]>;
  }

  let loadedLibraries = $state<Record<string, LibraryEntry[]>>({});
  let loadingChain = $state<Record<string, boolean>>({});
  let relations = $state.raw<Relation[] | null>(null);

  // Paged "Characters containing" state (loads active chain's library in background, non-blocking).
  let selectedHostChain = $state("");
  let hostPlace = $state("all");
  let hostPage = $state(0);
  let hostsByChain = $state<Record<string, HostChar[]>>({});
  let loadingHosts = $state<Record<string, boolean>>({});
  let currentRel = $state<Release | null>(null);

  $effect(() => {
    void release().then((r) => {
      currentRel = r;
    });
  });

  const allChains = $derived(currentRel ? chainFonts(currentRel).map((c) => c.chain) : []);
  const hostChain = $derived(selectedHostChain && allChains.includes(selectedHostChain) ? selectedHostChain : (allChains[0] ?? ""));

  async function ensureHosts(chain: string, componentRef: string): Promise<void> {
    if (!chain || hostsByChain[chain] || loadingHosts[chain]) return;
    loadingHosts = { ...loadingHosts, [chain]: true };
    try {
      const lib = await library(chain);
      hostsByChain = { ...hostsByChain, [chain]: hostsOfComponent(lib, componentRef) };
    } finally {
      loadingHosts = { ...loadingHosts, [chain]: false };
    }
  }

  $effect(() => {
    const rel = currentRel;
    const componentRef = ref;
    if (!rel) return;
    let alive = true;
    void relationIndex(rel).then((idx) => {
      if (alive) relations = idx.get(componentRef) ?? [];
    });
    return () => {
      alive = false;
    };
  });

  $effect(() => {
    const chain = hostChain;
    const componentRef = ref;
    if (!chain) return;
    void ensureHosts(chain, componentRef);
  });

  /** Fast initial load: only `forms/*.json.gz` (~20 KB total) and the reference glyph. Pure (no state writes). */
  async function loadFast(rel: Release): Promise<{ chosen: ChosenEntry[]; reference: Drawn | null; chains: string[] }> {
    const chains = chainFonts(rel).map((c) => c.chain);
    const [chosenLists, reference] = await Promise.all([
      Promise.all(
        chains.map(async (chain) => {
          const file = await forms(chain);
          const perStyle = file?.styles?.[ref];
          if (perStyle && Object.keys(perStyle).length > 0) {
            const entries = Object.entries(perStyle).sort(([a], [b]) => (a === ref ? -1 : b === ref ? 1 : a.localeCompare(b)));
            return Promise.all(
              entries.map(async ([style, form]) => ({
                key: `${chain}|${style}`,
                chain,
                style: entries.length > 1 || style !== ref ? style : null,
                form,
                resolved: await resolveCut(form.cut),
              })),
            );
          }
          const form = file?.forms[ref];
          return form ? [{ key: chain, chain, style: null as string | null, form, resolved: await resolveCut(form.cut) }] : [];
        }),
      ),
      referenceGlyph(rel, ref),
    ]);
    return { chosen: chosenLists.flat(), reference, chains };
  }

  /** On-demand load of `library/<chain>.json.gz` cut tiles for one chain. */
  async function loadChainLibrary(chain: string): Promise<void> {
    if (loadingChain[chain] || loadedLibraries[chain]) return;
    loadingChain = { ...loadingChain, [chain]: true };
    try {
      const [formFile, file] = await Promise.all([forms(chain), library(chain)]);
      const formStyleCount = Object.keys(formFile?.styles?.[ref] ?? {}).length;
      const perStyle = file?.byStyle?.[ref];
      let entries: LibraryEntry[] = [];
      if (perStyle && Object.keys(perStyle).length > 0) {
        const sorted = Object.entries(perStyle)
          .sort(([a], [b]) => (a === ref ? -1 : b === ref ? 1 : a.localeCompare(b)))
          .filter(([, byPlace]) => Object.keys(byPlace).length > 0);
        entries = sorted.map(([style, byPlace]) => ({
          key: `${chain}|${style}`,
          label: sorted.length > 1 || style !== ref || formStyleCount > 1 ? `${chain} · ${componentText(style)}` : chain,
          byPlace,
        }));
      } else {
        const byPlace = file?.library[ref] ?? {};
        if (Object.keys(byPlace).length) entries = [{ key: chain, label: chain, byPlace }];
      }
      loadedLibraries = { ...loadedLibraries, [chain]: entries };
    } finally {
      loadingChain = { ...loadingChain, [chain]: false };
    }
  }

  const placeOrder = (place: string): number => {
    const i = PLACES.indexOf(place);
    return i < 0 ? PLACES.length : i;
  };

  const activeHosts = $derived<HostChar[]>(hostsByChain[hostChain] ?? []);
  const hostPlaceCounts = $derived.by(() => {
    const counts = new Map<string, number>();
    for (const h of activeHosts) {
      for (const p of h.places) counts.set(p, (counts.get(p) ?? 0) + 1);
    }
    return [...counts.entries()].sort(([a], [b]) => placeOrder(a) - placeOrder(b) || a.localeCompare(b));
  });
  const filteredHosts = $derived(hostPlace === "all" ? activeHosts : activeHosts.filter((h) => h.places.includes(hostPlace)));
  const lastHostPage = $derived(Math.max(Math.ceil(filteredHosts.length / HOSTS_PAGE) - 1, 0));
  const clampedHostPage = $derived(Math.min(hostPage, lastHostPage));
  const pagedHosts = $derived(filteredHosts.slice(clampedHostPage * HOSTS_PAGE, (clampedHostPage + 1) * HOSTS_PAGE));

  const selector = $derived(refSelector(ref));
</script>

<div class="page-head">
  <h1 class="name"><ComponentLabel {ref} plain /></h1>
  <span class="ui-chip mono">{ref}</span>
  {#if selector}
    <a class="ui-button" href={routeHref({ name: "char", id: selector })}>{t("component.asChar")}<Icon name="arrow-right" size={16} /></a>
  {/if}
  <Help>
    <p>{t("help.component.forms")}</p>
    <p>{t("help.component.library")}</p>
  </Help>
</div>

<ReleaseGate>
  {#snippet children(rel)}
    {#await loadFast(rel)}
      <Loading />
    {:then data}
      {#if !data.chosen.length && !data.reference && !activeHosts.length && !loadingHosts[hostChain] && relations !== null && !relations.length}
        <div class="empty-note">{t("component.none")}</div>
      {/if}

      {#if data.chosen.length}
        <section class="section">
          <h2>{t("component.forms")}</h2>
          <div class="forms">
            {#each data.chosen as { key, chain, style, form, resolved } (key)}
              <div class="ui-card form">
                <div class="row">
                  <h3>{chain}</h3>
                  {#if style}<span class="ui-chip"><ComponentLabel ref={style} plain /></span>{/if}
                  <span class="ui-chip" data-variant="accent">{t(`basis.${form.basis}`)}</span>
                </div>
                {#if resolved}<div class="alone"><CutTile {resolved} alone caption={false} /></div>{/if}
                <dl class="facts">
                  {#if form.hosts !== undefined}<dt>{t("component.hosts")}</dt><dd class="num">{n(form.hosts)}</dd>{/if}
                  {#if resolved}<dt>{t("component.host")}</dt><dd><a href={charHref(resolved.selector, resolved.font)}><Glyph selector={resolved.selector} /> <span class="mono">{resolved.selector}</span></a></dd>{/if}
                </dl>
                {#if resolved?.glyph}
                  {@const glyph = resolved.glyph}
                  {@const cut = resolved.cut}
                  <div class="actions">
                    <CopySvgButton
                      label={t("action.copySvg")}
                      text={() => buildStandaloneSvg({ glyph, contours: cut.contours, outline: cut.outline, box: cut.box, crop: true })}
                    />
                    <button
                      type="button"
                      class="ui-button"
                      aria-label={t("action.downloadSvg")}
                      title={t("action.downloadSvg")}
                      onclick={() => downloadSvg(buildStandaloneSvg({ glyph, contours: cut.contours, outline: cut.outline, box: cut.box, crop: true }), `${ref.replace(/[:/]/g, "-")}-${chain}`)}
                    >
                      <Icon name="download" size={15} />
                    </button>
                  </div>
                {/if}
              </div>
            {/each}
          </div>
        </section>
      {/if}

      {#if data.reference}
        {@const refGlyph = data.reference.glyph}
        <section class="section">
          <h2>{t("component.reference")}</h2>
          <div class="ref">
            <div class="plain"><GlyphSvg glyph={refGlyph} label={componentText(ref)} /></div>
            <div class="stack">
              <a href={routeHref({ name: "font", id: data.reference.font })}>{fontOf(rel, data.reference.font)?.name ?? data.reference.font}</a>
              <span class="mono muted">{data.reference.selector}</span>
              <div class="actions">
                <CopySvgButton label={t("action.copySvg")} text={() => buildStandaloneSvg({ glyph: refGlyph, crop: false })} />
                <button
                  type="button"
                  class="ui-button"
                  aria-label={t("action.downloadSvg")}
                  title={t("action.downloadSvg")}
                  onclick={() => downloadSvg(buildStandaloneSvg({ glyph: refGlyph, crop: false }), `${ref.replace(/[:/]/g, "-")}-ref`)}
                >
                  <Icon name="download" size={15} />
                </button>
              </div>
            </div>
          </div>
        </section>
      {/if}

      {#if data.chains.length}
        <section class="section">
          <div class="section-head">
            <h2>{t("component.containing")}</h2>
            {#if !loadingHosts[hostChain]}
              <span class="ui-chip num">{n(filteredHosts.length)}</span>
            {/if}
            {#if data.chains.length > 1}
              <div class="chain-pick">
                <Segmented
                  label={t("home.chains")}
                  value={hostChain}
                  options={data.chains.map((c) => ({ value: c, label: c }))}
                  onchange={(v) => {
                    selectedHostChain = v;
                    hostPlace = "all";
                    hostPage = 0;
                  }}
                />
              </div>
            {/if}
          </div>

          {#if loadingHosts[hostChain]}
            <Loading />
          {:else if !activeHosts.length}
            <p class="muted">{t("component.noContaining", { chain: hostChain })}</p>
          {:else}
            {#if hostPlaceCounts.length > 1}
              <div class="row places" role="group" aria-label={t("component.containing")}>
                <button
                  type="button"
                  class="ui-chip"
                  data-interactive
                  aria-pressed={hostPlace === "all"}
                  data-variant={hostPlace === "all" ? "selected" : undefined}
                  onclick={() => {
                    hostPlace = "all";
                    hostPage = 0;
                  }}
                >
                  {t("filter.all")} <span class="num">{n(activeHosts.length)}</span>
                </button>
                {#each hostPlaceCounts as [place, count] (place)}
                  <button
                    type="button"
                    class="ui-chip"
                    data-interactive
                    aria-pressed={hostPlace === place}
                    data-variant={hostPlace === place ? "selected" : undefined}
                    onclick={() => {
                      hostPlace = place;
                      hostPage = 0;
                    }}
                  >
                    <span class="mono">{place}</span> <span class="num">{n(count)}</span>
                  </button>
                {/each}
              </div>
            {/if}

            <div class="host-grid">
              {#each pagedHosts as item (item.selector)}
                <a class="host-tile" href={charHref(item.selector, item.font)} title={`${item.selector} (${item.places.join(", ")})`}>
                  <span class="host-glyph"><Glyph selector={item.selector} /></span>
                  <span class="host-meta">
                    <span class="mono muted">{item.selector.replace(/^U\+/, "")}</span>
                    {#if item.places.length}
                      <span class="mono muted">{item.places[0]}</span>
                    {/if}
                  </span>
                </a>
              {/each}
            </div>

            {#if lastHostPage > 0}
              <div class="row pager">
                <button type="button" class="ui-button" data-size="icon" aria-label={t("pager.previous")} disabled={clampedHostPage === 0} onclick={() => (hostPage = clampedHostPage - 1)}>
                  <Icon name="left" />
                </button>
                <span class="num muted">
                  {t("pager.range", {
                    from: n(clampedHostPage * HOSTS_PAGE + 1),
                    to: n(Math.min((clampedHostPage + 1) * HOSTS_PAGE, filteredHosts.length)),
                    total: n(filteredHosts.length),
                  })}
                </span>
                <button type="button" class="ui-button" data-size="icon" aria-label={t("pager.next")} disabled={clampedHostPage >= lastHostPage} onclick={() => (hostPage = clampedHostPage + 1)}>
                  <Icon name="right" />
                </button>
              </div>
            {/if}
          {/if}
        </section>

        <section class="section">
          <div class="section-head">
            <h2>{t("component.library")}</h2>
            <div class="row">
              {#each data.chains as chain (chain)}
                {#if !loadedLibraries[chain]}
                  <button type="button" class="ui-button" aria-busy={loadingChain[chain]} disabled={loadingChain[chain]} onclick={() => void loadChainLibrary(chain)}>
                    <Icon name="layers" size={15} />
                    {t("component.loadLibrary", { chain })}
                  </button>
                {/if}
              {/each}
            </div>
          </div>
          {#each data.chains as chain (chain)}
            {#if loadingChain[chain]}
              <Loading />
            {:else if loadedLibraries[chain]}
              {#each loadedLibraries[chain] as { key, label, byPlace } (key)}
                <LibrarySection chain={label} {byPlace} />
              {:else}
                <p class="muted">{t("component.noLibraryForChain", { chain })}</p>
              {/each}
            {/if}
          {/each}
        </section>
      {/if}

      {#if relations && relations.length}
        <section class="section">
          <h2>{t("component.equivalents")}</h2>
          <div class="scroll-x">
            <table class="data stack-sm">
              <thead>
                <tr><th>{t("relation.relation")}</th><th>{t("relation.other")}</th><th>{t("relation.basis")}</th><th>{t("relation.tier")}</th><th>{t("count.source")}</th></tr>
              </thead>
              <tbody>
                {#each relations as r (r.source + r.component + r.target)}
                  {@const other = r.component === ref ? r.target : r.component}
                  <tr>
                    <td data-label={t("relation.relation")}>{tx(`relation.${r.relation}`)}</td>
                    <td data-label={t("relation.other")}><ComponentLabel ref={other} /></td>
                    <td class="basis" data-label={t("relation.basis")}>{r.basis}</td>
                    <td data-label={t("relation.tier")}><span class="ui-chip" data-variant={r.tier === "source" ? "accent" : undefined}>{tx(`tier.${r.tier}`)}</span></td>
                    <td class="mono" data-label={t("count.source")}>{r.source}</td>
                  </tr>
                {/each}
              </tbody>
            </table>
          </div>
        </section>
      {/if}
    {/await}
  {/snippet}
</ReleaseGate>

<style>
  .name {
    font-size: var(--ui-text-2xl);
    line-height: 1;
  }
  .ref {
    display: flex;
    align-items: flex-end;
    gap: var(--ui-space-xl);
  }
  .plain {
    inline-size: 160px;
    padding: var(--ui-space-sm);
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-lg);
    background: var(--ui-color-surface);
  }
  .stack {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-xs);
  }
  .forms {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 240px), 1fr));
    gap: var(--ui-space-xl);
  }
  .form {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-md);
  }
  .alone {
    inline-size: min(100%, 160px);
  }
  .facts {
    display: grid;
    grid-template-columns: max-content minmax(0, 1fr);
    gap: var(--ui-space-2xs) var(--ui-space-lg);
    margin: 0;
    font-size: var(--ui-text-sm);
  }
  .facts dt {
    color: var(--ui-color-ink-muted);
  }
  .facts dd {
    margin: 0;
  }
  .actions {
    display: flex;
    align-items: center;
    gap: var(--ui-space-xs);
    margin-block-start: auto;
  }
  .chain-pick {
    margin-inline-start: auto;
  }
  .places {
    flex-wrap: wrap;
  }
  .host-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(84px, 1fr));
    gap: var(--ui-space-xs);
  }
  .host-tile {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: var(--ui-space-2xs);
    padding: var(--ui-space-sm) var(--ui-space-xs);
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-md);
    background: var(--ui-color-surface);
    color: var(--ui-color-ink);
    text-decoration: none;
    transition: border-color var(--ui-duration-fast) var(--ui-ease), background-color var(--ui-duration-fast) var(--ui-ease);
  }
  .host-tile:hover {
    border-color: var(--ui-color-border-strong);
    background: var(--ui-color-surface-hover);
  }
  .host-glyph {
    font-size: var(--ui-text-2xl);
    line-height: 1.15;
  }
  .host-meta {
    display: flex;
    align-items: center;
    gap: var(--ui-space-2xs);
    font-size: var(--ui-text-2xs);
  }
  .pager {
    justify-content: center;
  }
  .basis {
    max-inline-size: 60ch;
  }
  @media (max-width: 639px) {
    .stack-sm :global(thead) {
      display: none;
    }
    .stack-sm :global(tr),
    .stack-sm :global(td) {
      display: block;
    }
    .stack-sm :global(tr) {
      padding-block: var(--ui-space-sm);
      border-block-end: 1px solid var(--ui-color-border);
    }
    .stack-sm :global(td) {
      display: grid;
      grid-template-columns: 7rem minmax(0, 1fr);
      gap: var(--ui-space-md);
      border: 0;
      padding-block: var(--ui-space-2xs);
    }
    .stack-sm :global(td)::before {
      content: attr(data-label);
      color: var(--ui-color-ink-muted);
    }
    .basis {
      max-inline-size: none;
    }
  }
</style>
