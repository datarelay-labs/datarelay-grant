import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import {
  accountChange, ManagementAccessSettings, networkLines, RoleAdministration,
  type ManagedAccount,
} from '../../src/access_administration';
import { ApiError, errorText } from '../../src/api';
import type { User } from '../../src/types';

const account: ManagedAccount = {
  id: 'user/1', displayName: 'kim', detail: 'kim@example.invalid', role: { value: 'member' },
  status: 'enabled', mfa: 'enabled', active_sessions: 2,
};
const admin: User = {
  id: 'a', username: 'admin', email: 'a@example.invalid', role: 'admin', mfa_enabled: false,
};

describe('Administrator access changes', () => {
  it('sends each reviewed change to one exact account endpoint', () => {
    const base = '/admin/users/user%2F1';
    expect(accountChange('enable', account)).toMatchObject({ method: 'POST', path: base + '/enable' });
    expect(accountChange('password', account)).toMatchObject({ method: 'POST', path: base + '/password' });
    expect(accountChange('mfa', account)).toMatchObject({ method: 'POST', path: base + '/mfa-reset' });
    expect(accountChange('role', account)).toMatchObject({
      method: 'PUT', path: base + '/role', body: { role: 'admin', expected_role: 'member' },
    });
    expect(accountChange('role', { ...account, role: { value: 'admin' } })).toMatchObject({
      body: { role: 'member', expected_role: 'admin' },
    });
  });

  it('states ended sessions and the effect on waiting requests before a credential reset', () => {
    for (const action of ['password', 'mfa'] as const) {
      const text = accountChange(action, account).points.join(' ');
      expect(text).toContain('2 active sessions will end');
      expect(text).toContain('Reassign them');
    }
    expect(accountChange('role', { ...account, active_sessions: 0 }).points.join(' '))
      .toContain('No session is active');
  });

  it('reads one network per line without inventing entries', () => {
    expect(networkLines(' 10.0.0.0/8 \n\n2001:db8::/32, 192.0.2.1/32\n')).toEqual([
      '10.0.0.0/8', '2001:db8::/32', '192.0.2.1/32',
    ]);
    expect(networkLines(' \n ')).toEqual([]);
  });

  it('shows no control before the server state is known', () => {
    const access = renderToStaticMarkup(createElement(ManagementAccessSettings));
    expect(access).toContain('Loading');
    expect(access).not.toContain('Review change');
    const roles = renderToStaticMarkup(createElement(RoleAdministration, { user: admin }));
    expect(roles).toContain('Neither role can approve a request it is not assigned to');
    expect(roles).not.toContain('Make administrator');
  });

  it('explains refusals in terms of what to do next', () => {
    expect(errorText(new ApiError(409, 'MANAGEMENT_NETWORK_WOULD_LOCK_OUT'))).toContain('lock you out');
    expect(errorText(new ApiError(409, 'APPROVER_CREDENTIAL_RESET'))).toContain('reassign');
    expect(errorText(new ApiError(409, 'ACCOUNT_STALE'))).toContain('review it again');
    expect(errorText(new ApiError(403, 'MANAGEMENT_NETWORK_DENIED'))).toContain('allowed network');
  });
});
