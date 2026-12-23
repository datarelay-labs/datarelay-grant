"""One busy or hostile caller must not consume everyone else's request limit.

Grant sits behind a loopback proxy, so the peer address is the same for every
person. The limit therefore follows the verified client address or, without
one, the presented credential.
"""

import threading
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from grant import management_access
from grant.app import create_app

HEALTH = "/api/v1/auth/session"


@pytest.fixture
def quota(env, monkeypatch):
    """Keep the real limiter and lower only its numbers, to stay fast."""
    monkeypatch.setattr("grant.app.CALLER_REQUESTS_PER_MINUTE", 5)
    monkeypatch.setattr("grant.app.INSTALLATION_REQUESTS_PER_MINUTE", 40)
    return env


def spend(client, count):
    return [client.get(HEALTH).status_code for _ in range(count)]


def test_one_person_reaching_the_limit_does_not_block_another(quota):
    busy, other = quota.human("requester"), quota.human("approver")
    assert spend(busy, 7) == [200] * 5 + [429] * 2
    assert spend(other, 5) == [200] * 5
    # The integration keeps working too.
    assert quota.api.get("/api/v1/requests").status_code == 200


def test_changing_an_invalid_credential_cannot_avoid_the_installation_limit(quota):
    codes = [
        TestClient(quota.app, cookies={"grant_session": f"invented-{i}"}).get(HEALTH).status_code
        for i in range(45)
    ]
    assert codes[:40] == [401] * 40 and codes[40:] == [429] * 5


def test_verified_addresses_have_separate_limits(quota, monkeypatch):
    monkeypatch.setattr(management_access, "_peer", lambda request: "127.0.0.1")
    app = create_app(replace(quota.settings, trust_proxy_client_address=True))

    def at(address):
        return TestClient(app, headers={"x-forwarded-for": address})

    assert spend(at("192.0.2.1"), 6) == [401] * 5 + [429]
    assert spend(at("192.0.2.2"), 5) == [401] * 5
    # Inventing credentials does not help a single address.
    assert TestClient(
        app, headers={"x-forwarded-for": "192.0.2.1"}, cookies={"grant_session": "new"},
    ).get(HEALTH).status_code == 429


def test_waiting_for_the_database_does_not_stop_unrelated_requests(env):
    """A held write lock delays callers that need it, never static pages."""
    with TestClient(env.app) as client:
        with env.db.transaction():
            waiting = threading.Thread(target=client.get, args=(HEALTH,))
            waiting.start()
            time.sleep(0.2)
            began = time.perf_counter()
            client.get("/")
            elapsed = time.perf_counter() - began
        waiting.join(timeout=15)
    assert elapsed < 2
