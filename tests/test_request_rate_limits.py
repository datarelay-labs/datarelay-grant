"""One busy or hostile caller must not consume everyone else's request limit.

Grant sits behind a loopback proxy, so the peer address is the same for every
person. The limit therefore follows the verified client address or, without
one, the presented credential.
"""

import asyncio
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import anyio
import pytest
from fastapi.testclient import TestClient

from grant import management_access
from grant.app import create_app
from grant.auth import Principal
from grant.db import audit
from grant.errors import GrantError
from grant.limits import AT_WORK, Places
from grant.models import ApproverGroup, Intake, Profile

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


def test_one_address_that_guesses_passwords_does_not_stop_others_from_signing_in(env, monkeypatch):
    monkeypatch.setattr(management_access, "_peer", lambda request: "127.0.0.1")
    monkeypatch.setattr("grant.auth.verify_password", lambda _hash, password: password == env.password)
    app = create_app(replace(env.settings, trust_proxy_client_address=True))

    def sign_in(address, username, password):
        return TestClient(app, headers={"x-forwarded-for": address}).post(
            "/api/v1/auth/login", json={"username": username, "password": password}).status_code

    guesses = [sign_in("192.0.2.1", f"nobody-{i}", "wrong") for i in range(121)]
    assert guesses == [401] * 120 + [429]
    assert sign_in("192.0.2.2", "approver", env.password) == 200


def test_waiting_for_the_database_does_not_stop_unrelated_requests(env):
    """A held write lock delays callers that change something, never pages or reading."""
    reader = env.human("approver")
    with TestClient(env.app) as client:
        with env.db.transaction():
            waiting = threading.Thread(target=client.post, args=("/api/v1/auth/login",), kwargs={
                "json": {"username": "requester", "password": "GrantTest1!"}})
            waiting.start()
            time.sleep(0.2)
            began = time.perf_counter()
            client.get("/")
            assert reader.get("/api/v1/requests").status_code == 200
            elapsed = time.perf_counter() - began
        waiting.join(timeout=15)
    assert elapsed < 2


def test_writers_take_turns_in_the_order_they_arrived(env):
    order, threads = [], []

    def write(number):
        with env.db.transaction():
            order.append(number)

    with env.db.transaction():
        for number in range(12):
            threads.append(threading.Thread(target=write, args=(number,)))
            threads[-1].start()
            while len(env.db.writers.waiting) < number + 2:
                time.sleep(0.001)
    for thread in threads:
        thread.join(timeout=10)
    assert order == list(range(12)) and not env.db.writers.waiting


def test_two_people_read_at_once_and_a_writer_never_waits_for_them(env):
    """More simultaneous readers only take computing time from whoever is writing."""
    begun, leave = threading.Semaphore(0), threading.Event()

    def read():
        # Reading inside reading takes no second place.
        with env.db.transaction(write=False), env.db.transaction(write=False):
            begun.release()
            leave.wait(10)

    threads = [threading.Thread(target=read) for _ in range(5)]
    for thread in threads:
        thread.start()
    assert begun.acquire(timeout=5) and begun.acquire(timeout=5)
    assert not begun.acquire(timeout=0.2)
    with env.db.transaction(), env.db.transaction(write=False):
        pass
    leave.set()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()


def test_the_running_service_reuses_connections_and_never_an_unfinished_one(env, monkeypatch):
    connect, opened = env.db.connect, []
    monkeypatch.setattr(env.db, "connect", lambda: opened.append(1) or connect())
    with env.db.kept_open():
        for _ in range(5):
            with env.db.transaction() as conn:
                conn.execute("UPDATE runtime SET value='0' WHERE key='paused'")
        with pytest.raises(RuntimeError), env.db.transaction() as conn:
            conn.execute("UPDATE runtime SET value='1' WHERE key='paused'")
            raise RuntimeError
        with env.db.transaction() as conn, env.db.transaction(write=False) as other:
            assert conn is not other
            assert other.execute("SELECT value FROM runtime WHERE key='paused'").fetchone()[0] == "0"
        assert len(opened) == 2
    with env.db.transaction(write=False):
        pass
    assert len(opened) == 3 and env.db.idle is None


def test_a_page_of_requests_needs_as_many_queries_as_one_request(env, monkeypatch):
    requester, approver = (Principal(env.users[name]["id"], "human", "member")
                           for name in ("requester", "approver"))
    connect, statements = env.db.connect, []

    def traced():
        conn = connect()
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(env.db, "connect", traced)

    def queries():
        statements.clear()
        rows = env.core.list_requests(approver, view="needs")
        return len(rows), len(statements)

    env.core.create_request(requester, Intake(**env.intake()))
    one = queries()
    for number in range(12):
        env.core.create_request(requester, Intake(**env.intake(external_id=f"more-{number}")))
    many = queries()
    assert (one[0], many[0]) == (1, 13) and many[1] <= one[1]


def test_a_database_that_stays_busy_is_reported_as_temporary(env, monkeypatch):
    monkeypatch.setattr("grant.db.BUSY_SECONDS", 0.1)
    requester = env.human("requester")
    with env.db.transaction():
        answer = requester.post("/api/v1/requests", json=env.intake())
    assert answer.status_code == 503 and answer.json()["error"]["code"] == "DATABASE_BUSY"
    assert requester.post("/api/v1/requests", json=env.intake()).status_code == 202


def test_busy_approvers_do_not_block_another_persons_mail_decision(env):
    """Everyone reaches Grant from the proxy's address; that must not be one shared limit."""
    from test_g10a_email_decisions import create, messages, verify

    people = [env.users["approver"]["id"], env.users["stranger"]["id"], env.app.state.auth.create_user(
        "late", "late@example.invalid", "GrantTest1!")["id"]]
    group = env.core.create_approver_group(
        env.admin, ApproverGroup(name="Three approvers", member_ids=people))
    profile = env.core.create_profile(env.admin, Profile(
        name="Everyone decides", integration_id=env.integration["id"], approver_id=people[0],
        approval_mode="ALL", approver_group_id=group["id"], action_kind="service.everyone"))
    env.core.transition_profile(env.admin, profile["id"], "TESTING")
    env.core.transition_profile(env.admin, profile["id"], "ACTIVE")
    item = create(env, profile_id=profile["id"], kind="service.everyone")
    mail = {entry["recipient_id"]: entry for entry in messages(env, item["id"])}

    def check(person):
        return verify(env, mail[person]["links"]["APPROVED"], mail[person]["pin"]).status_code

    for person in people[:2]:
        assert [check(person) for _ in range(16)] == [200] * 15 + [429]
    assert check(people[2]) == 200


def test_an_integration_is_limited_in_total_and_without_a_database_write(env, monkeypatch):
    monkeypatch.setattr("grant.auth.CALLER_REQUESTS_PER_MINUTE", 3)
    waited = env.db.writers.turn
    turns = []
    monkeypatch.setattr(env.db.writers, "turn", lambda: turns.append(1) or waited())
    for _ in range(3):
        env.auth.api_token(env.token["token"])
    with pytest.raises(GrantError, match="RATE_LIMITED"):
        env.auth.api_token(env.token["token"])
    assert turns == []


def test_writing_does_not_copy_the_whole_log_back_every_time(env):
    """A connection stays open while the server runs; the log is copied when it stops."""
    log = env.db.path.with_name(env.db.path.name + "-wal")
    with TestClient(env.app):
        with env.db.transaction() as conn:
            audit(conn, None, env.users["admin"]["id"], "test.event")
        assert log.exists() and log.stat().st_size > 0
    assert not log.exists()


def signed_in(service, env):
    login = service.post("/api/v1/auth/login", json={"username": "admin", "password": env.password})
    return {"x-csrf-token": login.json()["csrf"]}


@pytest.mark.parametrize("waiting_for", ["mail server", "write lock", "audit export"])
def test_requests_that_wait_keep_nobody_else_waiting(env, monkeypatch, waiting_for):
    """More of them at once than places, and a person who only reads still gets an answer."""
    asked, answer = threading.Event(), threading.Event()
    lock = sqlite3.connect(env.db.path, isolation_level=None, check_same_thread=False)

    def silent(*_arguments, **_options):
        asked.set()
        answer.wait(20)
        return "[]"

    monkeypatch.setattr("grant.transport.send_email", silent)
    monkeypatch.setattr("grant.admin.audit_export", silent)
    with TestClient(env.app) as service:
        headers = signed_in(service, env)
        if waiting_for == "write lock":
            lock.execute("BEGIN IMMEDIATE")
            asked.set()
        call = {
            "mail server": lambda: service.post("/api/v1/admin/mail-test", headers=headers),
            "audit export": lambda: service.get("/api/v1/admin/audit/export"),
            "write lock": lambda: service.post("/api/v1/auth/logout", headers=headers),
        }[waiting_for]
        with ThreadPoolExecutor(12) as pool:
            stuck = [pool.submit(call) for _ in range(12)]
            assert asked.wait(5)
            time.sleep(0.3)
            began = time.monotonic()
            assert service.get("/api/v1/admin/health").status_code == 200
            assert time.monotonic() - began < 3
            assert not any(one.done() for one in stuck)
            answer.set()
            if lock.in_transaction:
                lock.execute("ROLLBACK")
            assert {one.result(30).status_code for one in stuck} <= {200, 204, 401, 403, 429}
    lock.close()


def test_waiting_for_a_place_has_an_end_and_starts_nothing(env, monkeypatch):
    monkeypatch.setattr("grant.limits.WAIT_SECONDS", 0.2)
    answer, started = threading.Event(), []

    def silent(*_arguments, **_options):
        started.append(1)
        answer.wait(20)
        return "[]"

    monkeypatch.setattr("grant.admin.audit_export", silent)
    with TestClient(env.app) as service, ThreadPoolExecutor(1) as pool:
        signed_in(service, env)
        first = pool.submit(service.get, "/api/v1/admin/audit/export")
        while not started:
            time.sleep(0.01)
        refused = service.get("/api/v1/admin/audit/export")
        assert refused.status_code == 503 and refused.json()["error"]["code"] == "DATABASE_BUSY"
        assert len(started) == 1
        answer.set()
        assert first.result(10).status_code == 200
        assert service.get("/api/v1/admin/audit/export").status_code == 200


def test_places_are_given_in_order_of_arrival_and_one_is_left_to_readers():
    async def run():
        places, order = Places(), []

        async def request(name, method, path, seconds):
            async with places.taken(method, path):
                order.append(name)
                await anyio.sleep(seconds)

        async with anyio.create_task_group() as group:
            for number in range(AT_WORK):  # One more than may write at the same time.
                group.start_soon(request, f"write {number}", "POST", "/api/v1/requests", 0.2)
            await anyio.sleep(0.02)
            assert places.at_work["write"] == AT_WORK - 1
            for number in range(3):
                group.start_soon(request, f"read {number}", "GET", "/api/v1/requests", 0.02)
            await anyio.sleep(0.02)
            left = asyncio.create_task(request("left", "GET", "/api/v1/requests", 0))
            await asyncio.sleep(0)
            left.cancel()  # Someone closes the page while waiting.
        assert order[AT_WORK - 1:] == ["read 0", "read 1", "read 2", f"write {AT_WORK - 1}"]
        assert not places.waiting and not any(places.at_work.values())

    asyncio.run(run())
