<script lang="ts" module>
  export type ChoiceCard = {
    value: string;
    label: string;
    description?: string;
    status?: string;
    disabled?: boolean;
  };
</script>

<script lang="ts">
  import type { Snippet } from 'svelte';

  let { label, options, value = $bindable(''), icon, help }: {
    label: string;
    options: readonly ChoiceCard[];
    value?: string;
    icon?: Snippet<[ChoiceCard]>;
    help?: Snippet<[ChoiceCard]>;
  } = $props();
  const group = $props.id();
</script>

<fieldset>
  <legend>{label}</legend>
  <div class="grid">
    {#each options as option (option.value)}
      <div class="card" class:selected={value === option.value}>
        <label>
          {#if icon}<span class="icon" aria-hidden="true">{@render icon(option)}</span>{/if}
          <span class="copy">
            <strong>{option.label}</strong>
            {#if option.description}<small>{option.description}</small>{/if}
            {#if option.status}<span class="status">{option.status}</span>{/if}
          </span>
          <input class="sui-focus" type="radio" name={group} value={option.value} bind:group={value} disabled={option.disabled} />
        </label>
        {#if help}{@render help(option)}{/if}
      </div>
    {/each}
  </div>
</fieldset>

<style>
  fieldset { border: 0; padding: 0; margin: 0; min-inline-size: 0; }
  legend { padding: 0; margin-block-end: var(--sui-space-3); color: var(--sui-muted); font: 500 .75rem var(--sui-mono); text-transform: uppercase; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 25rem), 1fr)); gap: var(--sui-space-4); }
  .card { display: flex; align-items: start; border: 1px solid var(--sui-border); border-radius: var(--sui-radius-panel); background: var(--sui-surface); color: var(--sui-text); min-inline-size: 0; }
  .card.selected { background: var(--sui-tint); border-color: var(--sui-primary); }
  .card:has(:focus-visible) { outline: var(--sui-focus); outline-offset: 3px; }
  label { flex: 1; display: flex; gap: var(--sui-space-3); align-items: start; min-block-size: var(--sui-target); padding: var(--sui-space-4); }
  input { flex: none; inline-size: 1rem; block-size: 1rem; margin: 0 0 0 auto; align-self: center; accent-color: var(--sui-primary); }
  label:has(:enabled) { cursor: pointer; }
  .copy { display: grid; gap: var(--sui-space-1); min-width: 0; overflow-wrap: anywhere; }
  strong { font-family: var(--sui-heading); }
  small, .status { color: var(--sui-muted); }
  .status { font: 500 .75rem var(--sui-mono); }
  .selected .status, .selected .icon { color: var(--sui-primary); }
  .icon { display: grid; place-items: center; flex: none; width: 2.75rem; height: 2.75rem; border-radius: var(--sui-radius); color: var(--sui-muted); background: var(--sui-inset); }
</style>
