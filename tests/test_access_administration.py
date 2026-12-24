"""PF-03: administrator control of accounts, sessions and management access.

Isolated identities and SQLite only. Every control is proven at the API, since
hiding a button never revokes authority.
"""

import json
import subprocess
import sys
import time
from dataclasses import replace

import pyotp
import pytest
from fastapi.testclient import TestClient
from test_g10a_fresh_mfa import (
    context_from_email,
    create_high_policy,
    create_request,
    email_proof,
    issue_authenticated_totp,
    step_up,
)

from grant.app import create_app

NEW_PASSWORD = "Replaced2@"
ADMIN = "/api/v1/admin"
MANAGED = f"{ADMIN}/management-access"


def login(app, name, password="GrantTest1!", *, headers=None):
    client = TestClient(app, headers=headers or {})
    response = client.post("/api/v1/auth/login", json={"username": name, "password": password})
    if response.status_code == 200:
        client.headers["x-csrf-token"] = response.json()["csrf"]
    return client, response


def enroll_mfa(client):
    secret = client.post("/api/v1/auth/mfa/enroll").json()["secret"]
    confirmed = client.post(
        "/api/v1/auth/mfa/confirm", json={"code": pyotp.TOTP(secret).now()},
    )
    assert confirmed.status_code == 200, confirmed.text
    return secret


def account(admin, ident):
    return next(row for row in admin.get(f"{ADMIN}/users").json() if row["id"] == ident)


def audit_rows(env, action):
    with env.db.transaction(write=False) as conn:
        return [dict(row) for row in conn.execute(
            "SELECT * FROM audit WHERE action=? ORDER BY at", (action,))]


@pytest.fixture
def proxied(env):
    """The supported topology: loopback reverse proxy that sets the client address."""
    app = create_app(replace(env.settings, trust_proxy_client_address=True))

    def client(name, address):
        return login(app, name, headers={"x-forwarded-for": address})

    from grant import management_access

    original = management_access._peer
    management_access._peer = lambda request: "127.0.0.1"
    yield client
    management_access._peer = original


EVERY_CHANGE = [
    ("post", "/users/{id}/disable", None),
    ("post", "/users/{id}/enable", None),
    ("put", "/users/{id}/role", {"role": "admin", "expected_role": "member"}),
    ("post", "/users/{id}/password", {"new_password": NEW_PASSWORD}),
    ("post", "/users/{id}/mfa-reset", None),
    ("delete", "/users/{id}/sessions", None),
    ("delete", "/sessions/unknown", None),
    ("put", "/management-access", {"networks": [], "expected_revision": 0}),
    ("get", "/sessions", None),
    ("get", "/management-access", None),
]


@pytest.mark.parametrize(("method", "path", "body"), EVERY_CHANGE)
def test_only_a_current_administrator_with_csrf_reaches_any_control(env, method, path, body):
    url = ADMIN + path.format(id=env.users["stranger"]["id"])
    arguments = {"json": body} if body is not None else {}
    member = env.human("approver")
    assert member.request(method, url, **arguments).status_code == 403
    assert env.api.request(method, url, **arguments).status_code == 403
    assert TestClient(env.app).request(method, url, **arguments).status_code == 401
    if method != "get":
        admin = env.human("admin")
        del admin.headers["x-csrf-token"]
        response = admin.request(method, url, **arguments)
        assert response.status_code == 403 and response.json()["error"]["code"] == "CSRF_REQUIRED"


def test_disabled_account_can_be_enabled_again_without_reviving_sessions(env):
    admin, member, ident = env.human("admin"), env.human("stranger"), env.users["stranger"]["id"]
    assert admin.post(f"{ADMIN}/users/{ident}/disable").status_code == 200
    assert login(env.app, "stranger")[1].status_code == 401
    enabled = admin.post(f"{ADMIN}/users/{ident}/enable")
    assert enabled.json() == {"id": ident, "enabled": True}
    assert member.get("/api/v1/auth/sessions").status_code == 401
    assert login(env.app, "stranger")[1].status_code == 200
    assert json.loads(audit_rows(env, "user.enabled")[0]["detail"]) == {"user_id": ident}
    # Repeating it changes nothing and records no second event.
    assert admin.post(f"{ADMIN}/users/{ident}/enable").status_code == 200
    assert len(audit_rows(env, "user.enabled")) == 1


def test_role_change_is_reviewed_against_current_role_and_ends_sessions(env):
    admin, member, ident = env.human("admin"), env.human("stranger"), env.users["stranger"]["id"]
    url = f"{ADMIN}/users/{ident}/role"
    stale = admin.put(url, json={"role": "member", "expected_role": "admin"})
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "ACCOUNT_STALE")
    changed = admin.put(url, json={"role": "admin", "expected_role": "member"})
    assert changed.json() == {"id": ident, "role": "admin"}
    assert member.get("/api/v1/requests").status_code == 401
    promoted, _ = login(env.app, "stranger")
    assert promoted.get(f"{ADMIN}/users").status_code == 200
    assert admin.put(url, json={"role": "member", "expected_role": "admin"}).status_code == 200
    assert promoted.get(f"{ADMIN}/users").status_code == 401
    details = [json.loads(row["detail"]) for row in audit_rows(env, "user.role_changed")]
    assert details == [
        {"previous_role": "member", "role": "admin", "user_id": ident},
        {"previous_role": "admin", "role": "member", "user_id": ident},
    ]
    exported = admin.get(f"{ADMIN}/audit/search?action=user.role_changed").json()
    assert "previous_role" in json.dumps(exported)


@pytest.mark.parametrize(("method", "path", "body"), [
    ("post", "disable", None),
    ("put", "role", {"role": "member", "expected_role": "admin"}),
    ("post", "password", {"new_password": NEW_PASSWORD}),
    ("post", "mfa-reset", None),
])
def test_administrator_cannot_lock_out_or_reset_their_own_account(env, method, path, body):
    """At least one enabled administrator therefore always remains."""
    admin = env.human("admin")
    response = admin.request(
        method, f"{ADMIN}/users/{env.users['admin']['id']}/{path}",
        **({"json": body} if body else {}),
    )
    assert response.status_code == 409
    assert admin.get(f"{ADMIN}/users").status_code == 200


def test_unknown_account_and_invalid_input_change_nothing(env):
    admin = env.human("admin")
    for method, path, body in EVERY_CHANGE[:6]:
        response = admin.request(
            method, ADMIN + path.format(id="missing"), **({"json": body} if body else {}))
        assert response.status_code == 404, path
    ident = env.users["stranger"]["id"]
    for path, body in (
        ("role", {"role": "owner", "expected_role": "member"}),
        ("role", {"role": "admin"}),
        ("password", {"new_password": "short"}),
        ("password", {"new_password": "nouppercase1!"}),
    ):
        method = "put" if path == "role" else "post"
        assert admin.request(method, f"{ADMIN}/users/{ident}/{path}", json=body).status_code == 422
    assert login(env.app, "stranger")[1].status_code == 200


def test_password_reset_replaces_credential_ends_sessions_and_never_echoes_it(env):
    admin, member, ident = env.human("admin"), env.human("stranger"), env.users["stranger"]["id"]
    response = admin.post(f"{ADMIN}/users/{ident}/password", json={"new_password": NEW_PASSWORD})
    assert response.json() == {"id": ident, "sessions_revoked": 1}
    assert member.get("/api/v1/requests").status_code == 401
    assert login(env.app, "stranger")[1].status_code == 401
    assert login(env.app, "stranger", NEW_PASSWORD)[1].status_code == 200
    assert NEW_PASSWORD not in json.dumps(audit_rows(env, "password.reset_by_administrator"))


def test_mfa_reset_recovers_a_lost_device_and_requires_new_enrollment(env):
    admin, member, ident = env.human("admin"), env.human("stranger"), env.users["stranger"]["id"]
    enroll_mfa(member)
    assert account(admin, ident)["mfa"] == "enabled"
    assert login(env.app, "stranger")[1].json()["state"] == "mfa_required"
    reset = admin.post(f"{ADMIN}/users/{ident}/mfa-reset")
    assert reset.status_code == 200 and reset.json()["mfa"] == "not_enrolled"
    assert member.get("/api/v1/requests").status_code == 401
    again, response = login(env.app, "stranger")
    assert response.json()["state"] == "authenticated"
    enroll_mfa(again)
    not_enrolled = env.users["requester"]["id"]
    nothing = admin.post(f"{ADMIN}/users/{not_enrolled}/mfa-reset")
    assert nothing.json()["error"]["code"] == "MFA_NOT_ENROLLED"


def test_session_directory_lists_and_revokes_exact_sessions(env):
    admin, first, second = env.human("admin"), env.human("stranger"), env.human("stranger")
    ident = env.users["stranger"]["id"]
    rows = admin.get(f"{ADMIN}/sessions").json()
    assert {row["username"] for row in rows} == {"admin", "stranger"}
    assert sum(row["current"] for row in rows) == 1
    serialized = json.dumps(rows)
    assert "token" not in serialized and first.cookies["grant_session"] not in serialized
    assert account(admin, ident)["active_sessions"] == 2
    # Identify which directory entry is the first client through that client.
    own = next(row["id"] for row in first.get("/api/v1/auth/sessions").json() if row["current"])
    assert admin.delete(f"{ADMIN}/sessions/{own}").json() == {"id": own, "revoked": True}
    assert first.get("/api/v1/requests").status_code == 401
    assert second.get("/api/v1/requests").status_code == 200
    assert admin.delete(f"{ADMIN}/sessions/{own}").status_code == 404
    current = next(row["id"] for row in rows if row["current"])
    refused = admin.delete(f"{ADMIN}/sessions/{current}")
    assert refused.json()["error"]["code"] == "CANNOT_REVOKE_CURRENT_SESSION"
    assert admin.delete(f"{ADMIN}/users/{ident}/sessions").json()["sessions_revoked"] == 1
    assert second.get("/api/v1/requests").status_code == 401


@pytest.mark.parametrize("reset", ["password", "mfa"])
def test_administrator_reset_cannot_be_used_to_decide_a_waiting_request(env, reset):
    """The person who set a credential must not become the pinned approver."""
    approver = env.human("approver")
    if reset == "mfa":
        enroll_mfa(approver)
    waiting = env.api.post("/api/v1/requests", json=env.intake()).json()
    admin, ident = env.human("admin"), env.users["approver"]["id"]
    if reset == "password":
        admin.post(f"{ADMIN}/users/{ident}/password", json={"new_password": NEW_PASSWORD})
        taken, _ = login(env.app, "approver", NEW_PASSWORD)
    else:
        admin.post(f"{ADMIN}/users/{ident}/mfa-reset")
        taken, _ = login(env.app, "approver")
    decision = {"decision": "APPROVED", "expected_revision": 1}
    refused = taken.post(f"/api/v1/requests/{waiting['id']}/decision", json=decision)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "APPROVER_CREDENTIAL_RESET"
    assert env.core.get(env.admin, waiting["id"])["state"] == "AWAITING"
    # A request submitted after the reset is a new, normally approvable request.
    fresh = env.api.post("/api/v1/requests", json=env.intake()).json()
    accepted = taken.post(f"/api/v1/requests/{fresh['id']}/decision", json=decision)
    assert accepted.status_code == 200 and accepted.json()["state"] == "APPROVED"


def test_administrator_reset_cannot_satisfy_fresh_mfa_for_a_waiting_request(env):
    """Even with the mailbox link and PIN, a re-enrolled factor is not the old person."""
    profile = create_high_policy(env)
    issue_authenticated_totp(env, "approver")
    waiting = create_request(env, profile)
    pin, link = email_proof(env, waiting)
    admin, ident = env.human("admin"), env.users["approver"]["id"]
    assert admin.post(f"{ADMIN}/users/{ident}/mfa-reset").status_code == 200
    taken, _ = login(env.app, "approver")
    secret = enroll_mfa(taken)
    context = context_from_email(env, link, pin)
    refused = step_up(
        taken, env.settings.origin, link, context, pyotp.TOTP(secret).at(time.time() + 30))
    assert refused.json()["error"]["code"] == "APPROVER_CREDENTIAL_RESET"
    assert env.core.get(env.admin, waiting["id"])["state"] == "AWAITING"


def test_management_access_is_off_by_default_and_needs_a_verified_client_address(env):
    admin = env.human("admin")
    state = admin.get(MANAGED).json()
    assert state == {
        "networks": [], "revision": 0, "enforced": False,
        "client_address": None, "address_verified": False,
    }
    refused = admin.put(MANAGED, json={"networks": ["10.0.0.0/8"], "expected_revision": 0})
    assert refused.json()["error"]["code"] == "MANAGEMENT_ADDRESS_UNVERIFIED"


def test_management_access_limits_administrators_only(env, proxied):
    admin, _ = proxied("admin", "10.1.2.3")
    saved = admin.put(MANAGED, json={"networks": ["10.1.0.0/16"], "expected_revision": 0})
    assert saved.status_code == 200, saved.text
    assert saved.json()["networks"] == ["10.1.0.0/16"] and saved.json()["enforced"] is True
    _, outside = proxied("admin", "192.0.2.9")
    assert (outside.status_code, outside.json()["error"]["code"]) == (
        403, "MANAGEMENT_NETWORK_DENIED")
    # A stolen administrator cookie is useless outside the allowed networks.
    admin.headers["x-forwarded-for"] = "192.0.2.9"
    assert admin.get(f"{ADMIN}/users").status_code == 403
    admin.headers["x-forwarded-for"] = "10.1.2.3"
    assert admin.get(f"{ADMIN}/users").status_code == 200
    # Requesters and approvers keep working from anywhere.
    member, response = proxied("approver", "192.0.2.9")
    assert response.status_code == 200 and member.get("/api/v1/requests").status_code == 200
    assert len(audit_rows(env, "session.network_denied")) == 1
    assert admin.get(f"{ADMIN}/operational-readiness").json()["management_ingress"][
        "web_allowlist"] == "enforced"


def test_only_the_address_appended_by_the_proxy_is_trusted(env, proxied):
    admin, _ = proxied("admin", "10.1.2.3")
    admin.put(MANAGED, json={"networks": ["10.1.0.0/16"], "expected_revision": 0})
    for spoofed in ("10.1.2.3, 192.0.2.9", "10.1.2.3,garbage", "10.1.2.3,", "::ffff:192.0.2.9"):
        assert proxied("admin", spoofed)[1].status_code == 403, spoofed
    assert proxied("admin", "192.0.2.9, ::ffff:10.1.2.3")[1].status_code == 200


def test_client_supplied_address_is_ignored_unless_the_operator_trusts_the_proxy(env):
    admin = env.human("admin")
    admin.headers["x-forwarded-for"] = "10.1.2.3"
    assert admin.get(MANAGED).json()["client_address"] is None


def test_management_access_refuses_lockout_invalid_and_stale_changes(env, proxied):
    admin, _ = proxied("admin", "10.1.2.3")

    def save(networks, revision=0):
        response = admin.put(MANAGED, json={"networks": networks, "expected_revision": revision})
        return response.status_code, response.json().get("error", {}).get("code")

    assert save(["192.0.2.0/24"]) == (409, "MANAGEMENT_NETWORK_WOULD_LOCK_OUT")
    for invalid in (["10.1.2.3/8"], ["not-a-network"], ["0.0.0.0/0"], ["::/0"], [""]):
        assert save([*invalid, "10.1.0.0/16"])[0] == 422, invalid
    assert save([f"10.{i}.0.0/16" for i in range(65)])[0] == 422
    assert admin.get(MANAGED).json()["revision"] == 0
    assert save(["10.1.0.0/16", "10.1.0.0/16", "10.1.2.3"]) == (200, None)
    assert admin.get(MANAGED).json()["networks"] == ["10.1.0.0/16", "10.1.2.3/32"]
    assert save([], 0) == (409, "MANAGEMENT_ACCESS_STALE")
    assert save([], 1) == (200, None)
    assert proxied("admin", "192.0.2.9")[1].status_code == 200


def test_damaged_management_access_fails_closed_for_administrators(env, proxied):
    admin, _ = proxied("admin", "10.1.2.3")
    with env.db.transaction() as conn:
        conn.execute("INSERT INTO runtime VALUES('management_access','{broken')")
    assert admin.get(f"{ADMIN}/users").status_code == 403
    assert proxied("approver", "10.1.2.3")[1].status_code == 200


def write_config(tmp_path, env):
    config = tmp_path / "operator.json"
    config.touch(mode=0o600)
    config.write_text(json.dumps({
        "database": str(env.settings.database), "encryption_key": env.settings.encryption_key,
        "public_url": "http://127.0.0.1:8794", "dev_mode": True,
    }))
    return [sys.executable, "-m", "grant.cli", "--config", str(config)]


def test_local_operator_can_recover_a_locked_out_installation(tmp_path, env, proxied):
    """Break-glass needs the private local configuration, never the network."""
    admin, _ = proxied("admin", "10.1.2.3")
    admin.put(MANAGED, json={"networks": ["10.1.0.0/16"], "expected_revision": 0})
    enroll_mfa(admin)
    cli = write_config(tmp_path, env)

    def run(*arguments):
        return subprocess.run(
            [*cli, *arguments], capture_output=True, text=True, check=False, timeout=60)

    assert run("account-recover", "--username", "admin").returncode != 0
    unknown = run("account-recover", "--username", "nobody", "--reset-mfa")
    assert unknown.returncode != 0 and "ACCOUNT_NOT_FOUND" in unknown.stderr
    assert "Traceback" not in unknown.stderr
    done = run("account-recover", "--username", "admin", "--reset-mfa")
    assert done.returncode == 0, done.stderr
    cleared = run("management-access-clear")
    assert cleared.returncode == 0, cleared.stderr
    assert admin.get(f"{ADMIN}/users").status_code == 401
    assert proxied("admin", "192.0.2.9")[1].json()["state"] == "authenticated"
    assert audit_rows(env, "mfa.reset_by_administrator")[0]["actor"] == "local-operator"
    assert audit_rows(env, "management_access.changed")[-1]["actor"] == "local-operator"
