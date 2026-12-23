import { expect as baseExpect, test, type Browser, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';

const fixture = () => JSON.parse(fs.readFileSync(
  process.env.GRANT_E2E_FIXTURE_PATH ?? path.resolve('../.e2e/fixture.json'), 'utf8'));
const NEW_PASSWORD = 'Replaced2@';
// Each journey signs several separate people in and out, so allow for a busy host.
test.describe.configure({ timeout: 180_000 });
const expect = baseExpect.configure({ timeout: 20_000 });

async function signIn(page: Page, name: string, password = fixture().password as string) {
  await page.goto('/home');
  await page.getByLabel('Username', { exact: true }).fill(name);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Sign In', exact: true }).click();
}

const signedIn = (page: Page) => page.getByRole('heading', { name: 'Home', level: 1 })
  .or(page.locator('#dr-main-content')).first();

async function person(browser: Browser, address?: string, width = 1280) {
  const context = await browser.newContext({
    viewport: { width, height: 850 },
    ...(address ? { extraHTTPHeaders: { 'X-Forwarded-For': address } } : {}),
  });
  return { context, page: await context.newPage() };
}

async function openTask(page: Page, id: string) {
  await page.goto('/system');
  await page.getByTestId(id).getByRole('button', { name: 'Manage', exact: true }).click();
  return page.getByTestId('grant-admin-selected-detail');
}

const apiStatus = (page: Page, url: string) =>
  page.evaluate(async (target) => (await fetch(target)).status, url);

test('administrator resets a password, changes a role and ends sessions for a real second user', async ({ browser }) => {
  const admin = await person(browser);
  const user = await person(browser);
  try {
    await signIn(user.page, 'stranger');
    await expect(signedIn(user.page)).toBeVisible();
    await signIn(admin.page, 'admin');
    await expect(signedIn(admin.page)).toBeVisible();

    // Sessions: the other person's browser is signed out by the server.
    let detail = await openTask(admin.page, 'core.sessions');
    await expect(detail.getByText('This session', { exact: true })).toBeVisible();
    await detail.getByLabel('Account', { exact: true }).selectOption('stranger');
    await detail.getByRole('button', { name: /^End session: stranger/ }).first().click();
    await detail.getByRole('button', { name: 'End session', exact: true }).click();
    await expect(detail.getByText('One session for stranger ended.')).toBeVisible();
    await expect.poll(() => apiStatus(user.page, '/api/v1/requests')).toBe(401);

    // Password: a weak value cannot be confirmed; a valid one replaces the old.
    detail = await openTask(admin.page, 'core.users');
    await detail.getByRole('button', { name: 'Reset password: stranger', exact: true }).click();
    const confirm = detail.getByRole('button', { name: 'Reset password', exact: true });
    await detail.getByLabel('New password', { exact: true }).fill('weak');
    await expect(confirm).toBeDisabled();
    await detail.getByLabel('New password', { exact: true }).fill(NEW_PASSWORD);
    await expect(detail.getByText('Reassign them', { exact: false })).toBeVisible();
    await confirm.click();
    await expect(detail.getByText('Password reset for stranger.', { exact: false })).toBeVisible();
    await expect(admin.page.locator('body')).not.toContainText(NEW_PASSWORD);
    await signIn(user.page, 'stranger');
    await expect(user.page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible();
    await signIn(user.page, 'stranger', NEW_PASSWORD);
    await expect(signedIn(user.page)).toBeVisible();

    // Role: Back sends nothing; confirming ends the session and grants access.
    detail = await openTask(admin.page, 'core.rbac');
    await detail.getByRole('button', { name: 'Make administrator: stranger', exact: true }).click();
    await detail.getByRole('button', { name: 'Back', exact: true }).click();
    expect(await apiStatus(user.page, '/api/v1/requests')).toBe(200);
    await detail.getByRole('button', { name: 'Make administrator: stranger', exact: true }).click();
    await detail.getByRole('button', { name: 'Change to administrator', exact: true }).click();
    await expect(detail.getByText('stranger is now an administrator.')).toBeVisible();
    expect(await apiStatus(user.page, '/api/v1/requests')).toBe(401);
    await signIn(user.page, 'stranger', NEW_PASSWORD);
    await expect(signedIn(user.page)).toBeVisible();
    await expect.poll(() => apiStatus(user.page, '/api/v1/admin/users')).toBe(200);
    await detail.getByRole('button', { name: 'Make member: stranger', exact: true }).click();
    await detail.getByRole('button', { name: 'Change to member', exact: true }).click();
    await expect(detail.getByText('stranger is now a member.')).toBeVisible();
    expect(await apiStatus(user.page, '/api/v1/admin/users')).toBe(401);
  } finally {
    await admin.context.close();
    await user.context.close();
  }
});

test('disabled account is enabled again and no one can change their own account', async ({ browser }) => {
  const admin = await person(browser);
  const user = await person(browser);
  try {
    await signIn(admin.page, 'admin');
    await expect(signedIn(admin.page)).toBeVisible();
    const detail = await openTask(admin.page, 'core.users');
    await detail.getByRole('button', { name: 'Review disable requester', exact: true }).click();
    await detail.getByRole('button', { name: 'Confirm disable account', exact: true }).click();
    const enable = detail.getByRole('button', { name: 'Enable: requester', exact: true });
    await expect(enable).toBeVisible();
    await signIn(user.page, 'requester');
    await expect(user.page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible();
    await enable.click();
    await detail.getByRole('button', { name: 'Enable account', exact: true }).click();
    await expect(detail.getByText('requester can sign in again.')).toBeVisible();
    await signIn(user.page, 'requester');
    await expect(signedIn(user.page)).toBeVisible();
    await expect(detail.getByText('Your account', { exact: true })).toBeVisible();
    await expect(detail.getByRole('button', { name: /: admin$/ })).toHaveCount(0);
  } finally {
    await admin.context.close();
    await user.context.close();
  }
});

test('administrator networks refuse lockout, block other networks and leave approvers alone', async ({ browser }) => {
  const admin = await person(browser, '10.20.1.5');
  const outsider = await person(browser, '192.0.2.9');
  const approver = await person(browser, '192.0.2.9');
  try {
    await signIn(admin.page, 'admin');
    await expect(signedIn(admin.page)).toBeVisible();
    const detail = await openTask(admin.page, 'core.acl');
    await expect(detail.getByText('10.20.1.5', { exact: true })).toBeVisible();
    const editor = detail.getByLabel(/^Allowed networks/);
    const apply = async (networks: string, button: string) => {
      await editor.fill(networks);
      await detail.getByRole('button', { name: 'Review change', exact: true }).click();
      await detail.getByRole('button', { name: button, exact: true }).click();
    };
    await apply('192.0.2.0/24', 'Apply restriction');
    await expect(detail.getByText('lock you out', { exact: false })).toBeVisible();
    await expect(detail.getByText('Off, any network', { exact: true })).toBeVisible();
    await apply('10.20.0.0/16', 'Apply restriction');
    await expect(detail.getByText('On, 1 network', { exact: true })).toBeVisible();

    await signIn(outsider.page, 'admin');
    await expect(outsider.page.getByRole('button', { name: 'Sign In', exact: true })).toBeVisible();
    expect(await apiStatus(outsider.page, '/api/v1/admin/users')).toBe(401);
    await signIn(approver.page, 'approver');
    await expect(signedIn(approver.page)).toBeVisible();

    await apply('', 'Remove restriction');
    await expect(detail.getByText('Off, any network', { exact: true })).toBeVisible();
    await signIn(outsider.page, 'admin');
    await expect(signedIn(outsider.page)).toBeVisible();
  } finally {
    await admin.context.close();
    await outsider.context.close();
    await approver.context.close();
  }
});

test('access administration stays usable on a phone and hidden from members', async ({ browser }) => {
  const admin = await person(browser, undefined, 390);
  const member = await person(browser);
  try {
    await signIn(admin.page, 'admin');
    await expect(signedIn(admin.page)).toBeVisible();
    for (const id of ['core.mfa', 'core.rbac', 'core.sessions', 'core.acl']) {
      const detail = await openTask(admin.page, id);
      await expect(detail.locator('.dr-card').first()).toBeVisible();
      await expect(detail.getByText('Loading…')).toHaveCount(0);
      expect(await admin.page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth), id).toBe(true);
      await detail.screenshot({ path: `../.e2e/screenshots/access-${id}-mobile.png` });
    }
    const unverified = await openTask(admin.page, 'core.acl');
    await expect(unverified.getByText('Client addresses are not verified')).toBeVisible();
    await signIn(member.page, 'approver');
    await expect(signedIn(member.page)).toBeVisible();
    await member.page.goto('/system');
    await expect(member.page.getByText('Page unavailable', { exact: true })).toBeVisible();
    for (const url of ['/api/v1/admin/sessions', '/api/v1/admin/management-access']) {
      expect(await apiStatus(member.page, url)).toBe(403);
    }
  } finally {
    await admin.context.close();
    await member.context.close();
  }
});
