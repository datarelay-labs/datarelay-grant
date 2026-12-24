#!/usr/bin/env python3
"""Install, upgrade and roll back one native DataRelay Grant installation.

    grantctl.py install  --archive FILE --head SHA --sha256 SHA --origin https://grant.example
    grantctl.py upgrade  --archive FILE --head SHA --sha256 SHA
    grantctl.py rollback [--restore-backup]
    grantctl.py status

Each version gets its own directory and Python environment; ``current`` points to
the active one. Configuration, database and backups live outside every version.
An upgrade takes a verified backup, migrates while the service is stopped, and
returns to the previous version by itself if the new one does not become healthy.
No container is used, and TLS stays with the operator's reverse proxy.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
UNIT = "datarelay-grant.service"
ACCOUNT = "datarelay-grant"
PREFIX, STATE = Path("/opt/datarelay-grant"), Path("/var/lib/datarelay-grant")


class Refused(SystemExit):
    def __init__(self, reason: str):
        super().__init__(f"GRANTCTL_REFUSED: {reason}")


def say(message: str) -> None:
    print(message, flush=True)


def run(*command: str | Path, **options) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(part) for part in command], text=True, capture_output=True, check=False, **options)


class Installation:
    def __init__(self, args: argparse.Namespace):
        self.prefix, self.state = args.prefix.absolute(), args.state.absolute()
        self.service = args.service
        self.releases, self.current = self.prefix / "releases", self.prefix / "current"
        self.config, self.record = self.state / "grant.json", self.prefix / "install.json"
        self.backups = self.state / "backups"

    # --- recorded facts -------------------------------------------------
    def history(self) -> dict:
        try:
            return json.loads(self.record.read_text())
        except FileNotFoundError:
            raise Refused("No installation found at this prefix") from None

    def remember(self, **facts) -> None:
        known = json.loads(self.record.read_text()) if self.record.exists() else {}
        staged = self.record.with_suffix(".new")
        staged.write_text(json.dumps({**known, **facts}, indent=2) + "\n")
        staged.replace(self.record)

    def settings(self) -> dict:
        return json.loads(self.config.read_text())

    @property
    def database(self) -> Path:
        return Path(self.settings()["database"])

    # --- running Grant code as the service account ----------------------
    def owner(self) -> dict:
        """Drop to the service account when a system service is managed as root."""
        if self.service != "systemd":
            return {}
        account = pwd.getpwnam(ACCOUNT)
        return {"user": account.pw_uid, "group": account.pw_gid, "extra_groups": []}

    def grant(self, release: Path, *arguments: str | Path) -> subprocess.CompletedProcess:
        return run(release / ".venv/bin/python", "-m", "grant.cli", "--config", self.config,
                   *arguments, cwd=release, **self.owner())

    def python(self, release: Path, code: str, *arguments: str | Path) -> str:
        done = run(release / ".venv/bin/python", "-c", code, *arguments, cwd=release, **self.owner())
        if done.returncode:
            raise RuntimeError((done.stderr.strip().splitlines() or ["failed"])[-1])
        return done.stdout.strip()

    def schema(self, release: Path) -> tuple[int, int]:
        """(schema of the saved database after full verification, newest this release supports)."""
        found = self.python(
            release, "import sys;from pathlib import Path;from grant import db;"
            "print(db.Database.inspect_existing(Path(sys.argv[1]))[0], db.CURRENT_SCHEMA_VERSION)",
            self.database)
        actual, supported = found.split()
        return int(actual), int(supported)

    # --- service control ------------------------------------------------
    def systemctl(self, *arguments: str) -> subprocess.CompletedProcess:
        scope = ["--user"] if self.service == "systemd-user" else []
        return run("systemctl", *scope, *arguments)

    def unit_path(self) -> Path:
        if self.service == "systemd-user":
            return Path.home() / ".config/systemd/user" / UNIT
        return Path("/etc/systemd/system") / UNIT

    def install_service(self) -> None:
        if self.service == "process":
            return
        system = self.service == "systemd"
        text = f"""[Unit]
Description=DataRelay Grant approval service
After=network-online.target
Wants=network-online.target

[Service]
{f'User={ACCOUNT}' if system else ''}
WorkingDirectory={self.current}
ExecStart={self.current}/.venv/bin/python -m grant.cli --config {self.config} serve
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
UMask=0077
NoNewPrivileges=yes
LockPersonality=yes
RestrictSUIDSGID=yes
"""
        if system:  # These need privileges a user service manager does not have.
            text += f"""ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
CapabilityBoundingSet=
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
ReadWritePaths={self.state}
"""
        text += f"""
[Install]
WantedBy={'multi-user' if system else 'default'}.target
"""
        self.unit_path().parent.mkdir(parents=True, exist_ok=True)
        self.unit_path().write_text(text)
        self.systemctl("daemon-reload")
        enabled = self.systemctl("enable", UNIT)
        if enabled.returncode:
            raise Refused(f"Could not enable the service: {enabled.stderr.strip()}")

    def start(self) -> None:
        if self.service != "process":
            self.systemctl("reset-failed", UNIT)
            self.systemctl("start", UNIT)
            return
        with (self.state / "serve.log").open("ab") as log:
            process = subprocess.Popen(
                [str(self.current / ".venv/bin/python"), "-m", "grant.cli",
                 "--config", str(self.config), "serve"],
                cwd=self.current, stdout=log, stderr=log, start_new_session=True)
        (self.state / "serve.pid").write_text(str(process.pid))

    def stop(self) -> None:
        if self.service != "process":
            stopped = self.systemctl("stop", UNIT)
            if stopped.returncode:
                raise Refused(f"Could not stop the service: {stopped.stderr.strip()}")
            return
        pidfile = self.state / "serve.pid"
        if not pidfile.exists():
            return
        pid = int(pidfile.read_text())
        try:  # After a reboot the number may belong to somebody else's process.
            ours = str(self.config).encode() in Path(f"/proc/{pid}/cmdline").read_bytes()
        except (FileNotFoundError, ProcessLookupError):
            ours = False
        if not ours:
            pidfile.unlink()
            return
        try:
            os.kill(pid, signal.SIGTERM)
            for _ in range(300):
                # Reap our own child; for any other parent, poll until it is gone.
                try:
                    os.waitpid(pid, os.WNOHANG)
                except ChildProcessError:
                    pass
                os.kill(pid, 0)
                time.sleep(0.1)
            raise Refused("Grant did not stop within 30 seconds")
        except ProcessLookupError:
            pidfile.unlink()

    def healthy(self, seconds: int | None = None) -> bool:
        """Grant answers its own origin and its database passes the full check."""
        if seconds is None:
            # Every start reads the whole database first; allow for a disk of 20 MB/s.
            size = self.database.stat().st_size if self.database.exists() else 0
            seconds = 40 + size // 20_000_000
        origin = urlsplit(self.settings()["public_url"])
        port = self.settings().get("listen_port") or origin.port or 8794
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                connection.request("GET", "/api/v1/auth/session", headers={"Host": origin.netloc})
                status = connection.getresponse().status
                connection.close()
                if status == 401:  # Correct answer for a visitor who is not signed in.
                    return self.grant(self.current, "check").returncode == 0
            except OSError:
                pass
            time.sleep(0.5)
        return False

    # --- versions ---------------------------------------------------------
    def stage(self, archive: Path, head: str, sha256: str) -> Path:
        """Verify the package, then build its private directory and environment."""
        sys.path.insert(0, str(HERE.parent / "tools"))
        from verify_candidate import verify

        try:
            verify(archive, head, sha256)
        except (OSError, ValueError, tarfile.TarError) as exc:
            raise Refused(f"Package verification failed: {exc}") from None
        release = self.releases / head[:12]
        if release.exists():
            if (release / ".complete").exists():
                return release
            shutil.rmtree(release)  # Left by an interrupted attempt; never active.
        self.releases.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.releases, prefix=".staging-") as staging:
            with tarfile.open(archive, "r:gz") as bundle:
                bundle.extractall(staging, filter="data")
            (Path(staging) / "datarelay-grant").rename(release)
        wheels = release / "wheels"
        if not (wheels / "requirements.txt").exists():
            shutil.rmtree(release)
            raise Refused("This package has no bundled dependencies; build it with --wheels")
        for step in (
            [sys.executable, "-m", "venv", release / ".venv"],
            [release / ".venv/bin/python", "-m", "pip", "install", "--quiet", "--no-index",
             "--no-deps", "--require-hashes", "--find-links", wheels,
             "-r", wheels / "requirements.txt"],
            [release / ".venv/bin/python", "-m", "compileall", "-q", release / "grant"],
        ):
            done = run(*step, cwd=release)
            if done.returncode:
                shutil.rmtree(release)
                raise Refused(f"Could not prepare the version: {done.stderr.strip()[-400:]}")
        (release / ".complete").touch()
        return release

    def activate(self, release: Path) -> None:
        staged = self.prefix / ".current-new"
        staged.unlink(missing_ok=True)
        staged.symlink_to(release)
        staged.replace(self.current)

    # --- commands ---------------------------------------------------------
    def install(self, args: argparse.Namespace) -> None:
        if self.record.exists() or self.config.exists():
            raise Refused("An installation or its state already exists here; use upgrade")
        if self.service == "systemd" and os.geteuid():
            raise Refused("A system service needs root; or use --service systemd-user")
        self.prefix.mkdir(parents=True, exist_ok=True)
        release = self.stage(args.archive, args.head, args.sha256)
        if self.service == "systemd" and run("getent", "passwd", ACCOUNT).returncode:
            made = run("useradd", "--system", "--home-dir", self.state,
                       "--shell", "/usr/sbin/nologin", ACCOUNT)
            if made.returncode:
                raise Refused(f"Could not create the service account: {made.stderr.strip()}")
        for directory in (self.state, self.backups):
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory.chmod(0o700)
            if self.service == "systemd":
                shutil.chown(directory, ACCOUNT, ACCOUNT)
        created = self.grant(
            release, "init", "--origin", args.origin, *(["--dev"] if args.dev else []),
            *(["--listen-port", str(args.listen_port)] if args.listen_port else []))
        if created.returncode:
            raise Refused(created.stderr.strip())
        self.activate(release)
        self.install_service()
        self.remember(current=release.name, previous=None, backup=None, service=self.service)
        say(f"Installed {release.name}. The service is not started yet.")
        say("Create the first administrator, then start it:")
        prefix = f"sudo -u {ACCOUNT} " if self.service == "systemd" else ""
        say(f"  cd {self.current} && {prefix}.venv/bin/python -m grant.cli --config {self.config} "
            "user-add --username NAME --email ADDRESS --role admin")
        places = "".join(
            f"--{name} {value} " for name, value, default in (
                ("prefix", self.prefix, PREFIX), ("state", self.state, STATE)) if value != default)
        say(f"  {Path(__file__).absolute()} {places}start")

    def upgrade(self, args: argparse.Namespace) -> None:
        self.history()
        previous = self.current.resolve()
        release = self.stage(args.archive, args.head, args.sha256)
        if release == previous:
            raise Refused("This version is already active")
        try:
            before, supported = self.schema(release)
        except RuntimeError as exc:
            raise Refused(f"The saved database did not pass verification: {exc}") from None
        if before > supported:
            raise Refused("The saved database is newer than this version supports")
        self.stop()
        backup = self.backups / time.strftime(f"before-{release.name}-%Y%m%dT%H%M%SZ.sqlite",
                                              time.gmtime())
        saved = self.grant(release, "backup", "--output", backup)
        if saved.returncode:
            self.start()
            raise Refused(f"Backup failed, nothing was changed: {saved.stderr.strip()}")
        say(f"Verified backup: {backup}")
        try:
            # Migrate while stopped: no request, mail or callback can happen in between.
            self.python(release, "import sys;from pathlib import Path;from grant.db import Database;"
                        "Database(Path(sys.argv[1]))", self.database)
        except RuntimeError as exc:
            self.start()  # The migration is one transaction, so the old data is intact.
            raise Refused(f"Upgrade failed, previous version restarted: {exc}") from None
        self.activate(release)
        self.start()
        if self.healthy():
            self.remember(current=release.name, previous=previous.name, backup=str(backup))
            say(f"Upgraded {previous.name} -> {release.name}. The service is healthy.")
            return
        self.stop()
        changed = before != supported
        if changed:
            self.replace_database(previous, backup)
        self.activate(previous)
        self.start()
        state = "healthy" if self.healthy() else "NOT healthy; inspect the service log"
        raise Refused(
            f"{release.name} did not become healthy. Returned to {previous.name}, which is {state}."
            + (" The database was restored from the backup and is PAUSED until recovery-resume."
               if changed else " The database was kept."))

    def replace_database(self, release: Path, backup: Path) -> Path:
        """Put a backup in place, paused, keeping the replaced database beside it."""
        database, stamp = self.database, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        restored = database.with_name(f"restored-{stamp}.sqlite")
        done = self.grant(release, "restore", "--input", backup, "--output", restored)
        if done.returncode:
            raise Refused(f"Restore failed, the database was not changed: {done.stderr.strip()}")
        kept = database.with_name(f"replaced-{stamp}.sqlite")
        for suffix in ("", "-wal", "-shm"):
            part = Path(f"{database}{suffix}")
            if part.exists():
                part.rename(f"{kept}{suffix}")
        restored.rename(database)
        return kept

    def rollback(self, args: argparse.Namespace) -> None:
        known = self.history()
        if not known.get("previous"):
            raise Refused("There is no previous version to return to")
        previous, active = self.releases / known["previous"], self.current.resolve()
        actual, _newest = self.schema(active)
        supported = int(self.python(
            previous, "from grant.db import CURRENT_SCHEMA_VERSION;print(CURRENT_SCHEMA_VERSION)"))
        restore = actual > supported
        if restore and not args.restore_backup:
            raise Refused(
                f"{previous.name} cannot read the upgraded database. Add --restore-backup to use "
                f"{known['backup']}; everything recorded since then stays only in the replaced file")
        self.stop()
        if restore:
            try:
                kept = self.replace_database(previous, Path(known["backup"]))
            except Refused:
                self.start()
                raise
            say(f"Replaced database kept at {kept}")
        self.activate(previous)
        self.start()
        self.remember(current=previous.name, previous=active.name, backup=None)
        if not self.healthy():
            raise Refused(f"{previous.name} is active but not healthy; inspect the service log")
        say(f"Returned to {previous.name}. The service is healthy.")
        if restore:
            say("Delivery and execution are PAUSED. Reconcile external effects, then run "
                "recovery-resume.")

    def status(self) -> bool:
        known, healthy = self.history(), self.healthy(5)
        checked = self.grant(self.current, "check")
        say(json.dumps({
            "active": self.current.resolve().name, "previous": known.get("previous"),
            "last_backup": known.get("backup"), "healthy": healthy,
            "check": (checked.stdout or checked.stderr).split("\n")[:-1],
        }, indent=2))
        return healthy


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--prefix", type=Path, default=PREFIX)
    parser.add_argument("--state", type=Path, default=STATE)
    parser.add_argument(
        "--service", choices=["systemd", "systemd-user", "process"],
        help="systemd: system service (default); process: plain background process for evaluation")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("install", "upgrade"):
        command = commands.add_parser(name)
        command.add_argument("--archive", type=Path, required=True)
        command.add_argument("--head", required=True, help="Independently recorded source commit")
        command.add_argument("--sha256", required=True, help="Independently recorded package hash")
        if name == "install":
            command.add_argument("--origin", required=True, help="Public address, https://...")
            command.add_argument("--dev", action="store_true", help="Allow a loopback http origin")
            command.add_argument(
                "--listen-port", type=int, default=0,
                help="Loopback port for the reverse proxy (default: port of --origin, or 8794)")
    commands.add_parser("rollback").add_argument("--restore-backup", action="store_true")
    for name in ("start", "stop", "status"):
        commands.add_parser(name)
    args = parser.parse_args()
    if sys.version_info < (3, 12) or not re.match("linux", sys.platform):
        raise Refused("Python 3.12 or newer on Linux is required")
    os.umask(0o022)
    os.environ["PATH"] = os.environ.get("PATH", "") + ":/usr/sbin:/usr/bin:/sbin:/bin"
    site = Installation(args)
    if args.service is None:
        site.service = site.history()["service"] if site.record.exists() else "systemd"
    if args.command in ("install", "upgrade", "rollback"):
        getattr(site, args.command)(args)
    elif args.command == "stop":
        site.stop()
        say("Stopped.")
    elif args.command == "start":
        site.history()
        site.start()
        if not site.healthy():
            raise Refused("Grant did not become healthy; inspect the service log")
        say("Started and healthy.")
    elif not site.status():
        raise SystemExit(1)


if __name__ == "__main__":
    main()
