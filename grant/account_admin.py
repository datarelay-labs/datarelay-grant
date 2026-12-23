"""Administrator control of other people's accounts, credentials and sessions.

An administrator can never apply these to their own account, so at least one
enabled administrator with a working credential always remains. Every change
ends the affected sessions in the same transaction.
"""

from __future__ import annotations

import sqlite3
import time

from .auth import PASSWORDS, Principal, require_current_authority, valid_new_password
from .db import Database, audit
from .errors import GrantError

LOCAL_OPERATOR = "local-operator"


def _reset_key(user_id: str) -> str:
    return "credential_reset:" + user_id


def require_credential_older_than_request(
    conn: sqlite3.Connection, user_id: str, request_created_at: float,
) -> None:
    """Keep a pinned approval seat with the person it was assigned to.

    Whoever reset a credential could sign in with it. Requests that were already
    waiting therefore cannot be decided through that account's sign-in; an
    administrator reassigns them, or the requester submits a new request.
    """
    row = conn.execute(
        "SELECT value FROM runtime WHERE key=?", (_reset_key(user_id),)
    ).fetchone()
    if row and float(row[0]) >= request_created_at:
        raise GrantError("APPROVER_CREDENTIAL_RESET", 409)


def _target(conn: sqlite3.Connection, ident: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM users WHERE id=?", (ident,)).fetchone()
    if not row:
        raise GrantError("ACCOUNT_NOT_FOUND", 404)
    return row


def _end_sessions(conn: sqlite3.Connection, ident: str) -> int:
    return conn.execute("DELETE FROM sessions WHERE user_id=?", (ident,)).rowcount


def _mark_reset(conn: sqlite3.Connection, ident: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO runtime(key,value) VALUES(?,?)",
        (_reset_key(ident), repr(time.time())),
    )


def _clear_mfa(conn: sqlite3.Connection, ident: str) -> None:
    conn.execute(
        "UPDATE users SET totp_secret=NULL,totp_last_step=-1,recovery_hashes='[]' WHERE id=?",
        (ident,),
    )
    conn.execute("DELETE FROM runtime WHERE key=?", ("enroll:" + ident,))


def _set_password(conn: sqlite3.Connection, ident: str, hashed: str) -> None:
    conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hashed, ident))


class AccountAdmin:
    def __init__(self, db: Database):
        self.db = db

    def users(self, actor: Principal) -> list[dict]:
        actor.require_admin()
        with self.db.transaction(write=False) as conn:
            require_current_authority(conn, actor)
            rows = conn.execute(
                """SELECT u.id,u.username,u.email,u.role,u.enabled,
                          u.totp_secret IS NOT NULL AS mfa,
                          (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id
                            AND s.expires_at>? AND s.mfa_pending=0) AS sessions
                   FROM users u ORDER BY u.username""",
                (time.time(),),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "displayName": row["username"],
                "detail": row["email"],
                "role": {"value": row["role"], "label": row["role"]},
                "status": "enabled" if row["enabled"] else "disabled",
                "mfa": "enabled" if row["mfa"] else "not_enrolled",
                "active_sessions": row["sessions"],
            }
            for row in rows
        ]

    def set_enabled(self, actor: Principal, ident: str, enabled: bool) -> dict:
        actor.require_admin()
        if ident == actor.id:
            raise GrantError("CANNOT_DISABLE_CURRENT_ACCOUNT", 409)
        with self.db.transaction() as conn:
            require_current_authority(conn, actor)
            row = _target(conn, ident)
            _end_sessions(conn, ident)
            if bool(row["enabled"]) != enabled:
                conn.execute("UPDATE users SET enabled=? WHERE id=?", (int(enabled), ident))
                audit(conn, None, actor.id, "user.enabled" if enabled else "user.disabled",
                      {"user_id": ident})
        return {"id": ident, "enabled": enabled}

    def set_role(self, actor: Principal, ident: str, role: str, expected: str) -> dict:
        actor.require_admin()
        if ident == actor.id:
            raise GrantError("CANNOT_CHANGE_CURRENT_ACCOUNT", 409)
        with self.db.transaction() as conn:
            require_current_authority(conn, actor)
            if _target(conn, ident)["role"] != expected:
                raise GrantError("ACCOUNT_STALE", 409)
            if role != expected:
                conn.execute("UPDATE users SET role=? WHERE id=?", (role, ident))
                _end_sessions(conn, ident)
                audit(conn, None, actor.id, "user.role_changed", {
                    "user_id": ident, "previous_role": expected, "role": role,
                })
        return {"id": ident, "role": role}

    def reset_password(self, actor: Principal, ident: str, password: str) -> dict:
        actor.require_admin()
        if ident == actor.id:
            raise GrantError("CANNOT_CHANGE_CURRENT_ACCOUNT", 409)
        with self.db.transaction(write=False) as conn:
            require_current_authority(conn, actor)
            _target(conn, ident)
        if not valid_new_password(password):
            raise GrantError("INVALID_PASSWORD", 422)
        hashed = PASSWORDS.hash(password)  # Slow by design; never under the write lock.
        with self.db.transaction() as conn:
            require_current_authority(conn, actor)
            _target(conn, ident)
            _set_password(conn, ident, hashed)
            _mark_reset(conn, ident)
            revoked = _end_sessions(conn, ident)
            audit(conn, None, actor.id, "password.reset_by_administrator", {"user_id": ident})
        return {"id": ident, "sessions_revoked": revoked}

    def reset_mfa(self, actor: Principal, ident: str) -> dict:
        actor.require_admin()
        if ident == actor.id:
            raise GrantError("CANNOT_CHANGE_CURRENT_ACCOUNT", 409)
        with self.db.transaction() as conn:
            require_current_authority(conn, actor)
            if not _target(conn, ident)["totp_secret"]:
                raise GrantError("MFA_NOT_ENROLLED", 409)
            _clear_mfa(conn, ident)
            _mark_reset(conn, ident)
            revoked = _end_sessions(conn, ident)
            audit(conn, None, actor.id, "mfa.reset_by_administrator", {"user_id": ident})
        return {"id": ident, "mfa": "not_enrolled", "sessions_revoked": revoked}

    def sessions(self, actor: Principal) -> list[dict]:
        from .identity_routes import iso

        actor.require_admin()
        with self.db.transaction(write=False) as conn:
            require_current_authority(conn, actor)
            rows = conn.execute(
                """SELECT s.id,s.user_id,s.created_at,s.expires_at,u.username,u.role
                   FROM sessions s JOIN users u ON u.id=s.user_id
                   WHERE s.expires_at>? AND s.mfa_pending=0
                   ORDER BY s.created_at DESC,s.id LIMIT 500""",
                (time.time(),),
            ).fetchall()
        return [
            {
                "id": row["id"], "user_id": row["user_id"], "username": row["username"],
                "role": row["role"], "created_at": iso(row["created_at"]),
                "expires_at": iso(row["expires_at"]), "current": row["id"] == actor.session_id,
            }
            for row in rows
        ]

    def revoke_session(self, actor: Principal, session_id: str) -> dict:
        actor.require_admin()
        if session_id == actor.session_id:
            raise GrantError("CANNOT_REVOKE_CURRENT_SESSION", 409)
        with self.db.transaction() as conn:
            require_current_authority(conn, actor)
            row = conn.execute(
                "SELECT user_id FROM sessions WHERE id=?", (session_id,)
            ).fetchone()
            if not row:
                raise GrantError("SESSION_NOT_FOUND", 404)
            conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            audit(conn, None, actor.id, "session.revoked_by_administrator", {
                "session_id": session_id, "user_id": row["user_id"],
            })
        return {"id": session_id, "revoked": True}

    def revoke_user_sessions(self, actor: Principal, ident: str) -> dict:
        actor.require_admin()
        if ident == actor.id:
            raise GrantError("CANNOT_REVOKE_CURRENT_SESSION", 409)
        with self.db.transaction() as conn:
            require_current_authority(conn, actor)
            _target(conn, ident)
            revoked = _end_sessions(conn, ident)
            if revoked:
                audit(conn, None, actor.id, "session.revoked_by_administrator",
                      {"user_id": ident})
        return {"id": ident, "sessions_revoked": revoked}

    def recover_as_local_operator(
        self, username: str, *, password: str | None, mfa: bool,
    ) -> dict:
        """Break-glass for an administrator nobody else can help.

        Reachable only through the CLI, by whoever can already read the private
        configuration and database. It never enables or promotes an account.
        """
        if password is not None and not valid_new_password(password):
            raise GrantError("INVALID_PASSWORD", 422)
        hashed = PASSWORDS.hash(password) if password is not None else None
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE username=?", (username,)
            ).fetchone()
            if not row:
                raise GrantError("ACCOUNT_NOT_FOUND", 404)
            ident, detail = row["id"], {"user_id": row["id"]}
            if hashed:
                _set_password(conn, ident, hashed)
                audit(conn, None, LOCAL_OPERATOR, "password.reset_by_administrator", detail)
            if mfa:
                _clear_mfa(conn, ident)
                audit(conn, None, LOCAL_OPERATOR, "mfa.reset_by_administrator", detail)
            _mark_reset(conn, ident)
            return {"id": ident, "sessions_revoked": _end_sessions(conn, ident)}
