<script lang="ts">
  // Copy button following modern-web-guidance `copy-button`:
  // - live region (role="status") outside the button, shown/hidden with opacity (not display/visibility)
  // - never disables the button while showing feedback
  // - VoiceOver repeated-announcement guard via trailing NBSP
  import { t } from "../lib/i18n.svelte.ts";
  import Icon from "./Icon.svelte";

  let {
    text,
    label,
    compact = false,
  }: {
    text: () => string;
    label: string;
    compact?: boolean;
  } = $props();

  let status = $state<"idle" | "copied" | "failed">("idle");
  let announcement = $state("");
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lastAnnouncement = "";

  async function onCopy(): Promise<void> {
    const value = text();
    if (!value) return;
    clearTimeout(timer);
    status = "idle";
    let ok = false;
    try {
      await navigator.clipboard.writeText(value);
      ok = true;
    } catch {
      ok = false;
    }
    status = ok ? "copied" : "failed";
    let msg = ok ? t("action.copied") : t("action.copyFailed");
    if (msg === lastAnnouncement) msg += "\u00A0";
    lastAnnouncement = msg;
    announcement = "";
    requestAnimationFrame(() => {
      announcement = msg;
    });
    timer = setTimeout(() => {
      status = "idle";
      announcement = "";
    }, 2000);
  }
</script>

<span class="copy">
  <button
    type="button"
    class="ui-button copy-btn"
    data-size={compact ? "sm" : undefined}
    data-copied={status === "copied" ? "" : undefined}
    data-failed={status === "failed" ? "" : undefined}
    aria-label={compact ? label : undefined}
    title={label}
    onclick={() => void onCopy()}
  >
    <Icon name={status === "copied" ? "check" : "copy"} size={15} />
    {#if !compact}<span>{label}</span>{/if}
  </button>
  <span class="tip" class:show={status !== "idle"} role="status">{announcement}</span>
</span>

<style>
  .copy {
    position: relative;
    display: inline-flex;
    align-items: center;
  }
  .copy-btn {
    min-inline-size: 28px;
    min-block-size: 28px;
  }
  .copy-btn[data-copied] {
    border-color: var(--ui-color-accent);
    color: var(--ui-color-accent);
  }
  .copy-btn[data-failed] {
    border-color: var(--ui-color-danger);
    color: var(--ui-color-danger);
  }
  .tip {
    position: absolute;
    inset-block-end: calc(100% + 6px);
    inset-inline-end: 0;
    padding: 2px 8px;
    border: 1px solid var(--ui-color-border);
    border-radius: var(--ui-radius-sm);
    background: var(--ui-color-surface);
    color: var(--ui-color-ink);
    font-size: var(--ui-text-xs);
    white-space: nowrap;
    box-shadow: var(--ui-shadow-1);
    opacity: 0;
    pointer-events: none;
    transition: opacity var(--ui-duration-fast) var(--ui-ease);
  }
  .tip.show {
    opacity: 1;
  }
  @media (prefers-reduced-motion: reduce) {
    .tip {
      transition: opacity 0.01ms;
    }
  }
</style>
