# Administrator manual

For people who configure and operate Grant in the web console. Installation is in
the [install guide](INSTALL_GUIDE.md); daily use by requesters and approvers is in
the [user guide](USER_GUIDE.md).

Administrators decide **who approves what and how**. They cannot approve on
someone else's behalf.

## First setup

**Workflow setup** shows these steps and what is still missing.

1. **System management → User Management.** Create one account per person, each
   with its own mail address. *Administrator* configures Grant; *Member* requests
   and approves.
2. **Approver groups.** Needed only when more than one person may or must approve.
3. **Integrations.** Register the receiving system and its callback address. The
   address must already be listed in the installation's `callback_urls`. Use
   **Test connection**; it sends a diagnostic message, never an approval.
4. **Notification templates.** Optional. Save the draft, review the preview, then
   **Review & publish**. Unpublished changes are not used.
5. **Approval policies.** Create a draft, choose **Test**, then **Activate**. Only
   active policies appear to requesters.
6. Ask a requester to submit a first request and an approver to decide it.

Turn on MFA for your own account in **Account & Security** before real use.

## Policies

| Setting | Effect |
| --- | --- |
| Approval mode | One person, any one of a group, all, a number of them, or one after another in order |
| Deadline | When an undecided request expires. Hold does not extend it. |
| Grant validity | How long an approval may be used after it is given |
| Reminders | Interval and maximum number |
| Decision verification | What an approver must prove when deciding from mail: PIN, PIN and one-time code, or PIN and MFA |
| Denial reason | Makes a reason mandatory |

Changing a policy, template or group affects new requests only. If two
administrators edit the same item, the second one is told to reload; nothing is
overwritten. The integration's minimum verification always wins over a weaker
policy, also for links that were already sent.

A code sent to the same mailbox as the link does not prove a second factor. Use
the MFA option where that matters.

## Accounts and access

**System management → Access & security**

- Disable, enable, change role, reset password or MFA, and end sessions. You
  cannot disable, demote or reset yourself.
- After you reset a password or MFA, that person cannot decide requests that were
  already waiting. Reassign those requests, or have them submitted again.
- **Management Access** limits the networks administrators can use. See
  [Operations](OPERATIONS.md#accounts-sessions-and-administrator-networks).

If no administrator can sign in, use `account-recover` or
`management-access-clear` on the server. Both are audited.

## Credentials for connected systems

In **Integrations → Credential tools**, issue a separate credential for each use:

| Used by | Scopes |
| --- | --- |
| System that asks for approval | `request:create`, `request:read` |
| System that carries out the action | `request:read`, `grant:consume`, `result:write` |

The value is shown once. Revoking takes effect immediately. A credential can never
make a decision.

## Daily operation

| Situation | Where | What to do |
| --- | --- | --- |
| Approver is absent | All requests → request | **Reassign** to another person, or let the approver set up a delegation |
| Mail or callback failed | Operations, or Notification templates → Delivery Health | Fix the cause, then **Resend**. This repeats the message, never the action. |
| Mail link lost or expired | All requests → request | **Send a new decision mail**; older links stop working |
| Outcome shows *Unknown* | Request detail | Check the executing system. Do not submit the action again until you know. |
| Who decided what, and when | Audit explorer | Filter, open the request's evidence, export CSV or JSON |

*Delivered* means the mail server or receiver accepted the message. It does not
prove that a person read it or that an action succeeded.

## What the console does not do

SMTP, HTTPS, network addresses and callback addresses are changed on the server.
Audit retention and database restore are not available in the console, and the
page says so. **Backup & Import** moves policy drafts between installations; it is
not a database backup.
