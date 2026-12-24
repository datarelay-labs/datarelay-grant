"""One schema contract guards diagnosis, backup, restore and upgrade alike.

A SQLite file can carry a supported ``user_version``, pass ``quick_check`` and
hold a valid recovery pause marker while the authorization tables are gone.
Such a file must never be reported healthy, snapshotted, restored, upgraded or
silently refilled with empty tables. Disposable SQLite files only: no mail,
callbacks, external execution or operator state.
"""

import hashlib
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from grant.config import Settings
from grant.db import CURRENT_SCHEMA_VERSION, SCHEMA, Database
from grant.schema_contract import (
    VALUE_RULES,
    SchemaContractError,
    contract_for,
    describe,
    verify_installation,
)

FIXTURES = Path(__file__).parent / "fixtures"
HISTORICAL = {
    int(path.name[1:3]): path for path in sorted((FIXTURES / "historical_schemas").glob("v*.sql"))
}
ALL_VERSIONS = sorted(HISTORICAL)
# (statement values) every historical release could persist; column defaults
# introduced later are filled by SQLite, never guessed here.
ROWS = {
    "users": {"id": "u1", "username": "admin", "email": "a@example.invalid",
              "password_hash": "x", "role": "admin", "created_at": 1.0},
    "sessions": {"token_hash": "t", "id": "s1", "user_id": "u1", "created_at": 1.0,
                 "expires_at": 9e9, "last_seen": 1.0},
    "integrations": {"id": "i1", "name": "n", "kind": "datarelay", "destination": "d",
                     "created_at": 1.0},
    "profiles": {"id": "p1", "name": "p", "integration_id": "i1", "approver_id": "u1",
                 "action_kind": "service.restart", "deadline_seconds": 60,
                 "reminder_seconds": 60, "max_reminders": 0, "grant_seconds": 60, "enabled": 1},
    "requests": {"id": "r1", "integration_id": "i1", "external_id": "e1", "profile_id": "p1",
                 "approver_id": "u1", "title": "t", "action": "{}", "action_hash": "h",
                 "intake_hash": "h", "source": "{}", "reason": "", "mail_template": "{}",
                 "state": "AWAITING", "created_at": 1.0, "deadline": 9e9, "grant_seconds": 60,
                 "next_reminder": 9e9, "reminder_seconds": 60, "max_reminders": 0},
    "outbox": {"id": "o1", "request_id": "r1", "kind": "email", "revision": 1, "payload": "p",
               "destination": "d", "state": "SENDING", "available_at": 1.0, "lease_token": "L",
               "lease_until": 2.0, "created_at": 1.0},
    "audit": {"id": "a1", "request_id": "r1", "at": 1.0, "actor": "u1",
              "action": "request.created", "detail": "{}"},
}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def historical(path: Path, version: int, *, populated: bool = True) -> Path:
    """Create an installation from the verbatim SCHEMA of its original release."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(HISTORICAL[version].read_text())
        if populated:
            for table, values in ROWS.items():
                present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                row = {key: value for key, value in values.items() if key in present}
                conn.execute(
                    f"INSERT INTO {table}({','.join(row)}) VALUES({','.join('?' * len(row))})",
                    tuple(row.values()),
                )
        conn.commit()
    return path


def damage(path: Path, *statements: str) -> Path:
    """Apply raw storage damage that bypasses every Grant write path."""
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        for statement in statements:
            conn.execute(statement)
    return path


def assert_refused_everywhere(source: Path, tmp_path: Path, match: str) -> None:
    before = digest(source)
    backup, restored = tmp_path / "out-backup.sqlite", tmp_path / "out-restored.sqlite"
    with pytest.raises(ValueError, match=match):
        Database.inspect_existing(source)
    with pytest.raises(ValueError, match=match):
        Database.backup_existing(source, backup)
    with pytest.raises(ValueError, match=match):
        Database.restore(source, restored)
    with pytest.raises(ValueError, match=match):
        Database(source)
    assert digest(source) == before, "A refused database must stay byte-for-byte unchanged"
    assert not backup.exists() and not restored.exists()
    assert not list(tmp_path.glob(".grant-private-*"))


@pytest.mark.parametrize("version", ALL_VERSIONS)
def test_contract_requires_everything_the_original_release_created(version):
    """The contract is complete: only ALTER-time declaration gaps are waived.

    Every waived declaration must instead be enforced against stored values.
    """
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.executescript(HISTORICAL[version].read_text())
        actual = describe(conn)
    assert contract_for(version) <= actual
    enforced = {(table, column) for since, table, column, _rule in VALUE_RULES if since <= version}
    waived = actual - contract_for(version)
    assert {
        (item[1], item[2] if item[0] == "column" else re.match(r"\w+?(?=IN\()", item[2])[0])
        for item in waived
    } <= enforced


def test_current_schema_and_contract_change_together():
    """Editing SCHEMA without appending a new ledger version must fail here."""
    assert ALL_VERSIONS == list(range(1, CURRENT_SCHEMA_VERSION + 1))
    with closing(sqlite3.connect(":memory:")) as current, closing(
        sqlite3.connect(":memory:")
    ) as released:
        current.executescript(SCHEMA)
        released.executescript(HISTORICAL[CURRENT_SCHEMA_VERSION].read_text())
        assert describe(current) == describe(released)


@pytest.mark.parametrize("version", ALL_VERSIONS)
def test_genuine_historical_installation_is_accepted_backed_up_restored_and_upgraded(
    tmp_path, version,
):
    source = historical(tmp_path / "original.sqlite", version)
    before = digest(source)
    assert Database.inspect_existing(source) == (version, "0")
    backup, restored = tmp_path / "backup.sqlite", tmp_path / "restored.sqlite"
    Database.backup_existing(source, backup)
    Database.restore(backup, restored)
    assert digest(source) == before
    assert Database.inspect_existing(backup) == (version, "0")
    assert Database.inspect_existing(restored) == (version, "1")

    upgraded = Database(restored)
    assert Database.inspect_existing(restored) == (CURRENT_SCHEMA_VERSION, "1")
    with upgraded.transaction(write=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        assert tuple(conn.execute(
            "SELECT state,lease_token,lease_until FROM outbox").fetchone()) == ("PENDING", None, None)
        assert conn.execute("SELECT state FROM requests").fetchone()[0] == "AWAITING"
        assert conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM decision_issuances").fetchone()[0] == 0
    # An upgraded installation is itself a supported backup source.
    second = tmp_path / "second.sqlite"
    upgraded.backup(second)
    assert Database.inspect_existing(second)[0] == CURRENT_SCHEMA_VERSION


def test_audit_reproduction_runtime_only_database_is_refused_everywhere(tmp_path):
    source = damage(
        tmp_path / "runtime-only.sqlite",
        "CREATE TABLE runtime (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "INSERT INTO runtime VALUES('paused','0')",
        "PRAGMA user_version=15",
    )
    assert_refused_everywhere(source, tmp_path, "required table")


def test_audit_reproduction_restorable_shell_without_authorization_tables(tmp_path):
    source = damage(
        tmp_path / "shell.sqlite",
        "CREATE TABLE runtime (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "INSERT INTO runtime VALUES('paused','0')",
        "CREATE TABLE sessions (token_hash TEXT PRIMARY KEY)",
        "CREATE TABLE outbox (id TEXT, state TEXT, lease_token TEXT, lease_until REAL)",
        "PRAGMA user_version=15",
    )
    assert_refused_everywhere(source, tmp_path, "required table")


@pytest.mark.parametrize("version", ALL_VERSIONS)
def test_every_single_missing_table_is_refused(tmp_path, version):
    tables = sorted(item[1] for item in contract_for(version) if item[0] == "table")
    for table in tables:
        workspace = tmp_path / table
        workspace.mkdir()
        source = damage(
            historical(workspace / "db.sqlite", version, populated=False), f"DROP TABLE {table}",
        )
        match = "pause marker" if table == "runtime" else "required table"
        assert_refused_everywhere(source, workspace, f"{match}|required table")


@pytest.mark.parametrize(
    ("statement", "match"),
    [
        ("ALTER TABLE requests DROP COLUMN decision_link_ttl_seconds", "required column"),
        ("ALTER TABLE users DROP COLUMN totp_secret", "required column"),
        ("DROP INDEX outbox_ready", "required index"),
        ("DROP INDEX decision_intents_issuance", "required index"),
    ],
)
def test_missing_column_or_index_is_refused(tmp_path, statement, match):
    source = damage(historical(tmp_path / "db.sqlite", 15, populated=False), statement)
    assert_refused_everywhere(source, tmp_path, match)


@pytest.mark.parametrize(
    ("original", "replacement", "match"),
    [
        ("username TEXT NOT NULL UNIQUE", "username TEXT NOT NULL", "required index"),
        ("UNIQUE(integration_id, external_id)", "CHECK(1)", "required index"),
        ("role TEXT NOT NULL CHECK(role IN ('admin','member'))", "role TEXT NOT NULL",
         "required constraint"),
        ("action_hash TEXT NOT NULL, intake_hash", "action_hash TEXT, intake_hash",
         "required column"),
        ("user_id TEXT NOT NULL REFERENCES users(id),\n created_at REAL NOT NULL, expires_at",
         "user_id TEXT NOT NULL,\n created_at REAL NOT NULL, expires_at", "required reference"),
    ],
)
def test_weakened_authorization_constraint_is_refused(
    tmp_path, original, replacement, match,
):
    schema = HISTORICAL[15].read_text()
    assert original in schema
    source = tmp_path / "weakened.sqlite"
    with closing(sqlite3.connect(source)) as conn:
        conn.executescript(schema.replace(original, replacement))
    assert_refused_everywhere(source, tmp_path, match)


@pytest.mark.parametrize(
    "statement",
    [
        """CREATE TRIGGER resume AFTER UPDATE ON runtime BEGIN
           UPDATE runtime SET value='0' WHERE key='paused'; END""",
        "CREATE VIEW shadow AS SELECT * FROM requests",
    ],
)
def test_executable_schema_objects_grant_never_creates_are_refused(tmp_path, statement):
    """A backup trigger could otherwise undo the forced recovery pause."""
    source = damage(historical(tmp_path / "db.sqlite", 15), statement)
    assert_refused_everywhere(source, tmp_path, "unexpected trigger or view")


@pytest.mark.parametrize(
    ("statement", "match"),
    [
        ("DELETE FROM users", "reference integrity"),
        ("UPDATE outbox SET request_id='missing'", "reference integrity"),
        ("DELETE FROM runtime WHERE key='paused'", "pause marker"),
        ("UPDATE runtime SET value='maybe' WHERE key='paused'", "pause marker"),
    ],
)
def test_inconsistent_authorization_data_is_refused(tmp_path, statement, match):
    source = damage(historical(tmp_path / "db.sqlite", 15), statement)
    assert_refused_everywhere(source, tmp_path, match)


def test_value_outside_a_constraint_dropped_by_additive_upgrade_is_refused(tmp_path):
    """ALTER-added columns carry no CHECK; their data must still be valid."""
    source = historical(tmp_path / "db.sqlite", 8)
    Database(source)
    assert Database.inspect_existing(source)[0] == CURRENT_SCHEMA_VERSION
    damage(source, "UPDATE requests SET decision_verification_mode='NONE'")
    assert_refused_everywhere(source, tmp_path, "invalid protected value")


def test_corrupted_page_is_refused_without_publication(tmp_path):
    source = historical(tmp_path / "db.sqlite", 15)
    with closing(sqlite3.connect(source)) as conn:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        root = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='requests'").fetchone()[0]
    with source.open("r+b") as raw:
        raw.seek((root - 1) * page)
        raw.write(b"\xff" * page)
    before = digest(source)
    for operation in (
        lambda: Database.inspect_existing(source),
        lambda: Database.backup_existing(source, tmp_path / "b.sqlite"),
        lambda: Database.restore(source, tmp_path / "r.sqlite"),
    ):
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            operation()
    assert digest(source) == before
    assert sorted(path.name for path in tmp_path.iterdir()) == ["db.sqlite"]


def test_running_installation_cannot_publish_a_damaged_backup(tmp_path):
    installation = Database(tmp_path / "live.sqlite")
    damage(installation.path, "DROP TABLE approval_assignments")
    destination = tmp_path / "backup.sqlite"
    with pytest.raises(ValueError, match="required table"):
        installation.backup(destination)
    assert not destination.exists()
    assert not list(tmp_path.glob(".grant-private-*"))


def test_unversioned_nonempty_database_is_never_adopted(tmp_path):
    """A lost version marker must not turn existing state into a new install."""
    source = damage(historical(tmp_path / "db.sqlite", 15), "PRAGMA user_version=0")
    before = digest(source)
    with pytest.raises(ValueError, match="without a schema version"):
        Database(source)
    assert digest(source) == before


@pytest.mark.parametrize("version", [v for v in ALL_VERSIONS if v < CURRENT_SCHEMA_VERSION])
def test_failed_upgrade_rolls_back_to_the_exact_previous_installation(
    tmp_path, monkeypatch, version,
):
    source = historical(tmp_path / "db.sqlite", version)
    with closing(sqlite3.connect(source)) as conn:
        dump = list(conn.iterdump())

    def interrupted(_conn):
        raise RuntimeError("DISPOSABLE_LAST_STEP_FAILURE")

    with monkeypatch.context() as patch:
        patch.setattr(Database, "_migrate_v16_to_v17", staticmethod(interrupted))
        with pytest.raises(RuntimeError, match="DISPOSABLE_LAST_STEP_FAILURE"):
            Database(source)
    assert Database.inspect_existing(source) == (version, "0")
    with closing(sqlite3.connect(source)) as conn:
        assert list(conn.iterdump()) == dump
    Database(source)
    assert Database.inspect_existing(source)[0] == CURRENT_SCHEMA_VERSION


def test_request_history_is_read_through_indexes(tmp_path):
    """Lists look up deliveries for every row; a scan there took a minute with 20,000 requests."""
    path = tmp_path / "db.sqlite"
    Database(path)
    with closing(sqlite3.connect(path)) as conn:
        for query, index in (
            ("SELECT id FROM outbox WHERE request_id='r' ORDER BY created_at,id", "outbox_request"),
            ("SELECT * FROM requests ORDER BY created_at DESC,id DESC LIMIT 100", "requests_recent"),
            ("SELECT * FROM audit ORDER BY at DESC,id DESC LIMIT 50", "audit_recent"),
            ("SELECT id FROM requests WHERE requester_id='u' ORDER BY created_at DESC,id DESC",
             "requests_requester"),
        ):
            plan = " ".join(row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + query))
            assert index in plan, plan


def test_failed_first_creation_leaves_no_partial_schema(tmp_path, monkeypatch):
    path = tmp_path / "new.sqlite"
    with monkeypatch.context() as patch:
        patch.setattr(
            "grant.db.SCHEMA", "CREATE TABLE users(id TEXT);\nCREATE TABLE broken(;\n",
        )
        with pytest.raises(sqlite3.DatabaseError):
            Database(path)
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0
    Database(path)
    assert Database.inspect_existing(path) == (CURRENT_SCHEMA_VERSION, "0")


def test_reopening_an_installation_changes_no_protected_row(tmp_path):
    source = historical(tmp_path / "db.sqlite", 15)
    Database(source)
    with closing(sqlite3.connect(source)) as conn:
        first = list(conn.iterdump())
    Database(source)
    with closing(sqlite3.connect(source)) as conn:
        assert list(conn.iterdump()) == first


def test_refusal_reason_names_objects_but_never_stored_values(tmp_path):
    source = damage(
        historical(tmp_path / "db.sqlite", 15),
        "UPDATE users SET email='private-person@example.invalid'", "DROP TABLE outbox",
    )
    with closing(sqlite3.connect(source)) as conn, pytest.raises(SchemaContractError) as refused:
        verify_installation(conn, max_version=CURRENT_SCHEMA_VERSION)
    assert "outbox" in str(refused.value)
    assert "private-person" not in str(refused.value) and str(tmp_path) not in str(refused.value)
    with closing(sqlite3.connect(source)) as conn:
        assert ("table", "users") in describe(conn)


@pytest.mark.parametrize("command", ["check", "backup", "restore", "serve", "user-add"])
def test_cli_refuses_incomplete_database_without_traceback_or_mutation(tmp_path, command):
    config = tmp_path / "state" / "config.json"
    cli = [sys.executable, "-m", "grant.cli", "--config", str(config)]
    assert subprocess.run([*cli, "init", "--dev"], capture_output=True, check=False).returncode == 0
    source = damage(
        historical(Settings.load(config).database, 15), "DROP TABLE requests",
    )
    before, output = digest(source), tmp_path / "output.sqlite"
    arguments = {
        "backup": ["--output", str(output)],
        "restore": ["--input", str(source), "--output", str(output)],
        "user-add": ["--username", "x", "--email", "x@example.invalid"],
    }.get(command, [])
    result = subprocess.run(
        [*cli, command, *arguments], capture_output=True, text=True, check=False, timeout=60,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode != 0
    assert f"{command.replace('-', '_').upper()}_REFUSED: " in result.stderr
    assert "required table" in result.stderr and "requests" in result.stderr
    assert "Traceback" not in result.stderr and str(tmp_path) not in result.stderr
    assert "DATABASE=ok" not in result.stdout and "Backup created" not in result.stdout
    assert digest(source) == before
    assert not output.exists()
