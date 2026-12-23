# Grant 1.0 roadmap traceability

One row per roadmap workstream: what exists, how it was checked, and what is
still open. Results of a specific commit (CI, installed acceptance, browser runs)
are recorded in Draft PR #102 and Work Packet #67, never here, because a commit
cannot contain its own results.

Levels: **S** source tests, **B** browser scenarios on a real local server,
**I** scripted acceptance of an installed package
([how to run](OPERATIONS.md#installed-package-acceptance)), **X** real external
product or provider.

| Workstream | Implementation | Checked at | Still open |
| --- | --- | --- | --- |
| G1 policy lifecycle | `policy.py`, `core.py`, `policies.tsx` | S B I | – |
| G2 notification templates | `mail_templates.py`, `email_*.py`, template workbench | S B I | Rendering in Gmail, Outlook and Apple Mail clients |
| G3 groups and multi-approval | `core.py`, `approval_mail.py` | S B I | – |
| G4 delegation, escalation, reassignment | `core.py`, `delegations.tsx`, `request_admin.tsx` | S B I | – |
| G5 collaboration, replacement | `core.py`, `collaboration.tsx` | S B I | – |
| G6 approval inbox | `core.py`, `request_inbox*.tsx` | S B I | – |
| G7 operations and exceptions | `operations.py`, `operations*.tsx` | S B I | – |
| G8 integrations, credentials | `integration_diagnostics.py`, `integrations.tsx` | S B I | – |
| G9 audit, export, draft portability | `audit_evidence.py`, `configuration_portability_v2.py` | S B I | Audit retention is not implemented; the console says so |
| G10 security hardening | `auth.py`, `app.py`, `management_access.py` | S B I | Independent penetration test |
| G10A decisions from mail | `decision_links.py`, `decision_otp.py`, `decision_mfa.py`, `decision_link_reissue.tsx` | S B I | Two mailboxes of a real provider |
| G11 DataRelay execution | `client.py`, `consumer_guard.py`, consume/result API | S I | X: Control has not merged its guard ([G11](G11_EXTERNAL_ACCEPTANCE.md)) |
| G11 Stellar Cyber | Same request API, `feedback_guard.py` | S | X: no approved test tenant or receiver |
| G12 package and lifecycle | `schema_contract.py`, `db.py`, `deploy/grantctl.py`, `tools/build_candidate.py` | S I | Release approval, license decision |
| PF-01/02 Foundation and shared shell | `web/foundation*.lock.json`, `grant_control_*` | S B I | Hosted web CI needs the owner to set up Foundation read access |
| PF-03 accounts, roles, MFA, sessions, networks | `account_admin.py`, `totp.py`, `management_access.py`, `access_administration.tsx` | S B I | – |
| PF-04 host settings | Read-only facts | S B I | HTTPS, SMTP and database restore stay with the server operator |
| PF-05 user acceptance | `tests/acceptance`, `web/tests/browser` | B I | People other than the developers, real mailboxes |
| PF-06 release | – | – | Owner approval |
| GRANT-TOOL-1 to 4 (engineering tools) | Not started | – | Development process only, no product effect; tracked in #37 |

## Defects found and fixed while completing 1.0

| Finding | Effect | Fix and regression test |
| --- | --- | --- |
| An incomplete database was reported healthy, backed up and restored (#82) | Loss of approval records could go unnoticed | One schema contract for all paths; `test_schema_contract.py` |
| All callers shared one request limit behind the proxy | One busy system blocked everyone | Limit per caller; `test_request_rate_limits.py` |
| Every request, even reading, wrote to the database for its limit | On a slow disk requests failed with an internal error | Counted in memory; a busy database answers 503; `test_request_rate_limits.py` |
| Lists read every delivery ever made, once per row, and the worker held the write lock every second | An inbox took a minute with 20,000 requests; submissions timed out | Indexes (schema v16), narrower queries, no lock when nothing is due, writes in order of arrival; `test_schema_contract.py`, load profile with real history |
| A backup that ran out of disk space left a temporary file with private data | Private data outside the protected database | Removed on every failure, message names the cause; `test_backup_restore_private_publication.py` |
| Mail PIN and code checks shared one limit behind the proxy | One person could block every mail decision | Same rule for mail decisions; `test_request_rate_limits.py` |
| Callbacks trusted only the bundled public CAs | Receivers with a private certificate could not be used | Host trust store; `test_private_ca_transport.py` |
| A public port such as 8443 was also used internally | Grant and the proxy competed for the port | `listen_port`; `test_native_installation.py` |
| Someone confirming from mail did not see parameters, reason or requester | Approval of details that were not shown | Shown before confirmation; `test_audit_evidence.py` |
| Requester missing on the request page, audit showed only account IDs | Hard to judge or reconstruct a decision | Names added; `test_audit_evidence.py` |
| No page offered a new decision mail | A lost mail could not be replaced | Request page; `decision-mail-reissue.spec.ts` |
| Account name, buttons, menu icon and light-theme logo hard or impossible to read | Unusable for some people | `readable-contrast.spec.ts` checks every page in both themes |
| The server needed a private Foundation package that was stored in this public repository | Merging would have published it on `main` | Own RFC 6238 code check, identical results; `test_totp.py`, `test_no_private_artifacts.py` |
| Dependencies with known vulnerabilities | cryptography, Pillow, certifi, OpenTelemetry | Updated |
