/** Administrator control of other accounts, sessions and management access.
 *
 * Every write is reviewed first and sent once. The server checks the current
 * administrator, the exact target and stale state again; hiding a button here
 * never grants or removes authority.
 */
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Alert, Button, Card, StatusBadge, TextField } from '@datarelay-labs/foundation';
import { GRANT_PASSWORD_GUIDANCE, isValidGrantPassword } from './admin_account_create_review';
import { api } from './api';
import { Select, TextArea, useTask } from './common';
import { formatDisplayIso } from './display_timezone';
import type { User } from './types';

type Role = User['role'];
export type ManagedAccount = {
  id: string; displayName: string; detail: string; role: { value: Role };
  status: 'enabled' | 'disabled'; mfa: 'enabled' | 'not_enrolled'; active_sessions: number;
};
export type ManagedSession = {
  id: string; user_id: string; username: string; role: Role;
  created_at: string; expires_at: string; current: boolean;
};
export type ManagementAccess = {
  networks: string[]; revision: number; enforced: boolean;
  client_address: string | null; address_verified: boolean;
};

export const roleLabel = (role: Role) => (role === 'admin' ? 'Administrator' : 'Member');
const plural = (count: number, noun: string) => `${count} ${noun}${count === 1 ? '' : 's'}`;

const WAITING_REQUESTS = 'Requests already waiting for this person cannot be decided by signing in '
  + 'to the account afterwards. Reassign them, or ask the requester to submit again.';

/** A reviewed change: what will happen, then one explicit confirmation. */
function Review({ title, children, confirm, danger, busy, blocked = false, onConfirm, onBack }: {
  title: string; children: ReactNode; confirm: string; danger?: boolean; busy: boolean;
  blocked?: boolean; onConfirm: () => void; onBack: () => void;
}) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    panel.current?.focus({ preventScroll: true });
    panel.current?.scrollIntoView({ block: 'nearest' });
  }, []);
  return (
    <div ref={panel} tabIndex={-1} role="group" aria-label={title} className="grant-admin-account-review">
      <Card title={title}>
        <div className="grant-stack">{children}</div>
        <div className="grant-actions">
          <Button variant="secondary" disabled={busy} onClick={onBack}>Back</Button>
          <Button variant={danger ? 'danger' : 'primary'} disabled={busy || blocked}
            onClick={onConfirm}>{confirm}</Button>
        </div>
      </Card>
    </div>
  );
}

function Loading({ error, busy, retry }: { error: string; busy: boolean; retry: () => void }) {
  return error
    ? <Button variant="secondary" disabled={busy} onClick={retry}>Try again</Button>
    : <p role="status">Loading…</p>;
}

type AccountAction = 'enable' | 'password' | 'mfa' | 'role';

/** The change each reviewed action sends, and what the administrator is told. */
export function accountChange(action: AccountAction, account: ManagedAccount) {
  const name = account.displayName;
  const base = '/admin/users/' + encodeURIComponent(account.id);
  const sessions = account.active_sessions
    ? `${plural(account.active_sessions, 'active session')} will end.` : 'No session is active.';
  if (action === 'enable') return {
    title: `Enable ${name}`, confirm: 'Enable account', method: 'POST', path: base + '/enable',
    points: [`${name} can sign in again with the existing password and MFA.`,
      'Approver groups and policies that still include this person become usable again.'],
    done: `${name} can sign in again.`,
  };
  if (action === 'password') return {
    title: `Reset password for ${name}`, confirm: 'Reset password', method: 'POST',
    path: base + '/password',
    points: [`The current password stops working. ${sessions}`, WAITING_REQUESTS,
      'Give the new password to the person privately. Grant does not send it.'],
    done: `Password reset for ${name}. Share the new password privately.`,
  };
  if (action === 'mfa') return {
    title: `Reset MFA for ${name}`, confirm: 'Reset MFA', method: 'POST', path: base + '/mfa-reset',
    points: [`The authenticator and recovery codes stop working. ${sessions}`, WAITING_REQUESTS,
      `${name} signs in with a password only until MFA is set up again.`],
    done: `MFA removed for ${name}. Ask them to set it up again.`,
  };
  const next: Role = account.role.value === 'admin' ? 'member' : 'admin';
  return {
    title: `Make ${name} ${next === 'admin' ? 'an administrator' : 'a member'}`,
    confirm: `Change to ${roleLabel(next).toLowerCase()}`, method: 'PUT', path: base + '/role',
    points: [next === 'admin'
      ? `${name} will manage accounts, policies, integrations and system settings.`
      : `${name} will lose all administration access and keep requests and approvals.`,
    `${sessions} The new role applies at the next sign-in.`],
    done: `${name} is now ${next === 'admin' ? 'an administrator' : 'a member'}.`,
    body: { role: next, expected_role: account.role.value },
  };
}

/** Accounts as saved; `revision` reloads them after a change made elsewhere on the page. */
function useAccounts(revision: string) {
  const task = useTask();
  const [accounts, setAccounts] = useState<ManagedAccount[] | null>(null);
  const load = async () => setAccounts(await api<ManagedAccount[]>('/admin/users'));
  useEffect(() => {
    // Keep the notice from the change that caused this reload.
    if (accounts) load().catch(() => setAccounts(null));
    else void task.run(load);
  }, [revision]);
  return { task, accounts, load };
}

function AccountTable({
  user, title, description, action, describe, available, label, onChanged, revision = '',
}: {
  user: User; title: string; description: string; action: (account: ManagedAccount) => AccountAction;
  describe: (account: ManagedAccount) => ReactNode;
  available: (account: ManagedAccount) => boolean;
  label: (account: ManagedAccount) => string; onChanged?: () => void; revision?: string;
}) {
  const { task, accounts, load } = useAccounts(revision);
  const [selected, setSelected] = useState<ManagedAccount | null>(null);
  const [password, setPassword] = useState('');
  const change = selected ? accountChange(action(selected), selected) : null;
  const needsPassword = selected !== null && action(selected) === 'password';

  async function confirm() {
    if (!change) return;
    const body = needsPassword ? { new_password: password } : 'body' in change ? change.body : undefined;
    // Clear the reviewed intent first: an uncertain response is never re-sent.
    setSelected(null);
    setPassword('');
    await api(change.path, change.method, body);
    task.setNotice(change.done);
    await load();
    onChanged?.();
  }

  return (
    <Card title={title} description={description}>
      {task.feedback}
      {!accounts ? <Loading error={task.error} busy={task.busy} retry={() => void task.run(load)} /> : (
        <div className="grant-table-scroll">
          <table className="grant-table">
            <thead><tr><th>Account</th><th>Status</th><th>Action</th></tr></thead>
            <tbody>{accounts.map((account) => (
              <tr key={account.id}>
                <td><strong>{account.displayName}</strong><small>{account.detail}</small></td>
                <td>{describe(account)}</td>
                <td>{account.id === user.id ? <small>Your account</small>
                  : available(account) ? (
                    <Button variant="secondary" disabled={task.busy}
                      aria-label={`${label(account)}: ${account.displayName}`}
                      onClick={() => { setPassword(''); setSelected(account); }}>
                      {label(account)}
                    </Button>
                  ) : <small>No action needed</small>}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {change ? (
        <Review key={change.title} title={change.title} confirm={change.confirm} busy={task.busy}
          danger={change.confirm !== 'Enable account'}
          blocked={needsPassword && !isValidGrantPassword(password)}
          onBack={() => { setSelected(null); setPassword(''); }}
          onConfirm={() => void task.run(confirm)}>
          <ul>{change.points.map((point) => <li key={point}>{point}</li>)}</ul>
          {needsPassword ? (
            <TextField label="New password" type="password" autoComplete="new-password" required
              hint={GRANT_PASSWORD_GUIDANCE} value={password}
              onChange={(event) => setPassword(event.target.value)} />
          ) : null}
        </Review>
      ) : null}
    </Card>
  );
}

const enabledBadge = (account: ManagedAccount) => (
  <StatusBadge tone={account.status === 'enabled' ? 'success' : 'neutral'}>
    {account.status === 'enabled' ? 'Enabled' : 'Disabled'}
  </StatusBadge>
);

export function AccountRecovery({ user, revision, onChanged }: {
  user: User; revision: string; onChanged: () => void;
}) {
  return <AccountTable user={user} revision={revision} onChanged={onChanged} title="Restore access"
    description="Enable a disabled account, or set a new password for someone who cannot sign in."
    action={(account) => (account.status === 'disabled' ? 'enable' : 'password')}
    describe={enabledBadge} available={() => true}
    label={(account) => (account.status === 'disabled' ? 'Enable' : 'Reset password')} />;
}

export function MfaAdministration({ user }: { user: User }) {
  return <AccountTable user={user} title="Multi-factor authentication"
    description="See who has MFA. Reset it when someone loses their authenticator and recovery codes."
    action={() => 'mfa'} available={(account) => account.mfa === 'enabled'}
    label={() => 'Reset MFA'}
    describe={(account) => (
      <StatusBadge tone={account.mfa === 'enabled' ? 'success' : 'warning'}>
        {account.mfa === 'enabled' ? 'MFA on' : 'MFA not set up'}
      </StatusBadge>
    )} />;
}

export function RoleAdministration({ user }: { user: User }) {
  return (
    <div className="grant-stack">
      <Card title="What each role can do">
        <dl className="grant-facts">
          <dt>Administrator</dt><dd>Manages accounts, approver groups, policies, integrations,
            notifications, audit and system settings.</dd>
          <dt>Member</dt><dd>Submits requests and decides requests assigned to them.</dd>
        </dl>
        <p>Neither role can approve a request it is not assigned to. Approvers are chosen in
          <a href="/approvers"> Approver groups</a> and <a href="/profiles">Approval policies</a>.</p>
      </Card>
      <AccountTable user={user} title="Account roles"
        description="Changing a role ends that person's sessions."
        action={() => 'role'} available={(account) => account.status === 'enabled'}
        label={(account) => (account.role.value === 'admin' ? 'Make member' : 'Make administrator')}
        describe={(account) => <>{roleLabel(account.role.value)}
          {account.status === 'disabled' ? <small>Disabled</small> : null}</>} />
    </div>
  );
}

export function SessionAdministration() {
  const task = useTask();
  const [sessions, setSessions] = useState<ManagedSession[] | null>(null);
  const [filter, setFilter] = useState('');
  const [selected, setSelected] = useState<{ session: ManagedSession; all: boolean } | null>(null);
  const load = async () => setSessions(await api<ManagedSession[]>('/admin/sessions'));
  useEffect(() => { void task.run(load); }, []);
  const people = [...new Set((sessions ?? []).map((row) => row.username))].sort();
  const shown = (sessions ?? []).filter((row) => !filter || row.username === filter);

  async function confirm() {
    if (!selected) return;
    const { session, all } = selected;
    setSelected(null);
    await api(all ? `/admin/users/${encodeURIComponent(session.user_id)}/sessions`
      : `/admin/sessions/${encodeURIComponent(session.id)}`, 'DELETE');
    task.setNotice(all ? `All sessions for ${session.username} ended.`
      : `One session for ${session.username} ended.`);
    await load();
  }

  return (
    <Card title="Signed-in sessions"
      description="Everyone currently signed in. Ending a session signs that browser out immediately.">
      {task.feedback}
      {!sessions ? <Loading error={task.error} busy={task.busy} retry={() => void task.run(load)} /> : (
        <div className="grant-stack">
          <Select label="Account" value={filter} required={false} onChange={setFilter}>
            <option value="">All accounts</option>
            {people.map((name) => <option key={name} value={name}>{name}</option>)}
          </Select>
          <p aria-live="polite">{plural(shown.length, 'session')}</p>
          <div className="grant-table-scroll">
            <table className="grant-table">
              <thead><tr><th>Account</th><th>Signed in</th><th>Expires</th><th>Action</th></tr></thead>
              <tbody>{shown.map((row) => (
                <tr key={row.id}>
                  <td><strong>{row.username}</strong><small>{roleLabel(row.role)}</small></td>
                  <td>{formatDisplayIso(row.created_at)}</td>
                  <td>{formatDisplayIso(row.expires_at)}</td>
                  <td>{row.current ? <small>This session</small> : (
                    <div className="grant-actions">
                      <Button variant="secondary" disabled={task.busy}
                        aria-label={`End session: ${row.username}, signed in ${formatDisplayIso(row.created_at)}`}
                        onClick={() => setSelected({ session: row, all: false })}>End session</Button>
                      {(sessions ?? []).filter((item) => item.user_id === row.user_id).length > 1
                        && !(sessions ?? []).some((item) => item.current && item.user_id === row.user_id)
                        ? <Button variant="ghost" disabled={task.busy}
                          onClick={() => setSelected({ session: row, all: true })}>
                          End all for {row.username}</Button> : null}
                    </div>
                  )}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </div>
      )}
      {selected ? (
        <Review key={selected.session.id + String(selected.all)} danger busy={task.busy}
          title={selected.all ? `End all sessions for ${selected.session.username}`
            : `End session for ${selected.session.username}`}
          confirm={selected.all ? 'End all sessions' : 'End session'}
          onBack={() => setSelected(null)} onConfirm={() => void task.run(confirm)}>
          <p>They are signed out immediately and any unsaved work in that browser is lost. The
            account stays enabled, so they can sign in again.</p>
        </Review>
      ) : null}
    </Card>
  );
}

/** Split the editor text into one network per non-empty line. */
export function networkLines(text: string): string[] {
  return text.split(/[\n,]/).map((line) => line.trim()).filter(Boolean);
}

export function ManagementAccessSettings() {
  const task = useTask();
  const [saved, setSaved] = useState<ManagementAccess | null>(null);
  const [draft, setDraft] = useState('');
  const [reviewed, setReviewed] = useState<string[] | null>(null);
  async function load() {
    const current = await api<ManagementAccess>('/admin/management-access');
    setSaved(current);
    setDraft(current.networks.join('\n'));
  }
  useEffect(() => { void task.run(load); }, []);

  async function confirm() {
    if (!reviewed || !saved) return;
    const networks = reviewed;
    setReviewed(null);
    const current = await api<ManagementAccess>('/admin/management-access', 'PUT', {
      networks, expected_revision: saved.revision,
    });
    setSaved(current);
    setDraft(current.networks.join('\n'));
    task.setNotice(current.enforced
      ? 'Administrators can now sign in only from the listed networks.'
      : 'Administrators can sign in from any network.');
  }

  const unchanged = saved !== null
    && JSON.stringify(networkLines(draft)) === JSON.stringify(saved.networks);
  return (
    <Card title="Administrator networks"
      description="Limit where administrators can use Grant. Requesters, approvers, email approvals and integrations are not affected.">
      {task.feedback}
      {!saved ? <Loading error={task.error} busy={task.busy} retry={() => void task.run(load)} /> : (
        <div className="grant-stack">
          <dl className="grant-facts">
            <dt>Restriction</dt><dd>{saved.enforced
              ? `On, ${plural(saved.networks.length, 'network')}` : 'Off, any network'}</dd>
            <dt>Your address</dt><dd>{saved.client_address ?? 'Not verified'}</dd>
          </dl>
          {!saved.address_verified ? (
            <Alert tone="warning" title="Client addresses are not verified">
              Grant sees only the reverse proxy, so it cannot tell where a person connects from.
              Ask the installation operator to configure the proxy and set
              trust_proxy_client_address to true before turning this on.
            </Alert>
          ) : null}
          <TextArea label="Allowed networks, one per line (for example 10.20.0.0/16)"
            value={draft} onChange={(value) => { setDraft(value); setReviewed(null); }} />
          <Button variant="secondary" disabled={task.busy || unchanged
            || (!saved.address_verified && networkLines(draft).length > 0)}
            onClick={() => setReviewed(networkLines(draft))}>Review change</Button>
        </div>
      )}
      {reviewed && saved ? (
        <Review key={reviewed.join()} danger={reviewed.length > 0} busy={task.busy}
          title={reviewed.length ? 'Limit administrator networks' : 'Remove the restriction'}
          confirm={reviewed.length ? 'Apply restriction' : 'Remove restriction'}
          onBack={() => setReviewed(null)} onConfirm={() => void task.run(confirm)}>
          {reviewed.length ? <>
            <ul>{reviewed.map((item) => <li key={item}>{item}</li>)}</ul>
            <p>Administrators outside these networks lose access immediately, including people who
              are signed in now. Grant refuses a list that does not include your own address.</p>
          </> : <p>Administrators will be able to sign in from any network that reaches Grant.</p>}
        </Review>
      ) : null}
    </Card>
  );
}
