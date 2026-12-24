# G11 DataRelay and Stellar external acceptance

Observed 2026-10-08 by read-only inspection. This document is an acceptance
readiness ledger, not an external integration PASS. Authority: Grant 1.0
Product Standard, Roadmap G11, Integration Contract, Full User E2E.

## 2026-12-24 what is needed to run X-001 to X-009

**Control.** Its current candidate, Draft PR #476 (last checked at `527fb8f`, installed on
`dev-drcontrol` and still being developed), has no Grant guard. The guard of PR #420 does
not merge with it and had two defects: an approval named the destination only by number, so
its address could change between approval and sending, and a denied or expired reservation
blocked its record for ever.

A private trial branch on top of that candidate replaces the guard. It was never pushed;
the Control team decides whether to take it over. In it

- an approval covers the record, the exact events and, for every destination, its number,
  route, name, type, address and a version of everything else that decides where and how the
  events arrive: full address, credentials, headers, format and prefix;
- one gate in each of the three functions that send stored events (logs replay, Replay
  Center, quarantine release) compares this with the values it is about to send, asks Grant,
  claims once, notes the attempt and hands exactly the compared settings to the sender. A
  test fails when a new place sends to a destination without being known;
- repeats that fetch the source again (time range, checkpoint, backfill) are refused while
  approvals are required, because nobody can approve events that are not known yet;
- a reservation that never sent can be released when Grant has denied, expired or cancelled
  it, or when what would be sent has changed. A new approval is needed then. After an attempt
  nothing can be released or repeated: a result that is not proven stays "unknown" until a
  person finds the events at the destination;
- there are settings, operator endpoints for request, execution, release and confirmation, and
  the result is reported to Grant.

Before X-001 to X-005 can run, the Control team has to review and take over that branch,
build a screen for these endpoints, install that version with the approval turned on, and name
a stream and a destination that may receive test data. Grant needs no change: an action takes
any parameters, and all of them are part of what is approved and consumed. Its pages show each
destination with its address on lines of their own.

**Stellar Cyber.** Requests go out through the Universal Webhook Responder. Its body can
contain fields of the alert, so tenant, case and alert reference can be sent with the
request; Grant refuses a request whose tenant differs from the integration's. Results
come back through XDR Connect: a connector for one tenant with a generated address on
HTTPS port 443 that accepts JSON and a user's API key as bearer token; a role can be
limited to this one use. Grant can send there without a change: register the generated
address, put `Authorization: Bearer <API key>` in the integration's delivery headers, and
a failed delivery is repeated with the same event ID. Size limits and answers are only in
the documentation for signed-in customers and must be checked on the deployed version.
On 2026-12-24 the owner's test platform was looked at without changing anything: version
7.1.0, a webhook responder is in use there, and the form for a new XDR Connector offers a
generated link, protocol, port, authentication, one tenant or a tenant field, a sample log
for normalization, and a preview. Nothing was created or sent. Needed: the owner's
permission to create those two connectors and one role in one named test tenant, and a host
name with a trusted certificate that the platform can reach.

| Scenario | Grant's side checked on an installed package | Still needs the real product |
| --- | --- | --- |
| X-001, X-003 | One commitment for one execution ID and exact action | Control's own effect and ledger |
| X-002, X-005 | Pending, held, denied, cancelled, expired and stale approvals cannot be consumed | Control refusing on every sending path |
| X-004 | Same execution ID repeats the same answer, another one is refused, unknown results are kept as unknown | Control after a crash between sending and recording |
| X-006, X-007 | Tenant, case, alert, request and event ID are in every outcome event | The event found by a search in Stellar Cyber |
| X-008 | Outcome events sent back as new requests are refused, as are wrong tenants and repeated IDs | The receiver's treatment of forged and repeated events |
| X-009 | Same event ID after failure, restart and recovery | The receiver after a real outage |
| X-010 | Delivery to a mail server with STARTTLS and sign-in | Mails read in two real mailboxes |
| X-011 | Test installations are removed completely | Test data removed on both products |

## 2026-12-23 isolated run with unmodified Control pull request code

The operation reservation and approval guard of Control Draft PR #420
(`1879e8e`) ran against a real Grant process (`7cc0fcd`) with a temporary native
PostgreSQL 16 cluster and a loopback receiver on `dev-drcontrol`. No service, database
or checkout in use was touched.

- Refused without an effect: pending, held and denied requests, a different action, a
  credential without the needed scope, and a second consume.
- An approved request delivered once: the receiver counted one delivery and the
  stream checkpoint did not change.

Repeated on 2026-12-24 with the new gate (private trial branch on Control `527fb8f`, never
pushed): a real Grant process, Control's own API and a receiver, all over HTTP on one host, and
a temporary PostgreSQL cluster. For logs replay, Replay Center and quarantine release each:

| Case | Result |
| --- | --- |
| Pending, held or denied | Refused, nothing sent |
| Approved | One message, final on both sides; a second execution is refused |
| The destination's address changed after the approval | Refused, nothing sent to the old or the new one; released; changing it back does not revive the approval |
| Denied, released, asked again and approved | One message |

And once:

| Case | Result |
| --- | --- |
| Approval expired; withdrawn between Control's check and its claim | Refused, nothing sent; can be released |
| Releasing an approval that is still valid | Refused |
| Four executions at the same moment | One message |
| Answer to the claim lost, or released at that moment | Nothing sent; Grant is told so |
| Crash after the attempt was noted; receiver hangs up | "Unknown" on both sides; not released, not sent again, not approved again |
| "Unknown" settled by finding the events | Final on both sides |
| Credential without the right, of another system, or revoked; Grant not reachable | Refused, nothing sent |
| Eight ordinary endpoints that send stored events | Refused without an approval |

This is **not** X-001 to X-005: no installed Control, no screen and no real destination took
part. Stellar Cyber (X-006 to X-009) needs a test tenant and an approved receiver; nothing was
run.

## 2026-10-10 typed Control replay source/readback evidence (Work Packet #98 rev3)

The non-executing `validate_control_replay_readback` helper now requires
`response.log_id` to be a genuine positive integer equal to the independent
Control log ID: Python's `True == 1 == 1.0` must not authenticate a malformed
identifier. Before/after Control checkpoint snapshots must match as
**canonical JSON data**, including scalar types at nested depths, not Python
mapping equality (which equates booleans, integers and floating-point
values). Non-JSON or non-finite checkpoint data fails closed; empty checkpoints
and differently ordered but identical JSON objects remain valid.
A matching record is still only **candidate evidence** with
`independently_verified=false`; it does not establish a real product effect,
Control-owned one-send lock, deployed Stellar receiver or M6 acceptance.

## 2026-10-10 pre-consume Grant execution-state binding (Work Packet #98 rev2)

The original product-scoped Grant `GET /requests/{id}` snapshot is taken
**before** the first `consume` attempt. A positive **pure** claim disposition
must therefore observe all three current-source fields:
`execution_state=NOT_STARTED`, `execution_id=null`, and
`committed_at=null`. A missing field, prior committed/UNKNOWN/reported
execution, or mismatched execution identity is contradictory to a fresh
first-use grant and must fail closed. This comparison cannot prove that
the post-consume effect was durably applied, and it does **not** replace
the consumer's product-owned atomic reservation and independent readback.
The Grant service's actual consume endpoint, reviewer authority and replay
semantics are unchanged. A real Grant API fixture tests the original
pre-consume snapshot, fresh consume and post-consume rejection; it creates
no external Control or Stellar effects.

## 2026-10-10 current integrated pure G11 evidence checks (Work Packet #98)

The current G10A integrated candidate now includes the reviewed G11 pure,
**non-executing** security checks from the older Draft PR #53. Trusted
product configuration must supply the expected Grant integration ID, and the
current request must match it. The normalized Control replay readback must
match **both required**, product-trusted positive Route and Destination IDs,
rather than accepting the result's own claimed IDs. An absent Control stream
checkpoint row may legitimately yield an empty unchanged checkpoint.
Stellar normalized evidence must match the original tenant, case, **alert**
and outcome **state revision**; malformed identifiers and ASCII controls fail
closed. The helper never sends a request, starts or replays a Control action,
nor authenticates the receiver; positive results remain explicitly
independently_verified=false and require separate actual product readback.

These are only development candidate source guarantees and deterministic test
evidence. No Grant integration uses these helpers as a mounted real Control
or Stellar effect path, and neither M3 nor M4 has passed external acceptance.
The older phase-1 observations below are preserved as historical source
evidence, not today's installed product-build identity.

## 2026-10-09 phase 1: source and safe API contract verification

**Scope:** Grant and Control development sources and read-only service health.
No actual Control replay POST, destination send, customer email, credential
exchange or product database change was performed.

- Grant integrated candidate baseline `c0a54db2434d9780b6e451b016fa60c33a7efc4e`
  was clean and synchronized before the work. Existing pure Guard contract:
  `tests/test_consumer_guard.py` **29/29 PASS** before extension.
- Control running service `http://127.0.0.1:8000/health` returned **HTTP 200**
  with `build_identity.git_sha=fc89dadcb01a262ef7881a6bca94dd4989a8b496`,
  `git_dirty=false`, equal live/build digests and Route Processing enabled.
  This is **service health only**, not approval-path acceptance. The running
  Control development tree is clean at that SHA; GitHub `main-v2` was
  separately observed at `b45ad9d37079a822ede0349fe0f1b00f01b38ce5`.
  Those are **different builds**, not a frozen two-product candidate.
- On the running Control source, imported Pydantic
  `DeliveryLogReplayRequest` has exactly one field `dry_run`, whose default
  is **false**. `DeliveryLogReplayResponse` includes `log_id`, `dry_run`,
  `outcome` (`dry_run_ok`/`delivered`/`failed`), `event_count`,
  `route_id`, `destination_id`, `stream_id`, `replay_run_id`, preview and
  bounded error fields. The current GitHub `main-v2` router confirms
  `POST /api/v1/runtime/replay/delivery-log/{log_id}` and the same models.
  A live GET of `/openapi.json` timed out, so **live OpenAPI parity is NOT
  confirmed**.
- Control's existing router and service write replay stage records and
  operator audit for **both** `dry_run=true` and `dry_run=false`; only the
  former avoids the destination send. Therefore even a dry-run POST was
  withheld in this source-only/read-only phase.
- Control `main-v2` currently calls its destination adapter's `send`
  without a Grant consume claim, exact action binding or product-side
  idempotency ledger in that path. Its canonical
  `tests/test_replay_hardening_m11_1.py` includes
  `test_delivery_log_replay_allows_duplicate_send_without_row_lock`, which
  explicitly expects **two** mocked destination sends for duplicate legacy
  replay calls. That existing behavior is **not safe as a protected
  approval-controlled execution endpoint** without Control-owned gating.
- The Grant pure receipt checker now optionally binds both the expected
  Control route ID and destination ID to the returned values (strict positive
  integers, rejecting `bool`, wrong, absent, swapped or partial IDs).
  Returning a matching candidate record **never asserts independent effect
  verification**. Positive claims still require a product atomic effect lock.

**Phase 1 verdict:** read-only health **PASS**; source schema and mock/local
pure contract verification **PASS**; API availability for actual protected
business effects **NOT VALIDATED**; G11 M3 real integration **WAITING**.
Do not replace actual Control destination/ledger readback with this evidence.

**Phase 2 prerequisite:** In a separate explicitly scoped Control development
worktree, add an opt-in, product-owned Grant consume guard with a durable
exact-operation effect ledger at the chosen replay boundary. A missing/denied,
held, expired, mismatched or replayed claim must never reach
`DestinationAdapter.send`; ambiguous post-send outcomes must reconcile the
product ledger before another send. Validate against a **disposable** replay
log and non-production destination, with an observed effect count of exactly
one and stable Control checkpoint. Do not retrofit a bypass-prone alternate
route or change the existing production route before the bounded design is
accepted. Once implemented, verify Control and Grant on the *same* source
candidate with independent external effect readback, not just mocked tests.

## DataRelay Control: representative product-owned operation

The online dev-drcontrol development host was queried read-only. HTTPS /health
returned HTTP 200 with git HEAD fc89dadcb01a262ef7881a6bca94dd4989a8b496,
git_dirty=false and matching live/build source digests.

A real existing Control operation is manual replay of a failed delivery log:
- Product router: app/runtime/router.py, POST /runtime/replay/delivery-log/{log_id},
  under the configured API prefix (default /api/v1).
- Product handler: app/runtime/replay_service.py::replay_delivery_log.
- Request: DeliveryLogReplayRequest(dry_run=false for actual delivery).
- Response: log_id, dry_run, outcome, event_count, replay_run_id and route IDs.
- In the current inspected path, Control calls its own destination adapter and
  records replay stages without a Grant request/decision/consume/result guard.
- Replay may transmit data to a real destination. NO replay POST was made.
  No Control worktree, service state, credentials or product data were modified.

**M3 status: WAITING_INTEGRATION.** Health 200 and the presence of a replay API
do not prove a Grant-controlled product execution boundary.

### Product-owned integration proposal (not yet implemented in Control)

1. Before invoking its existing replay operation, Control atomically reserves
   a stable product operation key and execution ID in its own durable ledger,
   binding failed delivery log, route and destination.
2. A Grant producer creates a bounded human approval request with the same
   stable external operation identity and an immutable full action fingerprint.
   The candidate action kind datarelay.control.delivery_log.replay is a design
   proposal, not a live configured/accepted policy.
3. Hold, denial, expiry and Grant outage block product delivery. Callback
   transport success, an email GET or free-form reasoning is not approval.
4. After explicit human approval, the product executor rereads current Grant
   state and consumes with its durable execution ID and *actual* action hash.
   A fresh claim does not replace the product-side atomic effect lock.
5. A repeated claim, crash ambiguity or recorded product effect requires
   ledger reconciliation, NEVER a second external destination send.
6. The product must read back the actual replay stage, replay_run_id, durable
   effect ledger, destination evidence and unchanged checkpoint, and report
   a bounded result to Grant on the same request/execution/action hash.
7. Validate one actual successful effect; hold, deny, expiry, different action
   and token revocation failures; replay with zero additional product effects;
   crash-window uncertainty; and same-build auditing.

The pure helper grant.consumer_guard validates bindings and distinguishes a
fresh claim from an already-consumed/replayed claim. It NEVER runs product
actions, changes external product state, writes a business effect ledger or
turns a local test into independently observed acceptance.

### Required actual M3 evidence (none asserted as PASS)

- Exact deployed Grant and Control build identities and disposable operation
  scope, stable request/external ID, policy snapshot, bound action fingerprint.
- Source-side attempts refused before approval and under hold, denial, expiry.
- One fresh product-side delivery effect with its product durable execution ID,
  replay_run_id, destination observation and checkpoint readback.
- A repeated claim and crash/uncertainty recovery with NO duplicate effect.
- Product-authored result plus Grant request/decision/consume/result correlation
  on one frozen candidate, independently observed outside the Grant fixture.

## Stellar Cyber external receiver

A candidate outbound path is Universal Webhook Responder, with a stable tenant,
original case and alert reference and Grant request ID. An outgoing responder
is NOT an inbound receiver. A supported and authenticated XDR Connect receiving
integration must be verified on the actual deployed Stellar version.

**M4 status: WAITING_EXTERNAL_RECEIVER.** No deployed Stellar version, approved
tenant-scoped auth, supported receiver endpoint or actual correlated XDR record
was available here. No customer/production Stellar connection was invoked.

To close M4, record the installed version and supported outgoing/incoming
capabilities, approved responder and receiver configuration, original case and
tenant binding, received APPROVED/DENIED/HELD/EXPIRED outcome events by immutable
Grant request/event ID, receiver deduplication, and explicit exclusion of Grant
outcome and connection-test events from any approval-trigger rule. Verify
actual receiver readback, not just callback HTTP acceptance.

## Owner-controlled gates / responsibilities

- DataRelay Control owner: install a product-owned consume guard at the existing
  replay operation, durable side-effect ledger and disposable test destination.
- Stellar installation owner: provide deployed version and an authenticated
  supported receiver with tenant/case normalization and loop exclusion.
- Grant installation owner: approved private Foundation Contents:read CI access.
- Product owner: same-candidate Full User E2E, external readback, candidate freeze,
  owner acceptance and separate release/tag/publication authorization.

No real M3/M4 completion is inferred from source inspection, local contract
tests, a mock callback, an email receipt or this document. Independent G12
pre-release checks may continue without compromising these gates.

## Mock-only pre-live qualification (2026-10-12)

For a reproducible fake Control operation ledger, separate signed fake
Stellar receiver, actual isolated Grant loopback API and immutable private
Foundation Wheel advisory previews, use `docs/INTEGRATION_SIMULATION.md`.
The results qualify protocol wiring and fail-closed simulator behavior only.
They do NOT count as a native Control durable operation, independently
observed real destination, deployed Stellar receiver tenant/case/alert
readback or signed product publisher. Keep all original external owner/target
approval gates and independent human/mailbox E2E gates unchanged.
