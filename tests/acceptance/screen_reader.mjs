// Used by screen_reader.sh. Works only from what Orca speaks and which control has the focus.
import { execFileSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';

const [fixturePath, orcaLog, root, output] = process.argv.slice(2);
const modules = process.env.PLAYWRIGHT_MODULES ?? path.join(root, 'web/node_modules');
const { chromium } = createRequire(path.join(modules, 'x.js'))('playwright-core');
const f = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const press = (...keys) => execFileSync('xdotool', ['key', ...keys]);
const transcript = [];
const checks = {};
let page;
let read = 0;

async function heard(wait) {
  await sleep(wait);
  const log = fs.readFileSync(orcaLog, 'utf8');
  const spoken = [...log.slice(read).matchAll(/SPEECH OUTPUT: '([\s\S]*?)' \{'established/g)]
    .map((match) => match[1]).filter((text) => text !== 'tab').join(' | ');
  read = log.length;
  return spoken;
}
async function type(text) {
  execFileSync('xdotool', ['type', '--delay', '25', '--', text]);
  await heard(700);
  transcript.push(`[types ${text.length} characters]`);
}
/** Reads on line by line, as in any document. */
async function readOn(lines) {
  let all = '';
  for (let line = 0; line < lines; line += 1) {
    press('Down');
    all += ' ' + await heard(600);
  }
  transcript.push(`[Down x${lines}] ${all}`);
  return all;
}
/** The name of the control that has the focus, so the script knows when it has arrived. */
const focused = () => page.evaluate(() => {
  const at = document.activeElement;
  if (!at || at === document.body) return '';
  return (at.getAttribute('aria-label')
    || (at.getAttribute('aria-labelledby') ?? '').split(' ').map((id) => document.getElementById(id)?.innerText ?? '').join(' ').trim()
    || [...(at.labels ?? [])].map((label) => label.innerText).join(' ') || at.innerText || '').trim();
});
async function moveTo(name, key = 'Tab', most = 90) {
  for (let step = 0; step < most; step += 1) {
    press(key);
    const spoken = await heard(550);
    if (name.test(await focused())) {
      const all = `${spoken} ${await heard(1300)}`;
      transcript.push(`[${key}] ${all}`);
      return all;
    }
  }
  throw new Error(`Not reached with ${key}: ${name}`);
}
async function activate(wait = 4000) {
  press('Return');
  let spoken = await heard(wait);
  press('Shift_L'); // Orca writes the last sentence to its log only when something more happens.
  spoken += ' ' + await heard(700);
  transcript.push(`[Return] ${spoken}`);
  return spoken;
}
function check(name, passed) {
  checks[name] = Boolean(passed);
  console.log(`${passed ? 'PASS' : 'FAIL'} ${name}`);
}
async function api(method, route, body) {
  const response = await fetch(f.base_url + '/api/v1' + route, {
    method, body: body && JSON.stringify(body),
    headers: { authorization: 'Bearer ' + f.token, 'content-type': 'application/json' },
  });
  return response.json();
}
async function person(name, work) {
  const browser = await chromium.launch({
    headless: false, executablePath: process.env.CHROME ?? '/usr/bin/google-chrome',
    args: ['--no-sandbox', '--force-renderer-accessibility', '--window-size=1366,900',
      '--window-position=0,0', '--disable-features=PasswordManager'],
  });
  try {
    page = await (await browser.newContext({ viewport: null })).newPage();
    await page.goto(f.base_url + '/home');
    await sleep(4000);
    execFileSync('xdotool', ['mousemove', '700', '860', 'click', '1']);
    await heard(2000);
    transcript.push(`== ${name} ==`);
    await moveTo(/^Username/);
    await type(name);
    await work();
  } catch (error) {
    transcript.push(`STOPPED: ${error.message}`);
    check(`${name}: reached the end`, false);
  } finally {
    await browser.close();
  }
}
async function signIn(password) {
  await type(password);
  await moveTo(/^Sign In/i);
  return activate(5000);
}

const request = await api('POST', '/requests', {
  external_id: crypto.randomUUID(), profile_id: f.profile_id, title: 'Restart payment service',
  reason: 'Memory leak', source: {},
  action: { kind: 'test.operation', target: 'payments-3', parameters: { mode: 'rolling' } },
});

await person('approver', async () => {
  await moveTo(/^Password/);
  check('a wrong password is announced', /password/i.test(await signIn('not-the-password')));
  await moveTo(/^Password/, 'shift+Tab');
  press('ctrl+a');
  check('the page after signing in is announced', /Home/.test(await signIn(f.password)));
  await moveTo(/^My approvals/);
  check('a page change is announced', /My approvals/.test(await activate()));
  await moveTo(/payment service|payments-3/);
  check('the opened request is announced', /Restart payment service|Request/.test(await activate()));
  await moveTo(/^Approve$/);
  check('the review is announced', /Review exact human decision/.test(await activate()));
  const review = await readOn(24);
  for (const part of ['payments-3', 'Restart payment service', 'rolling', 'approver']) {
    check(`the review can be read before confirming: ${part}`, review.includes(part));
  }
  check('choosing Approve alone decides nothing',
    (await api('GET', '/requests/' + request.id)).state === 'AWAITING');
  await moveTo(/^Confirm/);
  check('the recorded decision is announced', /Recorded/.test(await activate(6000)));
  check('the request is approved', (await api('GET', '/requests/' + request.id)).state === 'APPROVED');
});
await person('requester', async () => {
  await moveTo(/^Password/);
  await signIn(f.password);
  await moveTo(/^New request/);
  await activate();
  for (const label of ['Request type', 'Request title', 'Target', 'Reason']) {
    check(`the field "${label}" is announced by its name`,
      (await moveTo(new RegExp('^' + label))).includes(label));
  }
});

const files = {};
for (const directory of ['web/dist', 'grant']) {
  for (const entry of fs.readdirSync(path.join(root, directory), { recursive: true, withFileTypes: true })) {
    const name = path.join(entry.parentPath, entry.name);
    if (entry.isFile() && !name.includes('__pycache__')) {
      files[path.relative(root, name)] = crypto.createHash('sha256').update(fs.readFileSync(name)).digest('hex');
    }
  }
}
fs.writeFileSync(output, JSON.stringify({ reader: process.env.READER, checks, files, transcript }, null, 1) + '\n');
process.exit(Object.values(checks).every(Boolean) ? 0 : 1);
