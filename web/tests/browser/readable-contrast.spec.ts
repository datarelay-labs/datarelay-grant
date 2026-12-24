import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

function fixture(): { password: string; profile_id: string; token: string } {
  return JSON.parse(fs.readFileSync(
    process.env.GRANT_E2E_FIXTURE_PATH ?? path.resolve('../.e2e/fixture.json'), 'utf8'));
}

/** Text whose measured contrast is below WCAG AA (4.5:1, or 3:1 for large text). */
function unreadableText(): string[] {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const paint = canvas.getContext('2d', { willReadFrequently: true })!;
  type Color = [number, number, number, number];
  const rgba = (color: string): Color => {
    paint.clearRect(0, 0, 1, 1);
    paint.fillStyle = color;
    paint.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = paint.getImageData(0, 0, 1, 1).data;
    return [r, g, b, a / 255];
  };
  const over = (top: Color, below: Color): Color => [
    top[0] * top[3] + below[0] * (1 - top[3]), top[1] * top[3] + below[1] * (1 - top[3]),
    top[2] * top[3] + below[2] * (1 - top[3]), 1];
  const background = (start: Element): Color | null => {
    const layers: Color[] = [];
    for (let element: Element | null = start; element; element = element.parentElement) {
      const style = getComputedStyle(element);
      if (style.backgroundImage !== 'none') return null;
      const color = rgba(style.backgroundColor);
      if (color[3] > 0) layers.push(color);
      if (color[3] === 1) break;
    }
    return layers.reverse().reduce<Color>((below, top) => over(top, below), [255, 255, 255, 1]);
  };
  const luminance = (color: Color) => {
    const [r, g, b] = color.slice(0, 3).map(value => {
      const part = value / 255;
      return part <= 0.03928 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const found = new Set<string>();
  for (const element of document.querySelectorAll('body *')) {
    if (![...element.childNodes].some(node => node.nodeType === 3 && node.textContent!.trim())) continue;
    const style = getComputedStyle(element), box = element.getBoundingClientRect();
    if (box.width <= 1 || box.height <= 1 || style.visibility === 'hidden' || Number(style.opacity) < 1
      || element.tagName === 'OPTION'
      || element.closest('[disabled],[aria-disabled=true],[aria-hidden=true],fieldset[disabled]')) continue;
    const below = background(element);
    if (!below) continue;
    const text = luminance(over(rgba(style.color), below)), ground = luminance(below);
    const ratio = (Math.max(text, ground) + 0.05) / (Math.min(text, ground) + 0.05);
    const size = Number.parseFloat(style.fontSize);
    const large = size >= 24 || (size >= 18.66 && Number(style.fontWeight) >= 700);
    if (ratio < (large ? 3 : 4.5)) found.add(`${element.textContent!.trim().slice(0, 40)} ${ratio.toFixed(1)}`);
  }
  return [...found];
}

async function everyPageIsReadable(page: Page, theme: string, routes: string[]) {
  for (const route of routes) {
    await page.goto(route);
    await expect(page.locator('#dr-main-content')).toBeVisible();
    await expect(page.locator('.dr-theme')).toHaveAttribute('data-dr-theme', theme);
    await expect(page.getByText('Working…')).toHaveCount(0);
    expect(await page.evaluate(unreadableText), `${theme} ${route}`).toEqual([]);
  }
}

for (const theme of ['dark', 'light']) {
  test(`all text on every page is readable in the ${theme} theme`, async ({ page, request }) => {
    test.setTimeout(150_000);
    const f = fixture();
    const created = await request.post('/api/v1/requests', {
      headers: { authorization: 'Bearer ' + f.token },
      data: {
        external_id: crypto.randomUUID(), profile_id: f.profile_id, title: 'Readable request',
        reason: 'Contrast check', source: {},
        action: { kind: 'test.operation', target: 'isolated-target', parameters: { mode: 'rolling' } },
      },
    });
    expect(created.status()).toBe(202);
    await page.goto('/home');
    await expect(page.getByLabel('Username', { exact: true })).toBeVisible();
    expect(await page.evaluate(unreadableText), 'sign-in').toEqual([]);
    await page.getByLabel('Username', { exact: true }).fill('admin');
    await page.getByLabel('Password', { exact: true }).fill(f.password);
    await page.getByRole('button', { name: 'Sign In', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
    if (theme === 'light') await page.locator('header button').last().click();
    await everyPageIsReadable(page, theme, [
      '/home', '/admin/setup', '/approvers', '/integrations', '/notifications', '/profiles', '/requests',
      '/requests/new', '/approvals', '/my-requests', '/delegations', '/operations', '/audit', '/system',
      '/system?view=accounts', '/requests/' + (await created.json()).id, '/security']);
  });
}
