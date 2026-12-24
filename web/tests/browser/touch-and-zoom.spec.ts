import { test, expect, type Browser, type BrowserContextOptions, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

function fixture(): { password: string; profile_id: string; token: string } {
  return JSON.parse(fs.readFileSync(
    process.env.GRANT_E2E_FIXTURE_PATH ?? path.resolve('../.e2e/fixture.json'), 'utf8'));
}

const ROUTES = [
  '/home', '/admin/setup', '/approvers', '/integrations', '/notifications', '/profiles', '/requests',
  '/requests/new', '/approvals', '/my-requests', '/delegations', '/operations', '/audit', '/system',
  '/system?view=accounts', '/security'];

/** Controls smaller than 24 by 24 CSS pixels (WCAG 2.2, 2.5.8). Links inside a sentence are exempt. */
function smallTargets(least: number): string[] {
  const found = [];
  for (const element of document.querySelectorAll<HTMLElement>(
    'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=tab],[role=menuitem]')) {
    const style = getComputedStyle(element);
    const target = element.matches('[type=checkbox],[type=radio]') ? element.closest('label') ?? element : element;
    const box = target.getBoundingClientRect();
    if (box.width <= 1 || box.height <= 1 || style.visibility === 'hidden') continue;
    if (element.tagName === 'A' && style.display === 'inline') continue;
    if (box.width < least || box.height < least) {
      found.push(`${(element.getAttribute('aria-label') || element.innerText).slice(0, 30)} ${box.width.toFixed(0)}x${box.height.toFixed(0)}`);
    }
  }
  return found;
}

async function signedIn(browser: Browser, options: BrowserContextOptions, baseURL: string, state?: object): Promise<Page> {
  const context = await browser.newContext({ baseURL, ...options, ...(state ? { storageState: state as never } : {}) });
  return context.newPage();
}

test('every page works on a touch screen and at 200% and 400% zoom', async ({ browser, page, request, baseURL }) => {
  test.setTimeout(170_000);
  const f = fixture();
  const created = await request.post('/api/v1/requests', {
    headers: { authorization: 'Bearer ' + f.token },
    data: {
      external_id: crypto.randomUUID(), profile_id: f.profile_id, title: 'Tap and zoom', reason: 'Size check',
      source: {}, action: { kind: 'test.operation', target: 'isolated-target', parameters: { mode: 'rolling' } },
    },
  });
  expect(created.status()).toBe(202);
  await page.goto('/home');
  await expect(page).toHaveTitle('Sign in · DataRelay Grant');
  await page.getByLabel('Username', { exact: true }).fill('admin');
  await page.getByLabel('Password', { exact: true }).fill(f.password);
  await page.getByRole('button', { name: 'Sign In', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
  await expect(page).toHaveTitle('Home · DataRelay Grant');
  // After signing in and after a page change, reading continues at the new page.
  await expect(page.locator('#dr-main-content')).toBeFocused();
  await page.getByRole('button', { name: 'New request', exact: true }).first().click();
  await expect(page.locator('#dr-main-content')).toBeFocused();
  await expect(page).toHaveTitle('New request · DataRelay Grant');
  const state = await page.context().storageState();
  const routes = [...ROUTES, '/requests/' + (await created.json()).id];
  for (const [name, options] of Object.entries<BrowserContextOptions>({
    touch: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true },
    'zoom 200%': { viewport: { width: 640, height: 450 } },
    'zoom 400%': { viewport: { width: 320, height: 256 } },
  })) {
    const view = await signedIn(browser, options, baseURL!, state);
    for (const route of routes) {
      await view.goto(route);
      await expect(view.locator('#dr-main-content')).toBeVisible();
      await expect(view.getByText('Working…')).toHaveCount(0);
      expect(await view.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth),
        `${name} ${route} scrolls sideways`).toBeLessThanOrEqual(1);
      expect(await view.evaluate(smallTargets, 24), `${name} ${route}`).toEqual([]);
    }
    await view.context().close();
  }
});

test('the review before a decision shows each value on one readable line', async ({ browser, request, baseURL }) => {
  const f = fixture();
  const created = await request.post('/api/v1/requests', {
    headers: { authorization: 'Bearer ' + f.token },
    data: {
      external_id: crypto.randomUUID(), profile_id: f.profile_id, title: 'Restart payment service', reason: 'Memory leak',
      source: {}, action: { kind: 'test.operation', target: 'payments-3', parameters: { mode: 'rolling' } },
    },
  });
  expect(created.status()).toBe(202);
  const page = await signedIn(browser, { viewport: { width: 1280, height: 800 } }, baseURL!);
  await page.goto('/requests/' + (await created.json()).id);
  await page.getByLabel('Username', { exact: true }).fill('approver');
  await page.getByLabel('Password', { exact: true }).fill(f.password);
  await page.getByRole('button', { name: 'Sign In', exact: true }).click();
  await page.getByRole('button', { name: 'Approve', exact: true }).click();
  const review = page.getByRole('region', { name: 'Review exact human decision' });
  await expect(review).toBeFocused();
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 800 });
    for (const value of ['APPROVED', 'test.operation', 'payments-3']) {
      const box = await review.getByText(value, { exact: true }).boundingBox();
      expect(box!.height, `${value} at ${width}`).toBeLessThan(30);
    }
  }
  await page.context().close();
});
