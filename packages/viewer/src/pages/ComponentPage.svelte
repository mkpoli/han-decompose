<script lang="ts">
  import { referenceGlyph, relationIndex } from "../lib/components.ts";
  import { chainFonts, fontOf, forms, library, resolveCut, type Release } from "../lib/data.ts";
  import { n, t, tx } from "../lib/i18n.svelte.ts";
  import { componentText, refSelector } from "../lib/ids.ts";
  import { charHref, routeHref } from "../lib/router.ts";
  import ComponentLabel from "../ui/ComponentLabel.svelte";
  import CutTile from "../ui/CutTile.svelte";
  import GlyphSvg from "../ui/GlyphSvg.svelte";
  import Help from "../ui/Help.svelte";
  import Icon from "../ui/Icon.svelte";
  import LibrarySection from "../ui/LibrarySection.svelte";
  import Loading from "../ui/Loading.svelte";
  import ReleaseGate from "../ui/ReleaseGate.svelte";
  import Glyph from "../ui/Glyph.svelte";

  let { ref }: { ref: string } = $props();

  async function load(rel: Release) {
    const chains = chainFonts(rel).map((c) => c.chain);
    const [chosenLists, libraryLists, relations, reference] = await Promise.all([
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
      Promise.all(
        chains.map(async (chain) => {
          const [formFile, file] = await Promise.all([forms(chain), library(chain)]);
          const formStyleCount = Object.keys(formFile?.styles?.[ref] ?? {}).length;
          const perStyle = file?.byStyle?.[ref];
          if (perStyle && Object.keys(perStyle).length > 0) {
            const entries = Object.entries(perStyle)
              .sort(([a], [b]) => (a === ref ? -1 : b === ref ? 1 : a.localeCompare(b)))
              .filter(([, byPlace]) => Object.keys(byPlace).length > 0);
            return entries.map(([style, byPlace]) => ({
              key: `${chain}|${style}`,
              label: entries.length > 1 || style !== ref || formStyleCount > 1 ? `${chain} · ${componentText(style)}` : chain,
              byPlace,
            }));
          }
          const byPlace = file?.library[ref] ?? {};
          return Object.keys(byPlace).length ? [{ key: chain, label: chain, byPlace }] : [];
        }),
      ),
      relationIndex(rel).then((index) => index.get(ref) ?? []),
      referenceGlyph(rel, ref),
    ]);
    return { chosen: chosenLists.flat(), libraries: libraryLists.flat(), relations, reference };
  }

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
    {#await load(rel)}
      <Loading />
    {:then data}
      {#if !data.chosen.length && !data.libraries.length && !data.relations.length && !data.reference}
        <div class="empty-note">{t("component.none")}</div>
      {/if}

      {#if data.reference}
        <section class="section">
          <h2>{t("component.reference")}</h2>
          <div class="ref">
            <div class="plain"><GlyphSvg glyph={data.reference.glyph} label={componentText(ref)} /></div>
            <div class="stack">
              <a href={routeHref({ name: "font", id: data.reference.font })}>{fontOf(rel, data.reference.font)?.name ?? data.reference.font}</a>
              <span class="mono muted">{data.reference.selector}</span>
            </div>
          </div>
        </section>
      {/if}

      {#if data.chosen.length}
        <section class="section">
          <h2>{t("component.forms")}</h2>
          <div class="forms">
            {#each data.chosen as { key, chain, style, form, resolved } (key)}
              {#if form}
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
                </div>
              {/if}
            {/each}
          </div>
        </section>
      {/if}

      {#if data.libraries.length}
        <section class="section">
          <h2>{t("component.library")}</h2>
          {#each data.libraries as { key, label, byPlace } (key)}
            <LibrarySection chain={label} {byPlace} />
          {/each}
        </section>
      {/if}

      {#if data.relations.length}
        <section class="section">
          <h2>{t("component.equivalents")}</h2>
          <div class="scroll-x">
            <table class="data stack-sm">
              <thead>
                <tr><th>{t("relation.relation")}</th><th>{t("relation.other")}</th><th>{t("relation.basis")}</th><th>{t("relation.tier")}</th><th>{t("count.source")}</th></tr>
              </thead>
              <tbody>
                {#each data.relations as r (r.source + r.component + r.target)}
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
    gap: var(--ui-space-2xs);
  }
  .forms {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(min(100%, 220px), 1fr));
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
