# Integration API reference

For systems that ask Grant for approval or act on one. Concepts, signatures and
acceptance rules are in the [integration contract](INTEGRATION.md). An
administrator can download the complete schema from `GET /api/v1/openapi.json`.

Base address: `https://<grant>/api/v1`. Send
`Authorization: Bearer <credential>` and JSON. A credential works only for its own
integration and cannot make a decision.

## Flow

```text
requesting system   POST /requests                     -> 202, state AWAITING
approver            decides in the console or by mail
Grant               POST to your callback address      -> outcome event
executing system    POST /requests/{id}/consume        -> replay: false, act once
executing system    POST /requests/{id}/result         -> what happened
```

## Create a request

`POST /requests` — scope `request:create`

| Field | Rule |
| --- | --- |
| `external_id` | Up to 200 characters. Stable for one operation; reuse it on every retry. |
| `profile_id` | Active policy of this integration |
| `title` | Up to 250 characters |
| `action.kind`, `action.target`, `action.parameters` | The exact action. `kind` must match the policy. |
| `source` | Your references. Stellar Cyber integrations must send the configured `tenant_id`. |
| `reason` | Up to 4,000 characters |
| `predecessor_id` | Earlier request that this one replaces |

Returns 202 with `id`, `action_hash`, `state` and `revision`. The same content sent
again returns the same request; different content under the same `external_id`
returns 409. Numbers with decimals, integers beyond ±(2^53−1) and fields that look
like credentials are refused.

## Read a request

`GET /requests/{id}` — scope `request:read`. Returns the current state, action,
`action_hash`, decision, `grant_until` and execution state.

States: `AWAITING`, `HELD`, `APPROVED`, `DENIED`, `EXPIRED`, `CANCELLED`.

## Commit before acting

`POST /requests/{id}/consume` — scope `grant:consume`

```json
{"execution_id": "your-durable-id", "action_hash": "<hash of the action you will perform>"}
```

| Answer | Do |
| --- | --- |
| 200, `replay: false` | Perform the action once |
| 200, `replay: true` | It was committed before. Check your own records; do not perform it again. |
| Any other answer or no answer | Do not act |

Store `execution_id` before calling. Calculate `action_hash` from the action you are
about to perform: SHA-256 of its UTF-8 JSON with sorted keys, no spaces and
unescaped non-ASCII characters.

## Report the result

`POST /requests/{id}/result` — scope `result:write`. Same two fields plus `status`
(`RUNNING`, `REPORTED_SUCCEEDED`, `REPORTED_FAILED` or `UNKNOWN`) and optional
`evidence`, up to 2,000 characters. Success and failure are final. Use `UNKNOWN` when you cannot tell.

## Outcome event

Grant posts every outcome to the registered callback address, at least once. Answer
with 2xx after storing it. Use `event_id` to detect repeats and ignore a lower
`state_revision`. Verify `X-Grant-Signature` when a signing secret is configured.
An event is a notice, not permission: always call `consume` before acting.

An integration can use the original format or CloudEvents 1.0
(`application/cloudevents+json`).

## Errors

The body is `{"error": {"code": "<CODE>", "category": "..."}}`. Send `Accept: application/problem+json` for the
RFC 9457 form.

| Status | Common codes | Do |
| --- | --- | --- |
| 400 | `UNTRUSTED_HOST` | The proxy changed the host name |
| 401 | | Credential missing, wrong or revoked |
| 403 | | Scope missing |
| 404 | | Not found, or it belongs to another integration |
| 409 | `VALID_APPROVAL_REQUIRED`, `GRANT_EXPIRED`, `ACTION_FINGERPRINT_MISMATCH`, `EXECUTION_ALREADY_COMMITTED`, `EXECUTION_BINDING_MISMATCH`, `RESULT_ALREADY_FINAL` | Read the request; do not act |
| 413, 415 | `BODY_TOO_LARGE`, `JSON_REQUIRED` | Send JSON up to 64 KB |
| 422 | `INVALID_INPUT` with `fields` | Correct the content |
| 429 | | Wait. The limit is 600 calls per minute for one address or credential, and for one integration in total. |
| 503 | `DATABASE_BUSY` | Nothing was changed. Repeat the request. |
| 503 | `RECOVERY_RECONCILIATION_REQUIRED` | Grant was restored and is paused. Do not act; retry later. |

After a timeout, repeat a request with the same `external_id` or `execution_id`;
both are safe to repeat.

## Python client

`grant.client.GrantClient` calculates the hash, checks that answers belong to your
request and never retries by itself. `grant.client.verify_outcome` checks event
signatures. Neither executes an action.
