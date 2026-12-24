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
 ACCOUNT_EXISTS: 'This user name is already taken. No account was created.',
 ACCOUNT_NOT_FOUND: 'This account no longer exists. Refresh the list.',
 ACCOUNT_STALE: 'Another administrator changed this account. Refresh the list and review it again.',
 APPROVAL_STEP_NOT_CURRENT: 'It is not this approver\u2019s turn yet. Nothing was recorded.',
 APPROVER_GROUP_UNAVAILABLE: 'The approver group is disabled or empty. Choose another group or add members to it.',
 APPROVER_UNAVAILABLE: 'An approver of this policy is disabled. An administrator must change the approvers first.',
 ASSIGNED_APPROVER_REQUIRED: 'Only the assigned approver can decide this. Nothing was recorded.',
 CANNOT_CHANGE_CURRENT_ACCOUNT: 'You cannot change your own account here. Another administrator can do it.',
 CANNOT_DISABLE_CURRENT_ACCOUNT: 'You cannot disable your own account. Another administrator can do it.',
 COLLABORATION_RESPONSE_REQUIRED: 'A question or a requested change is still open. The requester must answer it before anyone can decide.',
 CONNECTION_TEST_FAILED: 'The receiver did not accept the test message. Check its address, certificate and headers. No request was created.',
 APPROVER_CREDENTIAL_RESET: 'An administrator reset this account after the request was submitted, so it cannot decide this request. Ask an administrator to reassign it, or ask the requester to submit it again.',
 CONFIGURATION_V2_SAME_NAME: 'Two policies, two template sets or two integrations have the same name, so they could not be told apart in another installation. Rename one of them and export again.',
 CONFIGURATION_V2_TOO_LARGE: 'One file can hold up to 200 policies, 200 template sets and 200 integrations, and 400 KB. This is more than that.',
 DATABASE_BUSY: 'Grant is busy. Nothing was changed. Try again in a moment.',
 DECISION_ALREADY_RECORDED: 'This decision has already been recorded. Refresh to see it.',
 DELEGATE_UNAVAILABLE: 'The person you chose is disabled. Choose someone else.',
 DELEGATION_SELF_INVALID: 'You cannot delegate to yourself. Choose someone else.',
 DELEGATION_WINDOW_INVALID: 'The end must be later than the start and in the future.',
 DENIAL_REASON_REQUIRED: 'This policy requires a reason for a denial. Enter one and review the decision again.',
 DESTINATION_NOT_REGISTERED: 'This address is not approved for this installation. The server operator must add it to callback_urls in the Grant configuration and restart Grant. Nothing was saved.',
 DESTINATION_REQUIRES_HTTPS: 'The address must start with https://. Nothing was saved.',
 EMAIL_TEMPLATE_IN_USE: 'An active policy uses this template set, so it cannot be disabled.',
 EMAIL_TEST_FAILED: 'The mail server did not accept the test mail. Ask the server operator to check the mail settings.',
 ESCALATION_TARGET_UNAVAILABLE: 'This escalation target is disabled, empty or includes the requester. Choose another one.',
 INVALID_ACCOUNT: 'The password does not meet the requirements. No account was created.',
 INVALID_CALLBACK_HEADER: 'A callback header has an empty, too long or invalid name or value. Nothing was saved.',
 INVALID_DESTINATION: 'This is not a valid receiver address. Nothing was saved.',
 INVALID_INPUT: 'Some fields are missing or not valid. Check them and try again. Nothing was saved.',
 DECISION_REISSUE_AMBIGUOUS_SEAT: 'This person stands in for more than one approver, so a single new mail cannot be sent. Choose one of the assigned approvers.',
 DECISION_REISSUE_NOT_AVAILABLE: 'No decision mail can be sent to this person for this request. Choose someone who can still decide it, and check that the request is waiting and that no question or change is open.',
 INVALID_PASSWORD: 'The password does not meet the requirements. Nothing was changed.',
 MANAGEMENT_ACCESS_STALE: 'Another administrator changed the allowed networks. Reload this page and review them again.',
 MANAGEMENT_ADDRESS_UNVERIFIED: 'Grant cannot verify client addresses in this installation, so the restriction was not turned on.',
 MANAGEMENT_NETWORK_DENIED: 'Administrators cannot use Grant from this network. Connect from an allowed network.',
 MANAGEMENT_NETWORK_WOULD_LOCK_OUT: 'Your own address is not in this list, so saving it would lock you out. Nothing was changed.',
 MFA_NOT_ENROLLED: 'This account has no MFA to reset. Refresh the list.',
 PASSWORD_CHANGE_REJECTED: 'The current password is wrong, or the new one does not meet the requirements. Nothing was changed.',
 POLICY_MATCH_CONFLICT: 'Two active policies fit this request equally well. An administrator must make one of them more specific.',
 POLICY_TESTING_REQUIRED: 'Start testing this policy version first.',
 PROFILE_SELECTION_MISMATCH: 'Another policy applies to this kind of request, or this one is no longer active. Reload the request types and choose again.',
 RATE_LIMITED: 'Too many attempts. Wait a minute and try again.',
 REASSIGNMENT_TARGET_UNAVAILABLE: 'This person is disabled or is the requester. Choose someone else.',
 RECOVERY_RECONCILIATION_REQUIRED: 'Grant is paused after a restore. The server operator must finish the recovery first. Nothing was recorded.',
 REQUEST_EXPIRED: 'The time to decide has passed. The requester can submit a new request.',
 SELF_APPROVAL_PROHIBITED: 'You are an approver of this policy, so you cannot submit a request to it yourself.',
 SETTING_STALE: 'Another administrator changed this setting. Refresh it and review your change again. Nothing was saved.',
 SMTP_UNCONFIGURED: 'No mail server is configured. The server operator must set it up first.',
 STELLAR_TENANT_REQUIRED: 'Enter the Stellar Cyber tenant for this connection. Nothing was saved.',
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
