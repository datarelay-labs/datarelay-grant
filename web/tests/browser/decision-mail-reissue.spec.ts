import { test, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

// Disposable local SMTP fixture and real Chromium; no external mailbox is used.
function fixture(): { password: string; profile_id: string; receiver: string; token: string } {
  return JSON.parse(fs.readFileSync(
    process.env.GRANT_E2E_FIXTURE_PATH ?? path.resolve('../.e2e/fixture.json'), 'utf8'));
}

async function login(page: Page, name: string) {
  await page.goto('/home');
  await page.getByLabel('Username', { exact: true }).fill(name);
  await page.getByLabel('Password', { exact: true }).fill(fixture().password);
  await page.getByRole('button', { name: 'Sign In', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Home', exact: true })).toBeVisible();
}

const plain = (message: string) => message.replace(/=\r?\n/g, '')
  .replace(/=([0-9A-F]{2})/gi, (_all, hex: string) => String.fromCharCode(Number.parseInt(hex, 16)));

test('an administrator replaces a lost decision mail and only the new link works', async ({ browser, request }) => {
  test.setTimeout(120_000);
  const f = fixture();
  const title = 'Lost decision mail ' + crypto.randomUUID().slice(0, 8);
  const mails = async () => ((await (await request.get(f.receiver)).json()).mail as string[])
    .map(plain).filter(text => text.includes(title) && text.includes('Four-digit confirmation PIN:'));
  const created = await request.post('/api/v1/requests', {
    headers: { authorization: 'Bearer ' + f.token },
    data: {
      external_id: crypto.randomUUID(), profile_id: f.profile_id, title, reason: 'Mail was lost',
      action: { kind: 'test.operation', target: 'isolated-target', parameters: {} }, source: {},
    },
  });
  expect(created.status(), await created.text()).toBe(202);
  const id = (await created.json()).id as string;
  await expect.poll(async () => (await mails()).length, { timeout: 15_000 }).toBe(1);

  const approve = (text: string) => text.match(/Approve:\s*(http:\/\/\S+?\/decision-intents\/[\w-]+)/)![1];
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const mailContext = await browser.newContext({ viewport: { width: 375, height: 812 } });
  try {
    const admin = await context.newPage();
    await login(admin, 'admin');
    await admin.goto('/requests/' + id);
    await admin.getByLabel('Decision mail recipient', { exact: true })
      .selectOption({ label: 'approver (assigned)' });
    await admin.getByLabel('Reason for the new decision mail', { exact: true }).fill('Approver lost the mail');
    await admin.getByRole('button', { name: 'Review new decision mail', exact: true }).click();
    await expect(admin.getByText('All earlier links for this person stop working.', { exact: false })).toBeVisible();
    expect(await mails()).toHaveLength(1);
    await admin.getByRole('button', { name: 'Confirm and send', exact: true }).click();
    await expect(admin.getByText('Earlier links no longer work.', { exact: false })).toBeVisible();
    await expect.poll(async () => (await mails()).length, { timeout: 15_000 }).toBe(2);

    const [first, second] = await mails();
    const reviewer = await mailContext.newPage();
    await reviewer.goto(approve(first));
    await expect(reviewer.getByText('This approval link is not available.', { exact: false })).toBeVisible();
    await reviewer.goto(approve(second));
    await reviewer.getByLabel('Four-digit code from the email')
      .fill(second.match(/Four-digit confirmation PIN:\s*(\d{4})/)![1]);
    await reviewer.getByRole('button', { name: 'Verify code', exact: true }).click();
    await reviewer.getByRole('button', { name: 'Confirm Approve', exact: true }).click();
    await expect(reviewer.getByRole('heading', { name: 'Decision recorded', exact: true })).toBeVisible();

    const state = await (await request.get('/api/v1/requests/' + id, {
      headers: { authorization: 'Bearer ' + f.token },
    })).json();
    expect(state.state).toBe('APPROVED');
    expect(state.execution_state).toBe('NOT_STARTED');

    // Decided requests offer no further decision mail.
    await admin.reload();
    await expect(admin.getByText('Exact action requiring approval', { exact: true })).toBeVisible();
    await expect(admin.getByLabel('Decision mail recipient', { exact: true })).toHaveCount(0);
  } finally {
    await Promise.all([context.close(), mailContext.close()]);
  }
});
