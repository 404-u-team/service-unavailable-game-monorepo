import { expect, test } from '@playwright/test';

test('choose the mode and inspect shared-world help on a narrow screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/?view=new');
  const offline = page.getByRole('radio', { name: /Offline game|Offline|Single-player/ });
  await expect(offline).toBeChecked();
  await page.getByRole('button', { name: 'About online play' }).click();
  const help = page.getByRole('dialog');
  await expect(help).toContainText(/expenses/i);
  await page.keyboard.press('Escape');
  await expect(help).toBeHidden();
  await expect(page.getByRole('button', { name: 'About online play' })).toBeFocused();
  await page.getByRole('radio', { name: /Online/ }).check();
  await expect(page.getByText('Starting market', { exact: true }).first()).toBeVisible();
  await expect(page.getByRole('radio', { name: 'Expert' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Sign in to continue' }).click();
  await expect(page.getByRole('heading', { name: 'Account' })).toBeVisible();
  await expect(page.getByRole('textbox', { name: 'Email' })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('a single-player streaming save uses the selected market and remains downloadable', async ({ page }) => {
  await page.goto('/?view=new');
  await page.getByRole('radio', { name: /Live streaming/ }).check();
  await page.getByRole('combobox', { name: 'Starting market' }).click();
  await page.getByRole('option', { name: 'Canada' }).click();
  await page.getByRole('textbox', { name: 'Service name' }).fill('Test Broadcast');
  const created = page.waitForResponse((response) =>
    response.url().endsWith('/api/games') && response.request().method() === 'POST'
  );
  await page.getByRole('button', { name: 'Create game' }).click();
  const state = await (await created).json();
  expect(state).toMatchObject({ scenario: 'streaming', mode: 'solo', start_market: 'ca' });
  await expect(page.getByRole('group', { name: 'Game speed' })).toBeVisible();
  await page.goto('/?view=saves');
  await expect(page.getByRole('button', { name: 'Export Test Broadcast' })).toBeVisible();
});

test('account names each provider and resumes online setup after email confirmation', async ({ page }) => {
  const account = {
    id: '61d07963-77e5-4855-ad49-6c5dfe92c070',
    username: 'wave_operator',
    email: 'operator@example.com',
    email_verified: false,
    password_enabled: true,
    providers: []
  };
  await page.route('**/api/auth/providers', (route) => route.fulfill({ json: [
    { key: 'first', name: 'First Provider' },
    { key: 'second', name: 'Second Provider' }
  ] }));
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: account.email_verified ? account : null }));
  await page.route('**/api/auth/register', (route) => {
    expect(route.request().postDataJSON()).toMatchObject({ username: account.username, email: account.email });
    return route.fulfill({ status: 201, json: account });
  });
  await page.route('**/api/auth/email/code', (route) => route.fulfill({ json: {} }));
  await page.route('**/api/auth/email/verify', (route) => {
    expect(route.request().postDataJSON()).toEqual({ code: '042678' });
    account.email_verified = true;
    return route.fulfill({ json: account });
  });

  await page.goto('/?view=new');
  await page.getByRole('radio', { name: /Online/ }).check();
  await page.getByRole('textbox', { name: 'Service name' }).fill('Wave Messenger');
  await page.getByRole('button', { name: 'Sign in to continue' }).click();
  await expect(page.getByRole('link', { name: 'Continue with First Provider' }))
    .toHaveAttribute('href', '/api/auth/oidc/first?next_view=new');
  await expect(page.getByRole('link', { name: 'Continue with Second Provider' })).toBeVisible();
  await page.getByRole('button', { name: 'Create account' }).click();
  await page.getByRole('textbox', { name: 'Username' }).fill(account.username);
  await page.getByRole('textbox', { name: 'Email' }).fill(account.email);
  await page.getByLabel('Password', { exact: true }).fill('local-only practice password');
  await page.getByRole('button', { name: 'Create account' }).click();
  await expect(page.getByRole('heading', { name: 'Confirm your email' })).toBeVisible();
  await page.getByRole('textbox', { name: 'Confirmation code' }).fill('042678');
  await page.getByRole('button', { name: 'Confirm email' }).click();
  await expect(page).toHaveURL(/view=new&mode=online/);
  await expect(page.getByRole('radio', { name: /Online/ })).toBeChecked();
  await expect(page.getByRole('textbox', { name: 'Service name' })).toHaveValue('Wave Messenger');
});
