<script lang="ts">
  import { Alert, Badge, Button, ChoiceCards, Form, FormField, Panel, Select, Tabs } from '@service-unavailable/ui';
  import { api, ApiError } from '../api';
  import { apiMessage, locale, t } from '../i18n.svelte';
  import { money, num } from '../format';
  import Modal from '../Modal.svelte';
  import type { Catalog, Game } from '../types';

  type Offer = { id: string; name: string; market: string; bot: boolean };
  type Outgoing = { id: string; name: string; starts_at: string; ends_at: string; price: number; status: string };
  type Status = { window: number; refresh_at: string; protected_until: string; available: boolean; offers: Offer[]; outgoing: Outgoing[] };
  type Quote = { window: number; starts_at: string; ends_at: string; price: number; synthetic_rps: number };

  let { game, catalog, link }: { game: Game; catalog: Catalog; link: (section: 'monitor' | 'build') => string } = $props();
  let data = $state<Status>();
  let selected = $state('');
  let intensity = $state('medium');
  let duration = $state('40');
  let tab = $state('targets');
  let busy = $state(false);
  let error = $state('');
  let quote = $state<Quote>();
  let requestId = $state('');
  const target = $derived(data?.offers.find((offer) => offer.id === selected));
  const protection = $derived(Boolean(data && game.processed_through && data.protected_until > game.processed_through));
  const attacks = $derived(game.incidents.filter((incident) => incident.title === 'Suspected DDoS attack'));

  function time(stamp: string) {
    return new Intl.DateTimeFormat(locale(), { dateStyle: 'short', timeStyle: 'short' }).format(new Date(stamp));
  }

  async function load() {
    try {
      data = await api<Status>(`/${game.id}/operations`);
      if (!data.offers.some((offer) => offer.id === selected)) selected = data.offers[0]?.id ?? '';
    } catch (reason) { error = apiMessage(reason); }
  }

  $effect(() => {
    // The live snapshot advances the journal and the five-hour offer window.
    game.processed_through;
    void load();
  });

  function parameters() {
    return { offer_id: target?.id, intensity, duration_minutes: Number(duration) };
  }

  async function getQuote(event: SubmitEvent) {
    event.preventDefault();
    if (!target || busy) return;
    busy = true;
    error = '';
    try {
      quote = await api<Quote>(`/${game.id}/operations/quote`, 'POST', parameters());
      requestId = crypto.randomUUID();
    } catch (reason) { error = apiMessage(reason); }
    finally { busy = false; }
  }

  async function pay() {
    if (!quote || !target || busy) return;
    busy = true;
    error = '';
    try {
      await api<Outgoing>(`/${game.id}/operations`, 'POST', {
        ...parameters(), window: quote.window, expected_price: quote.price,
        expected_start: quote.starts_at, request_id: requestId
      });
      quote = undefined;
      await load();
      tab = 'journal';
    } catch (reason) {
      error = apiMessage(reason);
      if (reason instanceof ApiError && reason.status < 500) quote = undefined;
      await load();
    } finally { busy = false; }
  }
</script>

<main class="operations stack">
  <div><h1>{t('Operations')}</h1><p class="muted">{t('Choose a company and configure a DDoS attack.')}</p></div>
  {#if attacks.some((incident) => incident.active)}
    <Alert tone="warning" title={t('Suspected DDoS attack')}>
      <div class="row wrap">
        <span>{t('Monitoring detected unusual inbound traffic.')}</span>
        <Button href={link('monitor')}>{t('Open telemetry')}</Button>
        <Button href={link('build')}>{t('Configure protection')}</Button>
      </div>
    </Alert>
  {/if}
  {#if error && !quote}<Alert tone="danger" announce="assertive">{error}</Alert>{/if}
  <Tabs label={t('Operations')} items={[{ value: 'targets', label: t('Targets') }, { value: 'journal', label: t('Journal') }]} bind:value={tab}>
    {#snippet children(item)}
      {#if item.value === 'targets'}
        <div class="operation-grid">
          <Panel>
            {#snippet header()}
              <div class="row spread wrap"><h2>{t('Available targets')}</h2>
                {#if data}<small>{t('Next selection: {0}', [time(data.refresh_at)])}</small>{/if}
              </div>
            {/snippet}
            {#if !data}<p class="muted">{t('Loading…')}</p>
            {:else if protection}<p>{t('Startup protection ends {0}.', [time(data.protected_until)])}</p>
            {:else if !data.offers.length}<p>{t('No comparable companies are available in this window.')}</p>
            {:else}
              <ChoiceCards label={t('Choose a target')} options={data.offers.map((offer) => ({
                value: offer.id, label: offer.name, description: t(catalog.start_markets[offer.market] ?? offer.market),
                status: offer.bot ? t('Bot') : undefined
              }))} bind:value={selected} />
            {/if}
          </Panel>
          {#if target}
            <Panel>
              {#snippet header()}<h2>{t('DDoS attack')}</h2>{/snippet}
              <Form class="stack" onsubmit={getQuote}>
                <p>{target.name}</p>
                <FormField label={t('Intensity')}>
                  {#snippet children(field)}<Select {...field} bind:value={intensity} options={[
                    { value: 'low', label: t('Low') }, { value: 'medium', label: t('Moderate') }, { value: 'high', label: t('High') }
                  ]} />{/snippet}
                </FormField>
                <FormField label={t('Duration')}>
                  {#snippet children(field)}<Select {...field} bind:value={duration}
                    options={[20, 40, 60].map((value) => ({ value: String(value), label: t('{0} minutes', [num(value)]) }))} />{/snippet}
                </FormField>
                {#if !data?.available}<p class="muted">{t('The operation quota for this window is used.')}</p>{/if}
                <Button type="submit" variant="primary" disabled={busy || !data?.available}>{t('Review price')}</Button>
              </Form>
            </Panel>
          {/if}
        </div>
      {:else}
        <div class="operation-grid">
          <Panel>
            {#snippet header()}<h2>{t('Outgoing attacks')}</h2>{/snippet}
            {#if !data?.outgoing.length}<p class="muted">{t('No outgoing attacks.')}</p>{/if}
            <ul class="list">
              {#each data?.outgoing ?? [] as item (item.id)}
                <li class="row spread wrap"><span><strong>{item.name}</strong><br /><small>{time(item.starts_at)} – {time(item.ends_at)}</small></span>
                  <Badge>{t({ scheduled: 'Scheduled', active: 'Active', completed: 'Completed', refunded: 'Refunded' }[item.status] ?? item.status)} · {money(item.price)}</Badge>
                </li>
              {/each}
            </ul>
          </Panel>
          <Panel>
            {#snippet header()}<h2>{t('Detected attacks')}</h2>{/snippet}
            {#if !attacks.length}<p class="muted">{t('No attacks detected by your monitoring.')}</p>{/if}
            <ul class="list">
              {#each attacks as incident (incident.id)}
                <li class="row spread wrap"><span>{t(incident.title)}</span><Badge tone={incident.active ? 'warning' : 'neutral'}>{t(incident.active ? 'Active' : 'Resolved')}</Badge></li>
              {/each}
            </ul>
          </Panel>
        </div>
      {/if}
    {/snippet}
  </Tabs>
</main>

{#if quote && target}
  {@const reviewed = quote}
  <Modal title={t('Pay for the DDoS attack?')} subtitle={target.name} close={() => { if (!busy) quote = undefined; }}>
    <div class="stack">
      {#if error}<Alert tone="danger" announce="assertive">{error}</Alert>{/if}
      <dl class="stack">
        <div class="row spread wrap"><dt>{t('Simulated load')}</dt><dd>{t('{0} req/s', [num(quote.synthetic_rps)])}</dd></div>
        <div class="row spread wrap"><dt>{t('Starts at')}</dt><dd>{time(quote.starts_at)}</dd></div>
        <div class="row spread wrap"><dt>{t('Ends at')}</dt><dd>{time(quote.ends_at)}</dd></div>
        <div class="row spread wrap"><dt>{t('Balance after purchase')}</dt><dd>{money(game.balance - quote.price)}</dd></div>
      </dl>
    </div>
    {#snippet footer()}
      <div class="row spread wrap">
        <Button onclick={() => quote = undefined} disabled={busy}>{t('Cancel')}</Button>
        <Button variant="primary" onclick={pay} disabled={busy || game.balance < reviewed.price}>{t('Pay {0}', [money(reviewed.price)])}</Button>
      </div>
    {/snippet}
  </Modal>
{/if}

<style>
  .operations { padding: clamp(16px, 2vw, 30px); }
  .operation-grid { display: grid; gap: var(--sui-space-4); align-items: start; }
  @media (min-width: 920px) { .operation-grid { grid-template-columns: minmax(0, 1.25fr) minmax(0, 1fr); } }
  dl { margin: 0; }
</style>
