<script lang="ts">
  // The page header: brand, global jump search (press `/` anywhere), and language/theme controls.
  import { knownComponents } from "../lib/components.ts";
  import { release, type Release } from "../lib/data.ts";
  import { locale, LOCALES, setLocale, t, type Locale } from "../lib/i18n.svelte.ts";
  import { go, nav } from "../lib/nav.svelte.ts";
  import { routeHref, type Route } from "../lib/router.ts";
  import { search, type Hit } from "../lib/search.ts";
  import { applyTheme, storedTheme, type Theme } from "../lib/theme.ts";
  import Brand from "./Brand.svelte";
  import ComponentLabel from "./ComponentLabel.svelte";
  import Glyph from "./Glyph.svelte";
  import Icon from "./Icon.svelte";
  import MenuSelect from "./MenuSelect.svelte";
  import ThemeSwitch from "./ThemeSwitch.svelte";

  let theme = $state<Theme>(storedTheme());
  let drawer: HTMLDialogElement | null = $state(null);
  let searchInput: HTMLInputElement | null = $state(null);
  let query = $state("");
  let open = $state(false);
  let activeIndex = $state(0);
  let rel = $state<Release | null>(null);
  let components = $state<ReadonlySet<string>>(new Set());
  let loadingContext = false;

  const pages: { route: Route; label: () => string; icon: string }[] = [
    { route: { name: "home" }, label: () => t("nav.library"), icon: "grid" },
  ];

  const secondaryPages: { route: Route; label: () => string; icon: string }[] = [
    { route: { name: "skipped" }, label: () => t("nav.skipped"), icon: "list" },
    { route: { name: "review" }, label: () => t("nav.review"), icon: "check" },
  ];

  const current = (route: Route): boolean => {
    const here = nav.route.name;
    if (route.name === "home") return here === "home" || here === "char" || here === "component" || here === "font";
    return here === route.name;
  };

  function ensureSearchData(): void {
    if (loadingContext) return;
    loadingContext = true;
    void release()
      .then(async (r) => {
        rel = r;
        components = await knownComponents(r);
      })
      .catch(() => {
        loadingContext = false;
      });
  }

  const hits = $derived<Hit[]>(query.trim() ? search(query, { fonts: rel?.fonts.fonts ?? [], components }) : []);

  const hitHref = (hit: Hit): string =>
    hit.kind === "char"
      ? routeHref({ name: "char", id: hit.id })
      : hit.kind === "component"
        ? routeHref({ name: "component", ref: hit.ref })
        : routeHref({ name: "font", id: hit.id });

  const hitKey = (hit: Hit): string => hit.kind + (hit.kind === "component" ? hit.ref : hit.id);

  function jump(hit: Hit): void {
    query = "";
    open = false;
    activeIndex = 0;
    searchInput?.blur();
    go(hitHref(hit));
  }

  function onGlobalKey(event: KeyboardEvent): void {
    const target = event.target as HTMLElement | null;
    if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey && !target?.closest("input, textarea, [contenteditable]")) {
      event.preventDefault();
      ensureSearchData();
      searchInput?.focus();
      searchInput?.select();
    }
  }

  function onSearchKey(event: KeyboardEvent): void {
    if (event.key === "Escape") {
      open = false;
      searchInput?.blur();
      return;
    }
    if (!hits.length) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      open = true;
      activeIndex = (activeIndex + 1) % hits.length;
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      open = true;
      activeIndex = (activeIndex - 1 + hits.length) % hits.length;
    } else if (event.key === "Enter") {
      event.preventDefault();
      const target = hits[Math.min(activeIndex, hits.length - 1)];
      if (target) jump(target);
    }
  }

  const choose = (value: string): void => setLocale(value as Locale);
  const closeOnBackdrop = (event: MouseEvent): void => {
    if (event.target === drawer) drawer?.close();
  };
</script>

<svelte:window onkeydown={onGlobalKey} />

<header class="bar">
  <a class="brand" href="/" aria-label={t("app.title")}>
    <Brand />
    <span class="name">{t("app.title")}</span>
  </a>

  <nav class="links" aria-label={t("nav.label")}>
    {#each pages as page (page.route.name)}
      <a class="link" href={routeHref(page.route)} aria-current={current(page.route) ? "page" : undefined}>{page.label()}</a>
    {/each}
  </nav>

  <div class="search-wrap" onfocusout={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) open = false; }}>
    <div class="search-box">
      <Icon name="search" size={16} />
      <input
        bind:this={searchInput}
        class="search-input"
        type="search"
        bind:value={query}
        placeholder={t("home.placeholder")}
        aria-label={t("home.search")}
        autocomplete="off"
        spellcheck={false}
        onfocus={() => {
          ensureSearchData();
          open = true;
        }}
        oninput={() => {
          ensureSearchData();
          open = true;
          activeIndex = 0;
        }}
        onkeydown={onSearchKey}
      />
      {#if !query}
        <kbd class="kbd" aria-hidden="true">/</kbd>
      {/if}
    </div>
    {#if open && query.trim()}
      <ul class="ui-list dropdown" role="listbox" aria-label={t("home.results")}>
        {#each hits as hit, i (hitKey(hit))}
          <li role="option" aria-selected={i === activeIndex}>
            <a
              class="ui-list-row"
              class:active={i === activeIndex}
              data-interactive
              href={hitHref(hit)}
              onclick={(e) => {
                e.preventDefault();
                jump(hit);
              }}
            >
              <span class="ui-chip">{t(`kind.${hit.kind}`)}</span>
              {#if hit.kind === "char"}
                <span class="big"><Glyph selector={hit.id} text={hit.text} /></span>
                <span class="mono muted">{hit.id}</span>
              {:else if hit.kind === "component"}
                <span class="big"><ComponentLabel ref={hit.ref} text={hit.text} plain /></span>
                <span class="mono muted">{hit.ref}</span>
              {:else}
                <span>{hit.name}</span>
                <span class="mono muted">{hit.id}</span>
              {/if}
            </a>
          </li>
        {:else}
          <li class="ui-empty">{t("home.none")}</li>
        {/each}
      </ul>
    {/if}
  </div>

  <div class="end">
    <MenuSelect
      label={t("nav.language")}
      value={locale()}
      options={LOCALES.map(([value, label]) => ({ value, label }))}
      onchange={choose}
      icon="globe"
      compact
      align="end"
    />
    <ThemeSwitch
      {theme}
      label={t("nav.theme")}
      labels={{ system: t("theme.system"), light: t("theme.light"), dark: t("theme.dark") }}
      onchange={(next) => {
        theme = next;
        applyTheme(next);
      }}
    />
    <button type="button" class="ui-button menu-button" data-size="icon" aria-label={t("nav.menu")} aria-haspopup="dialog" onclick={() => drawer?.showModal()}>
      <Icon name="menu" />
    </button>
  </div>
</header>

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
<dialog bind:this={drawer} class="drawer" aria-label={t("nav.menu")} onclick={closeOnBackdrop}>
  <div class="sheet">
    <div class="sheet-head">
      <span class="sheet-title"><Brand size={24} />{t("app.title")}</span>
      <button type="button" class="ui-button" data-variant="quiet" data-size="icon" aria-label={t("nav.close")} onclick={() => drawer?.close()}><Icon name="close" /></button>
    </div>
    <nav class="sheet-links" aria-label={t("nav.label")}>
      {#each [...pages, ...secondaryPages] as page (page.route.name)}
        <a class="ui-menu-item" href={routeHref(page.route)} aria-current={current(page.route) ? "page" : undefined} onclick={() => drawer?.close()}>
          <Icon name={page.icon} size={18} />{page.label()}
        </a>
      {/each}
    </nav>
  </div>
</dialog>

<style>
  .bar {
    display: flex;
    align-items: center;
    gap: var(--ui-space-lg);
    padding: var(--ui-space-sm) var(--ui-space-xl);
    border-block-end: 1px solid var(--ui-color-border);
    background: var(--ui-color-surface);
  }
  .brand {
    display: flex;
    flex: none;
    align-items: center;
    gap: var(--ui-space-sm);
    color: var(--ui-color-ink);
    font-weight: var(--ui-weight-bold);
    font-size: var(--ui-text-lg);
    text-decoration: none;
    white-space: nowrap;
  }
  .links {
    display: flex;
    gap: var(--ui-space-2xs);
  }
  .link {
    padding: var(--ui-space-xs) var(--ui-space-md);
    border-radius: var(--ui-radius-md);
    color: var(--ui-color-ink-muted);
    font-size: var(--ui-text-md);
    font-weight: var(--ui-weight-medium);
    text-decoration: none;
    white-space: nowrap;
  }
  .link:hover {
    background: var(--ui-color-surface-hover);
    color: var(--ui-color-ink);
  }
  .link[aria-current="page"] {
    background: var(--ui-color-accent-soft);
    color: var(--ui-color-accent);
  }
  .search-wrap {
    position: relative;
    flex: 1 1 280px;
    max-inline-size: 460px;
    min-inline-size: 0;
  }
  .search-box {
    display: flex;
    align-items: center;
    gap: var(--ui-space-xs);
    padding-inline: var(--ui-space-sm);
    block-size: 36px;
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-md);
    background: var(--ui-color-surface-sunken);
    color: var(--ui-color-ink-muted);
  }
  .search-box:focus-within {
    border-color: var(--ui-color-accent);
    box-shadow: 0 0 0 2px var(--ui-color-accent-soft);
  }
  .search-input {
    flex: 1;
    min-inline-size: 0;
    border: 0;
    background: transparent;
    color: var(--ui-color-ink);
    font-family: var(--ids-font);
    font-size: var(--ui-text-md);
    outline: none;
  }
  .search-input::placeholder {
    color: var(--ui-color-ink-muted);
  }
  .kbd {
    flex: none;
    padding: 1px 6px;
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-xs);
    background: var(--ui-color-surface);
    color: var(--ui-color-ink-muted);
    font-family: var(--ui-font-mono);
    font-size: var(--ui-text-xs);
    line-height: 1.4;
  }
  .dropdown {
    position: absolute;
    inset-block-start: calc(100% + 4px);
    inset-inline: 0;
    z-index: 40;
    max-block-size: min(420px, 65dvh);
    overflow-y: auto;
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-md);
    background: var(--ui-color-surface);
    box-shadow: var(--ui-shadow-2);
  }
  .dropdown .ui-list-row.active {
    background: var(--ui-color-surface-hover);
  }
  .big {
    font-size: var(--ui-text-xl);
    line-height: 1;
  }
  .end {
    display: flex;
    flex: none;
    align-items: center;
    gap: var(--ui-space-sm);
    margin-inline-start: auto;
  }
  .menu-button {
    display: none;
  }
  .drawer {
    inline-size: min(320px, calc(100vw - 48px));
    max-inline-size: none;
    block-size: 100dvh;
    max-block-size: none;
    margin: 0;
    padding: 0;
    border: 0;
    border-inline-end: 1px solid var(--ui-color-border);
    background: var(--ui-color-surface);
    color: var(--ui-color-ink);
    box-shadow: var(--ui-shadow-2);
    overflow-y: auto;
  }
  .drawer::backdrop {
    background: var(--ui-color-overlay);
  }
  .sheet {
    display: flex;
    flex-direction: column;
    gap: var(--ui-space-md);
    padding: var(--ui-space-md);
  }
  .sheet-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding-inline-start: var(--ui-space-sm);
  }
  .sheet-title {
    display: flex;
    align-items: center;
    gap: var(--ui-space-sm);
    font-weight: var(--ui-weight-bold);
  }
  .sheet-links {
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  @media (max-width: 719px) {
    .links {
      display: none;
    }
    .menu-button {
      display: inline-flex;
    }
    .bar {
      flex-wrap: wrap;
      gap: var(--ui-space-sm);
      padding-inline: var(--ui-space-md);
    }
    .search-wrap {
      order: 3;
      flex: 1 0 100%;
      max-inline-size: none;
    }
    .kbd {
      display: none;
    }
  }
  @media (max-width: 479px) {
    .name {
      display: none;
    }
    .end {
      gap: var(--ui-space-xs);
    }
  }
</style>
