"""Versioned structural contract every Grant installation database must satisfy.

A supported ``user_version`` and an intact SQLite file do not prove that the
authorization tables still exist. Diagnosis, backup, restore and upgrade all
call :func:`verify_installation`, so an incomplete or damaged database is
refused in the same way everywhere, before anything is published or migrated.

``schema_contract.json`` is an append-only ledger. Each version lists what it
added to (or removed from) the previous one, and was derived from databases
created by the original code of that release. A new schema version appends an
entry; existing entries never change, because old backups depend on them.
"""

from __future__ import annotations

import json
import re
import sqlite3
from functools import cache
from importlib.resources import files

_LABELS = (
    ("table", "required table missing"),
    ("column", "required column missing or changed"),
    ("index", "required index missing or changed"),
    ("foreign_key", "required reference missing or changed"),
    ("check", "required constraint missing or changed"),
)
_FLAG = "{0} IN (0,1)"
_MODES = "'EMAIL_PIN','EMAIL_PIN_PLUS_OTP','EMAIL_PIN_PLUS_MFA'"
# Additive upgrades use ALTER TABLE, which left these declarations off older
# installations. The declaration is therefore not required, but every stored
# value must satisfy it: (first schema version, table, column, SQL condition).
VALUE_RULES = (
    (2, "requests", "mail_template", "{0} IS NOT NULL"),
    (3, "email_templates", "event_templates", "{0} IS NOT NULL"),
    (9, "profiles", "denial_reason_required", _FLAG),
    (9, "profile_versions", "denial_reason_required", _FLAG),
    (9, "requests", "denial_reason_required", _FLAG),
    (9, "requests", "email_pin_enabled", _FLAG),
    (10, "outbox", "sealed_payload", _FLAG),
    (11, "integrations", "decision_verification_minimum", f"{{0}} IN ({_MODES})"),
    (11, "profiles", "verification_mode", f"{{0}} IN ('INHERIT',{_MODES})"),
    (11, "profile_versions", "verification_mode", f"{{0}} IN ('INHERIT',{_MODES})"),
    (11, "requests", "decision_verification_mode", f"{{0}} IN ({_MODES})"),
)


class SchemaContractError(ValueError):
    """A static operator reason; never contains stored values or private paths."""


def _freeze(item: list) -> tuple:
    return tuple(tuple(part) if isinstance(part, list) else part for part in item)


@cache
def _ledger() -> dict[int, dict[str, list]]:
    document = json.loads(
        files("grant").joinpath("schema_contract.json").read_text(encoding="utf-8")
    )
    return {int(version): change for version, change in document["versions"].items()}


@cache
def contract_for(version: int) -> frozenset[tuple]:
    """Return the structure required of a database at this schema version."""
    ledger = _ledger()
    if version not in ledger:
        raise SchemaContractError("Unsupported database schema version")
    required: set[tuple] = set()
    for step in range(1, version + 1):
        required -= {_freeze(item) for item in ledger[step]["remove"]}
        required |= {_freeze(item) for item in ledger[step]["add"]}
    return frozenset(required)


def _check_constraints(sql: str) -> list[str]:
    """Extract balanced CHECK(...) bodies, ignoring only whitespace."""
    bodies = []
    for match in re.finditer(r"\bCHECK\s*\(", sql, re.IGNORECASE):
        depth = 0
        for position in range(match.end() - 1, len(sql)):
            depth += (sql[position] == "(") - (sql[position] == ")")
            if depth == 0:
                bodies.append(re.sub(r"\s+", "", sql[match.end():position]))
                break
    return bodies


def describe(conn: sqlite3.Connection) -> set[tuple]:
    """Describe the actual tables, columns, keys, indexes and constraints."""
    found: set[tuple] = set()
    for name, sql in conn.execute(
        "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite\\_%' "
        "ESCAPE '\\'"
    ).fetchall():
        found.add(("table", name))
        for _cid, column, kind, required, _default, key in conn.execute(
            "SELECT cid,name,type,\"notnull\",dflt_value,pk FROM pragma_table_info(?)", (name,)
        ).fetchall():
            found.add(("column", name, column, kind, required, key))
        for index, unique, origin in conn.execute(
            "SELECT name,\"unique\",origin FROM pragma_index_list(?) WHERE partial=0", (name,)
        ).fetchall():
            columns = tuple(row[0] for row in conn.execute(
                "SELECT name FROM pragma_index_info(?) ORDER BY seqno", (index,)
            ).fetchall())
            # Names of implicit UNIQUE/PRIMARY KEY indexes are SQLite internals.
            found.add(("index", name, index if origin == "c" else "", unique, origin, columns))
        for source, parent, target, on_delete in conn.execute(
            "SELECT \"from\",\"table\",\"to\",on_delete FROM pragma_foreign_key_list(?)", (name,)
        ).fetchall():
            found.add(("foreign_key", name, source, parent, target or "", on_delete))
        found.update(("check", name, body) for body in _check_constraints(sql or ""))
    return found


def _label(item: tuple) -> str:
    kind, table, *rest = item
    if kind == "table":
        return table
    if kind == "index":
        return rest[0] or f"{table}({', '.join(rest[3])})"
    return table if kind == "check" else f"{table}.{rest[0]}"


def _require_structure(conn: sqlite3.Connection, version: int, subject: str) -> None:
    missing = contract_for(version) - describe(conn)
    for kind, reason in _LABELS:
        names = sorted({_label(item) for item in missing if item[0] == kind})
        if names:
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if names[5:] else "")
            raise SchemaContractError(f"{subject} database is incomplete: {reason} ({shown})")
    # Grant never creates these. In a restored file one could rewrite state,
    # for example undo the forced recovery pause.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') LIMIT 1"
    ).fetchone():
        raise SchemaContractError(f"{subject} database contains an unexpected trigger or view")


def _pause_marker(conn: sqlite3.Connection, subject: str) -> str:
    # Without the marker a later start would insert paused='0' and silently
    # revive a damaged or restored installation.
    row = conn.execute("SELECT value FROM runtime WHERE key='paused'").fetchone()
    if row is None:
        raise SchemaContractError(f"{subject} missing recovery pause marker")
    if row[0] not in ("0", "1"):
        raise SchemaContractError(f"{subject} recovery pause marker is invalid")
    return row[0]


def verify_installation(
    conn: sqlite3.Connection, *, max_version: int, subject: str = "Installation",
) -> tuple[int, str]:
    """Read-only proof that this is a complete installation of its own version.

    Returns ``(schema version, pause marker)`` or raises SchemaContractError.
    Structures newer than the version are accepted: an upgrade interrupted
    under earlier non-atomic releases legitimately leaves them behind.
    """
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version not in range(1, max_version + 1):
            raise SchemaContractError(f"Unsupported {subject.lower()} database schema")
        if conn.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
            raise SchemaContractError(f"{subject} database integrity check failed")
        _require_structure(conn, version, subject)
        paused = _pause_marker(conn, subject)
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise SchemaContractError(f"{subject} database reference integrity check failed")
        for since, table, column, condition in VALUE_RULES:
            if version >= since and conn.execute(
                f"SELECT 1 FROM {table} WHERE NOT ({condition.format(column)}) LIMIT 1"
            ).fetchone():
                raise SchemaContractError(
                    f"{subject} database contains an invalid protected value ({table}.{column})"
                )
        return version, paused
    except sqlite3.OperationalError:
        # Busy, locked or unreadable storage is not evidence of damage.
        raise
    except sqlite3.DatabaseError as exc:
        raise SchemaContractError(f"{subject} database integrity check failed") from exc
