"""Mail text with links and PINs is kept only while a reminder may need it."""

import time

from grant import transport


def stored(env, ident):
    with env.db.transaction(write=False) as conn:
        return [tuple(row) for row in conn.execute(
            "SELECT event_type,state,payload<>'' FROM outbox WHERE request_id=? AND kind='email' "
            "ORDER BY created_at,id", (ident,))]


def test_sent_mail_is_emptied_when_the_request_is_finished(env, monkeypatch):
    sent = []
    monkeypatch.setattr(transport, "send_email", lambda _s, _d, body, _id: sent.append(body))
    monkeypatch.setattr(transport, "send_webhook", lambda *_: None)
    worker = transport.Worker(env.db, env.settings)
    row = env.api.post("/api/v1/requests", json=env.intake()).json()
    worker.tick()
    assert stored(env, row["id"]) == [("requested", "DELIVERED", 1)]

    # A reminder still has to repeat the same link and PIN.
    with env.db.transaction() as conn:
        conn.execute("UPDATE requests SET next_reminder=? WHERE id=?", (time.time() - 1, row["id"]))
    worker.tick()
    assert [kind for kind, _state, _kept in stored(env, row["id"])] == ["requested", "reminder"]
    assert all(kept for _kind, _state, kept in stored(env, row["id"])) and len(sent) == 2

    decided = env.human("approver").post(
        f"/api/v1/requests/{row['id']}/decision",
        json={"decision": "APPROVED", "expected_revision": row["revision"]})
    assert decided.status_code == 200, decided.text
    worker.tick()
    after = stored(env, row["id"])
    assert len(after) > 2 and all(state == "DELIVERED" and not kept for _kind, state, kept in after)
    # The delivery record itself stays for operations and audit.
    chain = env.human("admin").get(f"/api/v1/admin/audit/chain/{row['id']}")
    assert chain.status_code == 200 and "requested" in chain.text


def test_failed_mail_of_a_finished_request_can_still_be_sent_again(env, monkeypatch):
    def refuse(*_):
        raise OSError("mail server is down")

    monkeypatch.setattr(transport, "send_email", refuse)
    monkeypatch.setattr(transport, "send_webhook", lambda *_: None)
    worker = transport.Worker(env.db, env.settings)
    row = env.api.post("/api/v1/requests", json=env.intake()).json()
    env.human("approver").post(
        f"/api/v1/requests/{row['id']}/decision",
        json={"decision": "DENIED", "expected_revision": row["revision"], "reason": "No"})
    worker.tick()
    waiting = [item for item in stored(env, row["id"]) if item[1] == "PENDING"]
    assert waiting and all(kept for _kind, _state, kept in waiting)
