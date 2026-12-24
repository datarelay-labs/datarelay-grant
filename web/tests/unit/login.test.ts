import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, expect, it, vi } from 'vitest';
import { setCsrf } from '../../src/api';
import { authAdapter } from '../../src/foundation.config';
import { GrantLogin } from '../../src/login';

afterEach(() => { vi.unstubAllGlobals(); setCsrf(''); });

function answers(...bodies: [unknown, number?][]) {
  const fetchMock = vi.fn();
  for (const [body, status = 200] of bodies) {
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(body), {
      status, headers: { 'content-type': 'application/json' } }));
  }
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

it('introduces Grant and no other DataRelay product', () => {
  const html = renderToStaticMarkup(createElement(GrantLogin, { onAuthenticated: () => undefined }));
  expect(html).toContain('DataRelay Grant');
  expect(html).toContain('Approval Control Platform');
  expect(html).toContain('Welcome to DataRelay');
  expect(html).not.toContain('Data Connector');
  expect(html).not.toContain('Collect. Transform. Deliver.');
});

it('asks for the second factor after the password and never uses the approval mail endpoints', async () => {
  const fetchMock = answers(
    [{ state: 'mfa_required', csrf: 'bound' }], [{ csrf: 'final' }],
    [{ state: 'authenticated', csrf: 'final', user: { id: 'u', username: 'kim', role: 'member' } }]);
  expect(await authAdapter.signIn({ username: 'kim', password: 'test-only' }))
    .toEqual({ state: 'mfa_required', methods: ['totp', 'recovery_code'] });
  // Codes issued before 1.0 have 20 characters, newer ones 24; the server decides.
  await authAdapter.verifyMfa!({ method: 'recovery_code', value: 'abcdefabcdefabcdefab' });
  expect(fetchMock.mock.calls.map((call) => call[0])).toEqual(
    ['/api/v1/auth/login', '/api/v1/auth/mfa/verify', '/api/v1/auth/session']);
  expect(fetchMock.mock.calls[1]?.[1]?.body).toContain('"recovery":true');
  expect(fetchMock.mock.calls[1]?.[1]?.headers).toMatchObject({ 'X-CSRF-Token': 'bound' });
});
