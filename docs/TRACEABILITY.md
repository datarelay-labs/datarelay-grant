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
| G10A decisions from mail | `decision_links.py`, `decision_otp.py`, `decision_mfa.py`, `decision_link_reissue.tsx` | S B I | Mail read in two mailboxes of a real provider |
| G11 DataRelay execution | `client.py`, `consumer_guard.py`, consume/result API | S I | X: Control's current candidate has no guard; one is ready as a private trial branch for its team ([G11](G11_EXTERNAL_ACCEPTANCE.md)) |
| G11 Stellar Cyber | Same request API, `feedback_guard.py` | S | X: no approved test tenant or receiver |
| G12 package and lifecycle | `schema_contract.py`, `db.py`, `deploy/grantctl.py`, `tools/build_candidate.py` | S I | Release approval, one license for all DataRelay products |
| PF-01/02 Foundation and shared shell | `web/foundation*.lock.json`, `grant_control_*` | S B I | Hosted web CI needs the owner to set up Foundation read access |
| PF-03 accounts, roles, MFA, sessions, networks | `account_admin.py`, `totp.py`, `management_access.py`, `access_administration.tsx` | S B I | – |
| PF-04 host settings | Read-only facts | S B I | HTTPS, SMTP and database restore stay with the server operator |
| PF-05 user acceptance | `tests/acceptance` (also with a screen reader), `web/tests/browser` | B I | People other than the developers, real mailboxes |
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
| A connected system could send 120 requests a minute, not the documented 600, and each one waited for the database | Bursts were refused; submissions slowed each other | Counted in memory at 600; `test_request_rate_limits.py` |
| Under load a request kept the write lock while waiting for its turn on the processor, and every write copied the whole log | Submissions took up to 13 seconds on a busy host, under 4.5 seconds now | Shorter turns between threads, one connection kept open; load profile |
| Sent mails, with decision links and PINs, stayed in the database for ever, about 70 KB for each request | Secrets kept without need; slow start, backup and upgrade | Emptied when the request is finished; `test_finished_mail.py` |
| An upgrade gave a new version 40 seconds to start, whatever the size of the database | A good upgrade of a large installation would have been undone | Time follows the database size; `grantctl.py` |
| With a screen reader, a changed page, an error and a recorded decision were not announced, and a review was read in random order | People who cannot see the screen could not decide safely | Page name, messages and review are announced; `tests/acceptance/screen_reader.sh` |
| Some controls were too small to tap | Hard to use on a phone | At least 24 pixels; `touch-and-zoom.spec.ts` |
| Two administrators could overwrite each other's verification minimum or branding | A stricter setting could be lost unnoticed | The older change is refused; `test_setting_conflicts.py` |
| Messages used internal words such as "PUT", "CAS" and codes | A first-time user could not tell what to do | Plain wording; unit and browser tests |
| The package did not contain the licenses of the code compiled into the console | Those licenses require it | `THIRD-PARTY-NOTICES.txt`; `test_candidate_integrity.py` |
| A list of 100 requests asked the database 700 times, every request read the schema again, and all readers together took the processor from whoever was writing | With 50 people at work a submission took 1.6 seconds on two free cores and up to 11 on a busy host, where some were refused | One set of queries per page, connections kept open, two readers at a time; `test_request_rate_limits.py`, load profile |
| The sign-in page and System management described DataRelay Control | A customer could not tell which product this is | Grant's own words in the shared pages; `login.spec.ts`, `login.test.ts` |
| For administrators "New request" also marked "All requests" in the menu | Two current pages | One entry on every page; `grant-control-shell-consumer.test.ts` |
| An approver had to pass all status details before reaching Approve and Deny, and "Review message" was the most prominent button | Slow and easy to miss, above all on a phone | The decision follows the exact action; `request-grant-scope.test.ts` |
| While it loaded, the policy page called an established installation a first-time setup | A wrong statement for a moment; found because a browser test depended on it | Neutral title until the facts are known; `admin-first-run-setup.test.ts` |
| Up to forty requests ran at once, although Python runs one thread at a time; a request that held the write lock waited for all others after each query | With 50 people who never pause on a busy host, half of all submissions and decisions took over two seconds | A few at a time, the rest wait before they start. Half the time on that host; `test_request_rate_limits.py`, load profile |
| Requests that waited for the write lock or for a long audit export took the places of everybody else | Four administrators who exported a large audit log slowed everybody from 130 to 9 answers per second; while another program held the write lock, no page opened | One place is left to readers, test mails and the audit log have places of their own, and waiting ends after ten seconds; `test_request_rate_limits.py`, contention profile |
| All sign-ins of an installation shared one limit | Someone who kept guessing passwords from one address stopped everybody from signing in | One limit per verified address; `test_request_rate_limits.py` |
| The export of policies and templates allowed 30 of each, and an import more than 64 KB was refused, although the page says 400 KB | A server error with the 31st policy; a file that Grant had exported could not be imported | 200 of each, 400 KB in both directions, and a message that says what is wrong; `test_configuration_v2_import.py` |
| Lists inside an action, such as several destinations, were shown to the approver as one line of code | The address that the approval is about was hard to find | One field per line, also on the page behind the mail; `request-action-summary.test.ts` |
| A person's own requests were found by reading every request | The page became slower with every request ever made, and with 20,000 of them took a third of the server's time from everyone else | Index (schema v17) and a narrower query; `test_schema_contract.py`, load profile |
| The client library reused a connection up to the moment at which servers close it, five seconds | A claim could end without an answer, which nobody may simply repeat | An idle connection is dropped after two seconds; `test_client_response_contract.py` |
| The check for private files looked only at the present files | A private package committed and removed again would have stayed public unnoticed, as happened before | Every new commit and the whole history are searched, without a secret; `test_no_private_artifacts.py` |
| The load profile did not measure decisions or a requester's own list while others work | No answer to "how long does an approver wait" | Both are measured, conditions and target are reported apart; `load_profile.py` |
| Dependencies with known vulnerabilities | cryptography, Pillow, certifi, OpenTelemetry | Updated |
