"""Check what the web console takes from the private Foundation repository.

    python3 tools/verify_foundation.py --metadata-only   the committed pins agree (public CI)
    python3 tools/verify_foundation.py                   and the built archive is the pinned one

The server uses nothing from Foundation; it installs from public packages only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / ".foundation/packs"


def pins(root: Path = ROOT) -> dict[str, str]:
    """Every private package the console needs: name -> archive file name."""
    base = json.loads((root / "web/foundation.lock.json").read_text())
    shell = json.loads((root / "web/foundation-shell.lock.json").read_text())["package"]
    return {
        **{item["name"]: f"datarelay-labs-{item['path']}-{base['version']}.tgz" for item in base["packages"]},
        shell["name"]: shell["archive"],
    }


def verify_metadata(root: Path = ROOT) -> None:
    package = json.loads((root / "web/package.json").read_text())
    locked = json.loads((root / "web/package-lock.json").read_text())["packages"]
    wanted = {name: "file:../.foundation/packs/" + archive for name, archive in pins(root).items()}
    selected = {name: source for kind in ("dependencies", "devDependencies")
                for name, source in package[kind].items() if name.startswith("@datarelay-labs/")}
    resolved = {path.removeprefix("node_modules/"): item.get("resolved") for path, item in locked.items()
                if path.startswith("node_modules/@datarelay-labs/")}
    if selected != resolved or any(wanted.get(name) != source for name, source in selected.items()):
        raise SystemExit("The console's Foundation packages differ from the committed pins")


def verify_shell(root: Path = ROOT) -> None:
    shell = json.loads((root / "web/foundation-shell.lock.json").read_text())["package"]
    archive = root / ".foundation/packs" / shell["archive"]
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != shell["sha256"]:
        raise SystemExit("Missing or changed Foundation archive: " + shell["archive"])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--metadata-only", action="store_true")
    args = parser.parse_args()
    verify_metadata()
    if not args.metadata_only:
        verify_shell()
    print("FOUNDATION_PINS=PASS" + (" (archives not checked)" if args.metadata_only else ""))


if __name__ == "__main__":
    main()
