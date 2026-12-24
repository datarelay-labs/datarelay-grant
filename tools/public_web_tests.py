"""Run the web unit tests that need no private Foundation package.

The tests are found by following their imports, so a new test joins by itself. They run in a
copy with a package file from which the private packages are removed; web/ stays untouched.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PRIVATE = "@datarelay-labs/"
IMPORT = re.compile(r"""(?:from\s*|import\s*\(?\s*|vi\.mock\(\s*)['"]([^'"]+)['"]""")


def resolve(origin: Path, name: str) -> Path | None:
    target = (origin.parent / name).resolve()
    for candidate in (target, *(target.with_name(target.name + end) for end in (".ts", ".tsx")), target / "index.ts"):
        if candidate.is_file():
            return candidate
    return None


def needs_foundation(path: Path, seen: set[Path]) -> bool:
    if path in seen or path.suffix not in {".ts", ".tsx", ".mjs", ".js"}:
        return False
    seen.add(path)
    for name in IMPORT.findall(path.read_text()):
        if name.startswith(PRIVATE):
            return True
        if name.startswith(".") and (target := resolve(path, name)) and needs_foundation(target, seen):
            return True
    return False


def public_tests(web: Path = WEB) -> list[Path]:
    return [path for path in sorted((web / "tests/unit").glob("*.test.ts")) if not needs_foundation(path, set())]


def without_private_packages(web: Path, target: Path) -> None:
    package = json.loads((web / "package.json").read_text())
    lock = json.loads((web / "package-lock.json").read_text())
    for owner in (package, lock["packages"][""]):
        for kind in ("dependencies", "devDependencies"):
            owner[kind] = {name: value for name, value in owner[kind].items() if not name.startswith(PRIVATE)}
    lock["packages"] = {path: item for path, item in lock["packages"].items() if PRIVATE not in path}
    (target / "package.json").write_text(json.dumps(package, indent=2) + "\n")
    (target / "package-lock.json").write_text(json.dumps(lock, indent=2) + "\n")


def main() -> int:
    tests = [path.relative_to(WEB).as_posix() for path in public_tests()]
    if not tests:
        raise SystemExit("No web test without private packages was found")
    base = ROOT / ".dev/web-public"
    shutil.rmtree(base, ignore_errors=True)
    copy = base / "web"
    copy.mkdir(parents=True)
    for name in ("src", "tests"):
        shutil.copytree(WEB / name, copy / name)
    for name in ("tsconfig.json", "vite.config.ts", "vitest.config.ts", "index.html"):
        shutil.copy(WEB / name, copy / name)
    # Some tests read files of the product next to web/.
    for path in ROOT.iterdir():
        if path.name not in {"web", ".git", ".dev", ".venv", ".foundation"}:
            (base / path.name).symlink_to(path)
    without_private_packages(WEB, copy)
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=copy, check=True)
    print(f"PUBLIC_WEB_TESTS={len(tests)} files", flush=True)
    return subprocess.run(["npx", "--no-install", "vitest", "run", *tests], cwd=copy, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
