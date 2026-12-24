/** Same-origin authenticated product adapter; mutations are never blindly retried. */
export class ApiError extends Error {
 status: number;
 code: string;
 constructor(status: number, code: string) {
  super(code); this.name = 'ApiError'; this.status = status; this.code = code;
 }
}
let csrf = '';
export function setCsrf(value: string): void { csrf = value; }
export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
 if (!/^\/[a-zA-Z0-9_/?=&.:%-]*$/.test(path) || path.startsWith('//') || path.includes('..')) throw new ApiError(0, 'INVALID_API_PATH');
 const controller = new AbortController();
 const timer = setTimeout(() => controller.abort(), 15000);
 try {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (method !== 'GET') headers['X-CSRF-Token'] = csrf;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/v1' + path, {
   method, headers, credentials: 'same-origin', redirect: 'error', cache: 'no-store',
   signal: controller.signal, ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new ApiError(response.status, typeof data?.error?.code === 'string' ? data.error.code : 'REQUEST_FAILED');
  if (data === null) throw new ApiError(response.status, 'INVALID_SERVER_RESPONSE');
  return data as T;
 } finally { clearTimeout(timer); }
}
const ERROR_TEXT: Readonly<Record<string, string>> = {
 ACCOUNT_NOT_FOUND: 'This account no longer exists. Refresh the list.',
 ACCOUNT_STALE: 'Another administrator changed this account. Refresh the list and review it again.',
 APPROVER_CREDENTIAL_RESET: 'An administrator reset this account after the request was submitted, so it cannot decide this request. Ask an administrator to reassign it, or ask the requester to submit it again.',
 DATABASE_BUSY: 'Grant is busy. Nothing was changed. Try again in a moment.',
 DECISION_REISSUE_AMBIGUOUS_SEAT: 'This person stands in for more than one approver, so a single new mail cannot be sent. Choose one of the assigned approvers.',
 DECISION_REISSUE_NOT_AVAILABLE: 'No decision mail can be sent to this person for this request. Choose someone who can still decide it, and check that the request is waiting and that no question or change is open.',
 INVALID_PASSWORD: 'The password does not meet the requirements. Nothing was changed.',
 MANAGEMENT_ACCESS_STALE: 'Another administrator changed the allowed networks. Reload this page and review them again.',
 MANAGEMENT_ADDRESS_UNVERIFIED: 'Grant cannot verify client addresses in this installation, so the restriction was not turned on.',
 MANAGEMENT_NETWORK_DENIED: 'Administrators cannot use Grant from this network. Connect from an allowed network.',
 MANAGEMENT_NETWORK_WOULD_LOCK_OUT: 'Your own address is not in this list, so saving it would lock you out. Nothing was changed.',
 MFA_NOT_ENROLLED: 'This account has no MFA to reset. Refresh the list.',
 SESSION_NOT_FOUND: 'This session has already ended. Refresh the list.',
};
export function errorText(error: unknown): string {
 if (error instanceof ApiError) {
  if (error.code === 'INVALID_MFA_CODE') return 'This code was not accepted. Wait for the next code in your authenticator and enter it right away.';
  if (error.code === 'INVALID_CREDENTIALS') return 'The user name or password is not correct, or this account is disabled.';
  if (error.status === 401) return 'Sign in again or complete MFA. No action was retried.';
  if (error.status === 409 && error.code === 'APPROVER_GROUP_STALE') return 'Another administrator changed this group. Review and reload the saved group before retrying.';
  if (error.status === 409 && error.code === 'POLICY_STALE') return 'This policy has a newer saved version. Return to Policies, reopen the latest saved version, then review your edits before saving again. No changes from this attempt were saved.';
  if (error.status === 409 && error.code === 'EMAIL_TEMPLATE_STALE') return 'A newer template saved revision exists. Select Refresh saved template set, review the latest revision, then retry the save. No changes from this attempt were saved.';
  if (error.status === 409 && error.code === 'EMAIL_TEMPLATE_UNPUBLISHED') return 'The selected custom email template is saved but not published. In Notification templates, open the saved set, verify its current preview, then select Review & publish and Confirm publication. Return to the policy and run its isolated test again. No policy activation occurred.';
  const known = ERROR_TEXT[error.code];
  if (known) return known;
  if (error.status === 409) return 'The request changed or is no longer actionable. Refresh before deciding. (' + error.code + ')';
  return error.code.replaceAll('_', ' ');
 }
 if (error instanceof Error && error.message === 'TEMPLATE_SAVE_SOURCE_CHANGED') {
  return 'The saved template changed since your draft was opened. No save request was sent from this attempt. Copy any unsaved edits, return to Email Templates, reopen the current saved template, and review your changes again.';
 }
 if (error instanceof Error && error.message === 'TEMPLATE_SAVE_NAME_EXISTS') {
  return 'A saved email template already uses this name. No new set was created. Choose another template name and review the draft save again.';
 }
 return 'The service could not be reached. Check the current request before retrying.';
}
