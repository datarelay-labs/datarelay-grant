"""The console takes exactly the pinned private packages, and nothing it does not use."""

import json
import re
import shutil
from pathlib import Path

import pytest

from tools import verify_foundation

ROOT = Path(__file__).resolve().parents[1]


def test_committed_pins_agree():
    verify_foundation.verify_metadata()


@pytest.fixture
def copy(tmp_path):
    (tmp_path / "web").mkdir()
    for name in ("foundation.lock.json", "foundation-shell.lock.json", "package.json", "package-lock.json"):
        shutil.copy(ROOT / "web" / name, tmp_path / "web" / name)
    return tmp_path


def test_another_or_additional_private_package_is_refused(copy):
    path = copy / "web/package.json"
    package = json.loads(path.read_text())
    package["dependencies"]["@datarelay-labs/extra"] = "file:../.foundation/packs/extra.tgz"
    path.write_text(json.dumps(package))
    with pytest.raises(SystemExit, match="differ from the committed pins"):
        verify_foundation.verify_metadata(copy)


def test_a_missing_or_changed_archive_is_refused(copy):
    with pytest.raises(SystemExit, match="Missing or changed"):
        verify_foundation.verify_shell(copy)
    packs = copy / ".foundation/packs"
    packs.mkdir(parents=True)
    (packs / verify_foundation.pins(copy)["@datarelay-labs/control-clone"]).write_bytes(b"other")
    with pytest.raises(SystemExit, match="Missing or changed"):
        verify_foundation.verify_shell(copy)


def test_the_console_imports_only_what_it_declares():
    declared = set(verify_foundation.pins())
    used = {match for path in (ROOT / "web/src").glob("*.ts*")
            for match in re.findall(r"['\"](@datarelay-labs/[a-z0-9-]+)", path.read_text())}
    assert used == {"@datarelay-labs/foundation", "@datarelay-labs/control-clone"} <= declared


def test_public_web_tests_follow_imports(tmp_path):
    from tools import public_web_tests

    names = {path.name for path in public_web_tests.public_tests()}
    assert "email-decision-public-landing.test.ts" in names
    assert "login.test.ts" not in names  # Through src/login.tsx.
    public_web_tests.without_private_packages(ROOT / "web", tmp_path)
    for name in ("package.json", "package-lock.json"):
        assert "@datarelay-labs/" not in (tmp_path / name).read_text().replace("@datarelay-labs/grant-web", "")
