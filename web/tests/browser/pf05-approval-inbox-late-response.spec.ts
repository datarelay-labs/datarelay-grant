import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

/**
 * PF05 FCS-011 regression against the installed Grant API and actual Chromium:
 * a delayed old worklist response must not replace the newest role-scoped view.
 * Uses only the local disposable browser_server first-party fixture.
 * Real outbound inbox delivery and external Control/Stellar are not qualified.
 */
type BrowserFixture = { password: string; profile_id: string };
const fixture = (): BrowserFixture => JSON.parse(fs.readFileSync(
  process.env.GRANT_E2E_FIXTURE_PATH ?? path.resolve('../.e2e/fixture.json'), 'utf8',
));

async function login(page: Page, actor: 'requester' | 'approver', password: string) {
  await page.goto('/home');
  await page.getByLabel('Username', { exact: true }).fill(actor);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Sign In', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
}

test('PF05 FCS-011 delayed held GET never replaces recent list after two confirmed browser decisions', async ({ browser }) => {
  test.setTimeout(120_000);
  const { password, profile_id } = fixture();
  const requesterContext = await browser.newContext();
  const approverContext = await browser.newContext();
  const requester = await requesterContext.newPage();
  const approver = await approverContext.newPage();
  const errors: string[] = [];
  requester.on('pageerror', error => errors.push(error.message));
  approver.on('pageerror', error => errors.push(error.message));

  let releaseHeld: () => void = () => {};
  const heldMayReturn = new Promise<void>(resolve => { releaseHeld = resolve; });
  let seenHeld: () => void = () => {};
  const heldReceived = new Promise<void>(resolve => { seenHeld = resolve; });
  let heldCompleted: () => void = () => {};
  const heldReturned = new Promise<void>(resolve => { heldCompleted = resolve; });
  let actualHeldRows: { id: string }[] = [];
  let intercepted = false;
  try {
    await login(requester, 'requester', password);
    await login(approver, 'approver', password);

    async function createRequest(title: string, target: string): Promise<string> {
      await requester.goto('/home');
      await requester.locator('#dr-main-content')
        .getByRole('button', { name: 'New request', exact: true }).click();
      await requester.getByLabel('Request type', { exact: true }).selectOption(profile_id);
      await requester.getByLabel('Request title', { exact: true }).fill(title);
      await requester.getByLabel('Target', { exact: true }).fill(target);
      await requester.getByLabel('Reason', { exact: true })
        .fill('Disposable PF05 server worklist response ordering regression');
      await requester.getByRole('button', { name: 'Review request', exact: true }).click();
      await expect(requester.getByRole('button', { name: 'Confirm create request', exact: true }))
        .toBeVisible();
      await requester.getByRole('button', { name: 'Confirm create request', exact: true }).click();
      await expect(requester).toHaveURL(/\/requests\/[0-9a-f-]{36}$/);
      await expect(requester.getByText('Exact action requiring approval', { exact: true }))
        .toBeVisible();
      return requester.url().split('/').pop()!;
    }
    async function savedRequest(id: string) {
      const response = await approverContext.request.get('/api/v1/requests/' + id);
      expect(response.status()).toBe(200);
      return response.json();
    }

    const unique = crypto.randomUUID().slice(0, 8);
    const heldTitle = 'PF05 held queue A ' + unique;
    const recentTitle = 'PF05 decided queue B ' + unique;
    const heldId = await createRequest(heldTitle, 'isolated-held-queue');
    await approver.goto('/requests/' + heldId);
    await expect(approver.getByRole('button', { name: 'Hold', exact: true }))
      .toBeVisible();
    await approver.getByRole('button', { name: 'Hold', exact: true }).click();
    await expect(approver.getByRole('button', { name: 'Confirm held', exact: true }))
      .toBeVisible();
    await approver.getByRole('button', { name: 'Confirm held', exact: true }).click();
    await expect.poll(async () => (await savedRequest(heldId)).state).toBe('HELD');

    const recentId = await createRequest(recentTitle, 'isolated-decided-queue');
    await approver.goto('/requests/' + recentId);
    await expect(approver.getByRole('button', { name: 'Approve', exact: true }))
      .toBeVisible();
    await approver.getByRole('button', { name: 'Approve', exact: true }).click();
    await expect(approver.getByRole('button', { name: 'Confirm approved', exact: true }))
      .toBeVisible();
    await approver.getByRole('button', { name: 'Confirm approved', exact: true }).click();
    await expect.poll(async () => (await savedRequest(recentId)).state).toBe('APPROVED');

    await approver.goto('/approvals');
    await expect(approver.getByLabel('Work view', { exact: true })).toHaveValue('needs');
    await approver.route('**/api/v1/requests?*', async route => {
      const url = new URL(route.request().url());
      if (!intercepted && url.searchParams.get('view') === 'held') {
        intercepted = true;
        // Fetch only genuine installed-server response. Delay delivery, not content.
        const response = await route.fetch();
        expect(response.status()).toBe(200);
        actualHeldRows = await response.json();
        seenHeld();
        try {
          await heldMayReturn;
          await route.fulfill({ response });
        } finally {
          heldCompleted();
        }
      } else {
        await route.continue();
      }
    });
    const taskViews = approver.getByRole('navigation', { name: 'Approval task views' });
    await taskViews.getByRole('button', { name: 'On hold', exact: true }).click();
    await heldReceived;
    expect(actualHeldRows.some(row => row.id === heldId)).toBe(true);

    const recentResponse = approver.waitForResponse(response => {
      const url = new URL(response.url());
      return url.pathname === '/api/v1/requests' && url.searchParams.get('view') === 'recent';
    });
    await taskViews.getByRole('button', { name: 'Recently decided', exact: true }).click();
    const response = await recentResponse;
    expect(response.status()).toBe(200);
    const recentRows: { id: string }[] = await response.json();
    expect(recentRows.some(row => row.id === recentId)).toBe(true);
    expect(recentRows.some(row => row.id === heldId)).toBe(false);
    await expect(approver.getByLabel('Work view', { exact: true })).toHaveValue('recent');
    await expect(approver.locator('.grant-inbox-desktop-list tbody tr'))
      .toHaveCount(recentRows.length);
    await expect(approver.locator('.grant-inbox-desktop-list tbody tr')
      .filter({ hasText: recentTitle })).toBeVisible();

    // The actual older held result arrives after the new recent result.
    releaseHeld();
    await heldReturned;
    await expect(approver.locator('.grant-inbox-desktop-list tbody tr'))
      .toHaveCount(recentRows.length);
    await expect(approver.locator('.grant-inbox-desktop-list tbody tr')
      .filter({ hasText: heldTitle })).toHaveCount(0);
    await expect(approver.locator('.grant-inbox-focus')).toHaveCount(0);
    await expect(approver.getByLabel('Work view', { exact: true })).toHaveValue('recent');
    for (const [id, state] of [[heldId, 'HELD'], [recentId, 'APPROVED']] as const) {
      const persisted = await savedRequest(id);
      expect(persisted.state).toBe(state);
      expect(persisted.execution_state).toBe('NOT_STARTED');
    }
    expect(errors).toEqual([]);
    console.log('PF05_FCS011_GENUINE_LOGIN_DELAYED_GET_PASS; HELD_STABLE; RECENT_STABLE; EXTERNAL_EXECUTION_NOT_STARTED');
  } finally {
    releaseHeld();
    await Promise.all([requesterContext.close(), approverContext.close()]);
  }
});
