"""Install, upgrade, automatic return and rollback of real native packages.

Uses the actual builder, verifier, installer, virtual environments and a running
Grant process in private temporary directories. Only the npm build is replaced
by a placeholder page. No system service, account or path is touched.
"""

import json
import shutil
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from urllib.request import urlopen

import pytest

from grant.db import CURRENT_SCHEMA_VERSION
from tools import build_candidate

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = """
import sys
from pathlib import Path
from grant.auth import Auth
from grant.config import Settings
from grant.db import Database
s = Settings.load(Path(sys.argv[1]))
Auth(Database(s.database), s).create_user("admin", "admin@example.invalid", "NativeTest1!", "admin")
"""


class Packages:
    """Commits variants of this source and packages each with the real builder."""

    def __init__(self, directory: Path, monkeypatch):
        self.source, self.output = directory / "source", directory / "packages"
        listed = subprocess.check_output(
            ["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, text=True).splitlines()
        for name in listed:
            if (ROOT / name).is_file():
                target = self.source / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / name, target)
        (self.source / "web/dist").mkdir(parents=True, exist_ok=True)
        (self.source / "web/dist/index.html").write_text("<html>Placeholder</html>")
        self.git("init", "-q")
        monkeypatch.setattr(build_candidate, "ROOT", self.source)
        actual = subprocess.run
        monkeypatch.setattr(build_candidate.subprocess, "run", lambda command, *a, **k: (
            subprocess.CompletedProcess(command, 0) if command[0] == "npm"
            else actual(command, *a, **k)))
        self.wheels = build_candidate.bundled_wheels()
        monkeypatch.setattr(build_candidate, "bundled_wheels", lambda: self.wheels)
        monkeypatch.setattr(build_candidate, "web_notices", lambda: b"Placeholder")
        self.monkeypatch = monkeypatch

    def git(self, *arguments):
        return subprocess.check_output(
            ["git", "-c", "user.name=QA", "-c", "user.email=qa@example.invalid", *arguments],
            cwd=self.source, text=True).strip()

    def build(self, *edits, wheels=True) -> list[str]:
        """Return installer arguments for a new version with these source edits."""
        for path, old, new in edits:
            text = (self.source / path).read_text()
            assert old in text
            (self.source / path).write_text(text.replace(old, new, 1))
        self.git("add", "-A", "-f", "--", ".", ":!web/dist")
        self.git("commit", "-qm", "version", "--allow-empty")
        self.monkeypatch.setattr(sys, "argv", [
            "build", "--output", str(self.output), *(["--wheels"] if wheels else [])])
        build_candidate.main()
        head = self.git("rev-parse", "HEAD")
        archive = self.output / f"datarelay-grant-{head[:12]}.tar.gz"
        return ["--archive", str(archive), "--head", head,
                "--sha256", build_candidate.sha256(archive.read_bytes())]


class Site:
    def __init__(self, directory: Path):
        self.prefix, self.state = directory / "opt", directory / "var"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.origin = f"http://127.0.0.1:{probe.getsockname()[1]}"
        self.database = self.state / "grant.sqlite"

    def ctl(self, *arguments) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ROOT / "deploy/grantctl.py"), "--prefix", str(self.prefix),
             "--state", str(self.state), *arguments],
            capture_output=True, text=True, check=False, timeout=240)

    def ok(self, *arguments) -> str:
        done = self.ctl(*arguments)
        assert done.returncode == 0, done.stderr + (
            (self.state / "serve.log").read_text() if (self.state / "serve.log").exists() else "")
        return done.stdout

    def refused(self, *arguments) -> str:
        done = self.ctl(*arguments)
        assert done.returncode != 0 and "Traceback" not in done.stderr, done.stderr
        return done.stderr

    @property
    def active(self) -> str:
        return (self.prefix / "current").resolve().name

    def query(self, sql: str):
        with closing(sqlite3.connect(f"file:{self.database}?mode=ro", uri=True)) as conn:
            return conn.execute(sql).fetchone()[0]


@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        yield Packages(tmp_path_factory.mktemp("native"), patch)


@pytest.fixture
def site(tmp_path, packages):
    installed = Site(tmp_path)
    first = packages.build()
    told = installed.ok(
        "--service", "process", "install", *first, "--origin", installed.origin, "--dev")
    current = installed.prefix / "current"
    subprocess.run(
        [current / ".venv/bin/python", "-c", ACCOUNT, installed.state / "grant.json"],
        cwd=current, check=True)
    # The start command that the installer prints must work exactly as printed.
    subprocess.run([sys.executable, *told.splitlines()[-1].split()], check=True)
    yield installed
    installed.ctl("stop")


def test_installation_is_private_offline_healthy_and_not_repeated(site, packages):
    status = json.loads(site.ok("status"))
    assert status["healthy"] and "DATABASE=ok" in status["check"]
    assert site.state.stat().st_mode & 0o077 == 0
    assert (site.state / "grant.json").stat().st_mode & 0o077 == 0
    with urlopen(site.origin) as page:  # The packaged console, from the active version.
        assert b"Placeholder" in page.read()
    # Configuration and data are outside every version directory.
    assert not list(site.prefix.rglob("*.sqlite")) and not list(site.prefix.rglob("grant.json"))
    again = site.refused(
        "--service", "process", "install", *packages.build(), "--origin", site.origin, "--dev")
    assert "already exists" in again


def test_upgrade_keeps_data_and_rollback_returns(site, packages):
    first = site.active
    out = site.ok("upgrade", *packages.build(
        ("grant/__init__.py", "__version__ = ", "__version__ = 'next' or ")))
    second = site.active
    assert second != first and "healthy" in out
    assert site.query("SELECT COUNT(*) FROM users") == 1
    backup = Path(json.loads(site.ok("status"))["last_backup"])
    assert backup.stat().st_mode & 0o077 == 0
    assert "already active" in site.refused(
        "upgrade", *["--archive", *packages_args(packages)])
    site.ok("rollback")
    assert site.active == first
    # The schema did not change, so nothing was restored or paused.
    assert site.query("SELECT value FROM runtime WHERE key='paused'") == "0"
    assert json.loads(site.ok("status"))["healthy"]


def packages_args(packages) -> list[str]:
    head = packages.git("rev-parse", "HEAD")
    archive = packages.output / f"datarelay-grant-{head[:12]}.tar.gz"
    return [str(archive), "--head", head, "--sha256", build_candidate.sha256(archive.read_bytes())]


def test_altered_or_incomplete_package_is_refused_before_any_change(site, packages):
    before = site.active
    arguments = packages.build()
    damaged = Path(arguments[1]).with_name("damaged.tar.gz")
    damaged.write_bytes(Path(arguments[1]).read_bytes()[:-20] + b"x" * 20)
    assert "verification failed" in site.refused(
        "upgrade", "--archive", str(damaged), *arguments[2:])
    assert "no bundled dependencies" in site.refused("upgrade", *packages.build(wheels=False))
    assert site.active == before and json.loads(site.ok("status"))["healthy"]
    assert not list((site.state / "backups").iterdir())


def test_version_that_does_not_start_returns_to_the_previous_one(site, packages):
    before = site.active
    message = site.refused("upgrade", *packages.build(
        ("grant/app.py", "def create_app(settings: Settings) -> FastAPI:\n",
         "def create_app(settings: Settings) -> FastAPI:\n    raise RuntimeError('broken')\n")))
    packages.git("revert", "--no-edit", "HEAD")
    assert "Returned to" in message and "healthy" in message and "kept" in message
    assert site.active == before and json.loads(site.ok("status"))["healthy"]
    assert site.query("SELECT value FROM runtime WHERE key='paused'") == "0"


def newer_schema(broken: bool) -> list[tuple[str, str, str]]:
    """A version that adds the next schema, optionally unable to serve."""
    step = CURRENT_SCHEMA_VERSION + 1
    edits = [
        ("grant/db.py", f"CURRENT_SCHEMA_VERSION = {step - 1}", f"CURRENT_SCHEMA_VERSION = {step}"),
        ("grant/db.py", f"PRAGMA user_version={step - 1};\n\"\"\"",
         f"CREATE TABLE IF NOT EXISTS later(id TEXT);\nPRAGMA user_version={step};\n\"\"\""),
        ("grant/db.py", "    def connect(self) -> sqlite3.Connection:",
         (f"    @staticmethod\n    def _migrate_v{step - 1}_to_v{step}(conn):\n"
          f"        conn.execute('CREATE TABLE later(id TEXT)')\n"
          f"        conn.execute('PRAGMA user_version={step}')\n\n"
          "    def connect(self) -> sqlite3.Connection:")),
        ("grant/schema_contract.json", "\n }\n}\n",
         f",\n  \"{step}\": {{\"add\": [[\"table\", \"later\"]], \"remove\": []}}\n }}\n}}\n"),
    ]
    if broken:
        edits.append(("grant/app.py", "def create_app(settings: Settings) -> FastAPI:\n",
                      "def create_app(settings: Settings) -> FastAPI:\n    raise RuntimeError('x')\n"))
    return edits


def test_failed_schema_upgrade_restores_the_backup_paused(site, packages):
    before = site.active
    message = site.refused("upgrade", *packages.build(*newer_schema(broken=True)))
    packages.git("revert", "--no-edit", "HEAD")
    assert "restored from the backup and is PAUSED" in message
    assert site.active == before
    assert site.query("PRAGMA user_version") == CURRENT_SCHEMA_VERSION
    assert site.query("SELECT value FROM runtime WHERE key='paused'") == "1"
    assert site.query("SELECT COUNT(*) FROM users") == 1
    assert len(list(site.state.glob("replaced-*.sqlite"))) == 1


def test_rollback_across_a_schema_change_needs_explicit_restore(site, packages):
    before = site.active
    site.ok("upgrade", *packages.build(*newer_schema(broken=False)))
    packages.git("revert", "--no-edit", "HEAD")
    after = site.active
    assert "--restore-backup" in site.refused("rollback")
    assert site.active == after and json.loads(site.ok("status"))["healthy"]
    out = site.ok("rollback", "--restore-backup")
    assert "PAUSED" in out and site.active == before
    assert site.query("PRAGMA user_version") == CURRENT_SCHEMA_VERSION
    assert site.query("SELECT value FROM runtime WHERE key='paused'") == "1"


def test_failed_migration_restarts_the_previous_version_unchanged(site, packages):
    before = site.active
    edits = newer_schema(broken=False)
    edits[2] = (*edits[2][:2], edits[2][2].replace("CREATE TABLE later(id TEXT)", "not sql"))
    message = site.refused("upgrade", *packages.build(*edits))
    packages.git("revert", "--no-edit", "HEAD")
    assert "Upgrade failed, previous version restarted" in message
    assert site.active == before and json.loads(site.ok("status"))["healthy"]
    assert site.query("PRAGMA user_version") == CURRENT_SCHEMA_VERSION
    assert site.query("SELECT value FROM runtime WHERE key='paused'") == "0"


def test_internal_port_can_differ_from_the_public_https_port(tmp_path, packages):
    """https://host:8443 behind a proxy: the proxy owns 8443, Grant needs another port."""
    installed = Site(tmp_path)
    port = installed.origin.rsplit(":", 1)[1]
    installed.ok("--service", "process", "install", *packages.build(),
                 "--origin", "https://grant.example.test:8443", "--listen-port", port)
    installed.ok("start")
    try:
        assert json.loads(installed.ok("status"))["healthy"]
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 8443))
    finally:
        installed.ok("stop")


def test_stop_never_signals_a_process_that_is_not_this_grant(site):
    site.ok("stop")
    bystander = subprocess.Popen(["sleep", "60"])
    try:
        (site.state / "serve.pid").write_text(str(bystander.pid))
        site.ok("stop")
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()
