<script lang="ts">
  import { onMount } from 'svelte';
  import { Alert, Button, Form, FormField, Panel, TextInput } from '@service-unavailable/ui';
  import { goto, replaceState } from '$app/navigation';
  import { page } from '$app/state';
  import { accountApi, type Account, type Provider } from './account';
  import { apiMessage, t } from './i18n.svelte';
  import { api } from './api';

  let { account = $bindable(null), onchange }: {
    account?: Account | null;
    onchange: () => Promise<void>;
  } = $props();

  let form = $state<'login' | 'register' | 'recover' | 'reset' | 'password'>('login');
  let providers = $state<Provider[]>([]);
  let username = $state('');
  let email = $state('');
  let password = $state('');
  let currentPassword = $state('');
  let code = $state('');
  let busy = $state(false);
  let notice = $state('');
  let error = $state('');
  let codeInput: HTMLInputElement | undefined = $state();
  const next = $derived(page.url.searchParams.get('next') === 'new');
  const claim = $derived(page.url.searchParams.get('save'));
  let reset = $state('');

  onMount(async () => {
    const recovery = new URLSearchParams(window.location.hash.slice(1));
    reset = recovery.get('reset') ?? '';
    if (reset) {
      form = 'reset';
      email = recovery.get('email') ?? '';
      replaceState(page.url.pathname + page.url.search, page.state);
    }
    try { providers = await accountApi<Provider[]>('/providers'); }
    catch (reason) { error = apiMessage(reason); }
    if (page.url.searchParams.get('oidc_error')) {
      error = page.url.searchParams.get('oidc_error') === 'link'
        ? t('Sign in to your account first, then connect this provider.')
        : t('Sign-in with the provider failed. Try again.');
    }
  });

  function change(nextForm: typeof form) {
    form = nextForm;
    error = notice = password = currentPassword = '';
  }

  function oidc(provider: Provider, link = false) {
    const query = new URLSearchParams();
    if (next) query.set('next_view', 'new');
    if (claim && !link) query.set('save', claim);
    return `/api/auth/oidc/${encodeURIComponent(provider.key)}${link ? '/link' : ''}?${query}`;
  }

  async function submit(action: () => Promise<void>) {
    if (busy) return;
    busy = true;
    error = notice = '';
    try { await action(); }
    catch (reason) { error = apiMessage(reason); }
    finally { busy = false; }
  }

  async function sendCode() {
    await accountApi('/email/code', 'POST');
    notice = t('Check your email for a confirmation code.');
    codeInput?.focus();
  }

  async function afterSignIn() {
    if (!account?.email_verified) return;
    await onchange();
    if (claim) {
      await api(`/${encodeURIComponent(claim)}/claim`, 'POST');
      await goto(`/game/${encodeURIComponent(claim)}?view=build`);
    } else if (next) {
      await goto('/?view=new&mode=online');
    }
  }

  async function apply() {
    const credentials = { email, password };
    if (form === 'login' || form === 'register') {
      account = await accountApi<Account>(`/${form}`, 'POST', form === 'register' ? { ...credentials, username } : credentials);
      if (account.email_verified) await afterSignIn();
      else if (form === 'register') await sendCode();
    } else if (form === 'recover') {
      await accountApi('/password/recover', 'POST', { email });
      notice = t('If this address has an account, a reset link was sent.');
    } else if (form === 'reset') {
      await accountApi('/password/reset', 'POST', { ...credentials, code: reset });
      account = null;
      await goto('/?view=account', { replaceState: true });
      change('login');
      notice = t('Password changed. Sign in to continue.');
    } else {
      await accountApi('/password', 'PUT', { password, current_password: currentPassword || undefined });
      account = await accountApi<Account>('/me');
      change('login');
      notice = t('Password changed.');
    }
  }

  async function verify() {
    account = await accountApi<Account>('/email/verify', 'POST', { code: code.replace(/\s/g, '') });
    await afterSignIn();
  }

  async function logout() {
    await accountApi('/logout', 'POST');
    account = null;
    change('login');
    await onchange();
  }
</script>

<Panel class="account-panel">
  <div class="stack">
    {#if error}<Alert tone="danger" announce="assertive">{error}</Alert>{/if}
    {#if notice}<Alert tone="success" announce="polite">{notice}</Alert>{/if}
    {#if account && !account.email_verified && form !== 'reset'}
      <h2>{t('Confirm your email')}</h2>
      <p class="muted">{t('Enter the six-digit code sent to {0}.', [account.email])}</p>
      <Form class="stack" onsubmit={(event) => { event.preventDefault(); void submit(verify); }}>
        <FormField label={t('Confirmation code')}>
          {#snippet children(field)}
            <TextInput {...field} bind:element={codeInput} bind:value={code} autocomplete="one-time-code" inputmode="numeric" maxlength={8} required />
          {/snippet}
        </FormField>
        <Button type="submit" variant="primary" disabled={busy}>{t('Confirm email')}</Button>
        <Button disabled={busy} onclick={() => submit(sendCode)}>{t('Send a new code')}</Button>
        <Button variant="ghost" disabled={busy} onclick={() => submit(logout)}>{t('Sign out')}</Button>
      </Form>
    {:else if account && form !== 'password' && form !== 'reset'}
      <div>
        <h2>{account.username}</h2>
        <p class="muted">{account.email}</p>
      </div>
      {#if next}<Button variant="primary" href="/?view=new&mode=online">{t('Continue creating company')}</Button>{/if}
      {#if claim}<Button variant="primary" disabled={busy} onclick={() => submit(afterSignIn)}>{t('Save to account')}</Button>{/if}
      <h2>{t('Sign-in methods')}</h2>
      <Button onclick={() => change('password')}>{account.password_enabled ? t('Change password') : t('Add password')}</Button>
      {#each providers as provider (provider.key)}
        <div class="row spread wrap">
          <span>{provider.name}</span>
          {#if account.providers.some((item) => item.key === provider.key)}
            <Button disabled={busy || (!account.password_enabled && account.providers.length === 1)}
              onclick={() => submit(async () => {
                await accountApi(`/providers/${encodeURIComponent(provider.key)}`, 'DELETE');
                account = await accountApi<Account>('/me');
              })}>{t('Disconnect')}</Button>
          {:else}
            <Form method="POST" action={oidc(provider, true)}><Button type="submit">{t('Connect')}</Button></Form>
          {/if}
        </div>
      {/each}
      <Button variant="ghost" disabled={busy} onclick={() => submit(logout)}>{t('Sign out')}</Button>
    {:else}
      <h2>{t({ login: 'Sign in', register: 'Create account', recover: 'Recover password', reset: 'Reset password', password: 'Change password' }[form])}</h2>
      <Form class="stack" onsubmit={(event) => { event.preventDefault(); void submit(apply); }}>
        {#if form === 'register'}
          <FormField label={t('Username')} hint={t('Use 3–32 letters, digits or underscores.')}>
            {#snippet children(field)}
              <TextInput {...field} bind:value={username} autocomplete="username" pattern="[a-zA-Z0-9_]+" minlength={3} maxlength={32} required />
            {/snippet}
          </FormField>
        {/if}
        {#if form !== 'password'}
          <FormField label={t('Email')}>
            {#snippet children(field)}<TextInput {...field} type="email" autocomplete="email" bind:value={email} required />{/snippet}
          </FormField>
        {/if}
        {#if form === 'password' && account?.password_enabled}
          <FormField label={t('Current password')}>
            {#snippet children(field)}<TextInput {...field} type="password" autocomplete="current-password" bind:value={currentPassword} maxlength={128} required />{/snippet}
          </FormField>
        {/if}
        {#if form !== 'recover'}
          <FormField label={t('Password')} hint={form !== 'login' ? t('Use at least 15 characters.') : undefined}>
            {#snippet children(field)}
              <TextInput {...field} type="password" autocomplete={form === 'login' ? 'current-password' : 'new-password'}
                bind:value={password} minlength={form === 'login' ? undefined : 15} maxlength={128} required />
            {/snippet}
          </FormField>
        {/if}
        <Button type="submit" variant="primary" disabled={busy}>{t({ login: 'Sign in', register: 'Create account', recover: 'Send reset link', reset: 'Reset password', password: 'Save password' }[form])}</Button>
      </Form>
      {#if form === 'login' || form === 'register'}
        {#each providers as provider (provider.key)}
          <Button data-sveltekit-reload href={oidc(provider)}>{t('Continue with {0}', [provider.name])}</Button>
        {/each}
        <div class="row wrap">
          {#if form === 'login'}
            <Button variant="ghost" onclick={() => change('register')} disabled={busy}>{t('Create account')}</Button>
            <Button variant="ghost" onclick={() => change('recover')} disabled={busy}>{t('Forgot password?')}</Button>
          {:else}
            <Button variant="ghost" onclick={() => change('login')} disabled={busy}>{t('Back to sign in')}</Button>
          {/if}
        </div>
      {:else}
        <Button variant="ghost" onclick={() => change('login')} disabled={busy}>{t('Back')}</Button>
      {/if}
    {/if}
  </div>
</Panel>

<style>
  :global(.account-panel) { max-inline-size: 32rem; }
</style>
