"""This repository is public. Private Foundation packages and secrets must never enter it."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Kinds of file that only ever come from a private build, an installation or a person.
FORBIDDEN = re.compile(
    r"(^|/)\.foundation/|\.(whl|tgz|tar|zip|pem|key|p12|pfx|env|sqlite|db)$|\.sqlite-|(^|/)\.env(\.|$)")
SECRETS = re.compile(
    rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s+[A-Za-z0-9+/]{40}|\bgh[pousr]_[A-Za-z0-9]{36}"
    rb"|\bgithub_pat_[A-Za-z0-9_]{40}|\bAKIA[0-9A-Z]{16}\b")


def tracked() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
    return [name for name in listed.decode().split("\0") if name]


def test_no_private_or_binary_package_is_tracked():
    names = tracked()
    assert "grant/app.py" in names
    assert [name for name in names if FORBIDDEN.search(name)] == []


def test_no_credential_is_tracked():
    found = [name for name in tracked()
             if (ROOT / name).is_file() and SECRETS.search((ROOT / name).read_bytes())]
    assert found == []


def test_the_server_installs_from_public_packages_only():
    lock = (ROOT / "uv.lock").read_text()
    sources = set(re.findall(r"^source = (.*)$", lock, re.MULTILINE))
    assert sources == {'{ registry = "https://pypi.org/simple" }', '{ editable = "." }'}
