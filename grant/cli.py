"""Local installation lifecycle. No production or remote-system administration."""

import argparse
import errno
import getpass
import json
import os
import sqlite3
import sys
from pathlib import Path

from cryptography.fernet import Fernet

from .auth import Auth
from .config import Settings
from .db import CURRENT_SCHEMA_VERSION, Database
from .errors import GrantError
from .models import NewUser


def refuse_storage(operation: str, error: Exception) -> None:
    """Fail closed without dumping internal stack traces or private storage paths.

    Existing validation errors are static, bounded operator reasons. Unexpected
    filesystem / SQLite errors are deliberately generalized; no repair, retry,
    restore publication or recovery acknowledgment is performed.
    """
    reason = (
        str(error)
        if isinstance(error, (ValueError, RuntimeError))
        else "Not enough free disk space"
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
        or getattr(error, "errno", None) == errno.ENOSPC
        else "Invalid or inaccessible protected SQLite storage"
    )
    raise SystemExit(f"{operation}_REFUSED: {reason}") from None


def refuse_configuration(command: str, error: Exception) -> None:
    """Return bounded operator guidance for installation configuration failures."""
    operation = command.replace("-", "_").upper()
    if isinstance(error, FileNotFoundError):
        reason = (
            "Installation configuration is missing; use --config PATH or create "
            "the default .dev/config.json with grant init"
        )
    elif isinstance(error, ValueError) and not isinstance(error, json.JSONDecodeError):
        reason = str(error)
    else:
        reason = "Invalid or inaccessible installation configuration"
    raise SystemExit(f"{operation}_REFUSED: {reason}") from None


def main():
    parser = argparse.ArgumentParser(description="DataRelay Grant single-installation CLI")
    parser.add_argument(
        "--config",
        default=".dev/config.json",
        help="Installation configuration path (default: .dev/config.json)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser(
        "init",
        help="Create a new protected installation configuration",
        description=(
            "Create a new protected installation configuration. "
            "This does not create users or a database."
        ),
    )
    init.add_argument("--origin", default="http://127.0.0.1:8794",
                      help="Public address of this installation, https://... (default: %(default)s)")
    init.add_argument("--dev", action="store_true",
                      help="Trial on this computer only: allow an http:// address on loopback")
    init.add_argument(
        "--listen-port", type=int, default=0,
        help="Loopback port when it must differ from the port in --origin")
    user = sub.add_parser(
        "user-add",
        help="Create a local user account",
        description=(
            "Create a local user account in an existing installation. "
            "The password is prompted twice without echo."
        ),
    )
    user.add_argument("--username", required=True)
    user.add_argument("--email", required=True)
    user.add_argument("--role", choices=["admin", "member"], default="member",
                      help="admin sets up Grant; member submits and approves (default: %(default)s)")
    sub.add_parser(
        "serve",
        help="Serve Grant on the configured loopback port",
        description=(
            "Serve Grant on 127.0.0.1 using listen_port, or the configured origin port. "
            "TLS/reverse-proxy exposure is deployment-operator owned."
        ),
    )
    backup = sub.add_parser(
        "backup",
        help="Create a private SQLite backup at a new path",
        description=(
            "Create a private SQLite backup of existing installation state at a NEW path. "
            "This does not upgrade the database."
        ),
    )
    backup.add_argument("--output", type=Path, required=True)
    restore = sub.add_parser(
        "restore",
        help="Restore a backup into a new paused database",
        description=(
            "Restore a validated backup into a NEW database. "
            "Sessions are cleared and delivery/consumption remains PAUSED."
        ),
    )
    restore.add_argument("--input", type=Path, required=True)
    restore.add_argument("--output", type=Path, required=True)
    sub.add_parser(
        "check",
        help="Inspect existing installation health without mutation",
        description=(
            "Inspect existing database/schema/recovery-pause/SMTP state without "
            "initializing or migrating installation state."
        ),
    )
    resume = sub.add_parser(
        "recovery-resume",
        help="Resume a restored installation after external reconciliation",
        description=(
            "Resume a restored installation only after external reconciliation. "
            "Acknowledged resume cancels restored open requests and marks unfinished "
            "committed executions UNKNOWN."
        ),
    )
    resume.add_argument(
        "--acknowledge-external-reconciliation",
        action="store_true",
        help=(
            "Confirm external reconciliation; restored open requests are cancelled "
            "and unfinished committed executions become UNKNOWN"
        ),
    )
    recover = sub.add_parser(
        "account-recover",
        help="Reset one account's password or MFA when no administrator can",
        description=(
            "Reset the password and/or MFA of one existing account and end its sessions. "
            "Requests already waiting cannot be decided by signing in to that account."
        ),
    )
    recover.add_argument("--username", required=True)
    recover.add_argument("--reset-password", action="store_true",
                         help="Prompt twice for a new password without echo")
    recover.add_argument("--reset-mfa", action="store_true",
                         help="Remove MFA enrollment and recovery codes")
    sub.add_parser(
        "management-access-clear",
        help="Remove the administrator network restriction",
        description=(
            "Remove the administrator network restriction after it locked every "
            "administrator out. Accounts, sessions and approvals are unchanged."
        ),
    )
    args = parser.parse_args()
    os.umask(0o077)
    config = Path(args.config).resolve()
    if args.command == "init":
        data = {
            "database": str(config.parent / "grant.sqlite"),
            "encryption_key": Fernet.generate_key().decode(),
            "public_url": args.origin,
            "dev_mode": args.dev,
            "callback_urls": [],
            **({"listen_port": args.listen_port} if args.listen_port else {}),
        }
        try:
            Settings(**{**data, "database": Path(data["database"])})
            config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with config.open("x") as output:
                json.dump(data, output, indent=2)
        except FileExistsError:
            raise SystemExit("INIT_REFUSED: Configuration already exists") from None
        except ValueError as exc:
            refuse_configuration("init", exc)
        except OSError:
            raise SystemExit("INIT_REFUSED: Unable to create protected configuration") from None
        print("Configuration created. No users, integrations or external credentials created.")
        print("Next: create the first administrator with user-add --role admin, then serve.")
        return
    try:
        settings = Settings.load(config)
    except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError, ValueError, OSError) as exc:
        refuse_configuration(args.command, exc)
    if args.command == "restore":
        try:
            Database.restore(args.input, args.output)
        except (ValueError, OSError, sqlite3.DatabaseError) as exc:
            refuse_storage("RESTORE", exc)
        print("Restored NEW database; sessions cleared; delivery/consumption PAUSED.")
        print("Reconcile external effects and configure the new database before resuming.")
        return
    # Inspection and pre-upgrade backup may NOT bootstrap a missing database or
    # silently migrate old authorization state before a protected snapshot.
    if args.command == "check":
        if not settings.database.exists():
            raise SystemExit(
                "CHECK_REFUSED: Installation database is missing or not a regular file. For a new "
                "installation, create the first administrator with user-add --role admin")
        try:
            version, paused = Database.inspect_existing(settings.database)
        except (ValueError, OSError, sqlite3.DatabaseError) as exc:
            refuse_storage("CHECK", exc)
        if version != CURRENT_SCHEMA_VERSION:
            raise SystemExit("SCHEMA_UPGRADE_REQUIRED: backup first; check does not migrate")
        print("DATABASE=ok")
        print("PAUSED=" + paused)
        print("SMTP=" + ("CONFIGURED" if settings.smtp_host else "NOT_CONFIGURED"))
        return
    if args.command == "backup":
        try:
            Database.backup_existing(settings.database, args.output)
        except (ValueError, OSError, sqlite3.DatabaseError) as exc:
            refuse_storage("BACKUP", exc)
        print("Backup created. Protect the installation encryption key separately.")
        return
    # Refuse an unacknowledged recovery before Database() can create or
    # rewrite a restored SQLite file (including journal/header metadata).
    if args.command == "recovery-resume" and not args.acknowledge_external_reconciliation:
        raise SystemExit(
            "RECOVERY_RESUME_REFUSED: EXTERNAL_RECONCILIATION_ACK_REQUIRED. First compare the "
            "approved requests with what the connected systems really did, then repeat this "
            "command with --acknowledge-external-reconciliation.")
    try:
        db = Database(settings.database)
    except (ValueError, RuntimeError, OSError, sqlite3.DatabaseError) as exc:
        refuse_storage(args.command.replace("-", "_").upper(), exc)
    if args.command == "user-add":
        password = getpass.getpass("New password (8+ chars; uppercase, number, special): ")
        if password != getpass.getpass("Confirm password: "):
            raise SystemExit("Passwords do not match")
        draft = NewUser(username=args.username, email=args.email, password=password, role=args.role)
        user = Auth(db, settings).create_user(
            draft.username, draft.email, draft.password, draft.role
        )
        print("Created local account:", user["username"])
    elif args.command == "account-recover":
        from .account_admin import AccountAdmin

        if not (args.reset_password or args.reset_mfa):
            raise SystemExit(
                "ACCOUNT_RECOVER_REFUSED: choose --reset-password, --reset-mfa or both")
        replacement = None
        if args.reset_password:
            replacement = getpass.getpass("New password (8+ chars; uppercase, number, special): ")
            if replacement != getpass.getpass("Confirm password: "):
                raise SystemExit("Passwords do not match")
        try:
            result = AccountAdmin(db).recover_as_local_operator(
                args.username, password=replacement, mfa=args.reset_mfa)
        except GrantError as exc:
            raise SystemExit(f"ACCOUNT_RECOVER_REFUSED: {exc.code}") from None
        print(f"Account recovered; {result['sessions_revoked']} session(s) ended.")
    elif args.command == "management-access-clear":
        from .management_access import clear_as_local_operator

        clear_as_local_operator(db)
        print("Administrator network restriction removed.")
    elif args.command == "recovery-resume":
        from .core import Core

        try:
            result = Core(db, settings).resume_after_restore(
                acknowledged=args.acknowledge_external_reconciliation
            )
        except GrantError as exc:
            raise SystemExit(f"RECOVERY_RESUME_REFUSED: {exc.code}") from None
        print(json.dumps(result))
    elif args.command == "serve":
        import uvicorn

        from .app import create_app

        # Always loopback; an explicitly configured TLS reverse proxy is separate.
        # A thread that asks the database lets another run and waits for that one's turn
        # to end. At the default of 5 ms, some forty times per request, a request under
        # load kept the write lock for a third of a second.
        sys.setswitchinterval(0.0005)
        uvicorn.run(
            create_app(settings),
            host="127.0.0.1",
            port=settings.loopback_port,
            access_log=False,
            proxy_headers=False,
        )


if __name__ == "__main__":
    main()
