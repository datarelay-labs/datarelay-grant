"""Create a local, exact-HEAD source+web candidate. Never publish or deploy it."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _same_clean_head(head: str, tree: str) -> bool:
    """Never label a candidate clean if its source changed after the Web build."""
    return (
        git("rev-parse", "HEAD") == head
        and git("rev-parse", "HEAD^{tree}") == tree
        and not git("status", "--porcelain", "--untracked-files=normal")
    )


def bundled_wheels() -> dict[str, bytes]:
    """Collect every locked runtime dependency for an install without network access.

    Wheels fit the Python version and platform of this build only. The generated
    requirements bind each one to its exact hash.
    """
    with tempfile.TemporaryDirectory() as scratch:
        wanted, wheels = Path(scratch) / "locked.txt", Path(scratch) / "wheels"
        subprocess.run(
            ["uv", "export", "--frozen", "--quiet", "--no-dev", "--no-emit-project",
             "--output-file", str(wanted)], cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
        subprocess.run([sys.executable, "-m", "venv", f"{scratch}/venv"], check=True)
        subprocess.run(
            [f"{scratch}/venv/bin/python", "-m", "pip", "download", "--quiet", "--no-deps",
             "--only-binary=:all:", "--dest", str(wheels), "-r", str(wanted)],
            cwd=ROOT, check=True)
        found = {path.name: path.read_bytes() for path in sorted(wheels.glob("*.whl"))}
    if not found:
        raise SystemExit("No locked runtime dependency was collected")
    lines = []
    for name, data in found.items():
        project, version = name.split("-")[:2]
        lines.append(f"{project.replace('_', '-')}=={version} --hash=sha256:{sha256(data)}\n")
    return {
        **{f"wheels/{name}": data for name, data in found.items()},
        "wheels/requirements.txt": "".join(lines).encode(),
    }


def web_notices() -> bytes:
    """License texts of the third-party code compiled into the web console.

    Python dependencies carry theirs inside each bundled wheel.
    """
    web = ROOT / "web"
    lock = json.loads((web / "package-lock.json").read_text())["packages"]
    parts = ["""Third-party software compiled into the DataRelay Grant web console (web/dist).
Licenses of the Python packages are inside each file in wheels/.
"""]
    for path, package in sorted(lock.items()):
        name = path.rpartition("node_modules/")[2]
        if not name or name.startswith("@datarelay-labs/") or package.get("dev") or package.get("devOptional"):
            continue
        texts = [file.read_text() for file in sorted((web / path).glob("*"))
                 if file.name.lower().startswith(("licen", "notice", "copying"))]
        if not texts:
            raise SystemExit(f"No license text found for {name}")
        parts.append(f"{'=' * 72}\n{name} {package['version']} ({package.get('license')})\n\n"
                     + "\n".join(texts))
    return "\n".join(parts).encode()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wheels", action="store_true",
        help="bundle locked runtime dependencies so deploy/grantctl.py can install offline")
    parser.add_argument("--output", type=Path, default=ROOT / ".dev/artifacts")
    args = parser.parse_args()
    if git("status", "--porcelain", "--untracked-files=normal"):
        raise SystemExit("Commit reviewed source before producing an exact-HEAD candidate")
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    timestamp = int(git("show", "-s", "--format=%ct", "HEAD"))
    subprocess.run(["npm", "--prefix", "web", "run", "check"], cwd=ROOT, check=True)
    if git("rev-parse", "HEAD") != head or git("status", "--porcelain"):
        raise SystemExit("Source changed while building the candidate")
    # HEAD, not the mutable index, owns the reviewed source blobs. An index
    # race can stage different bytes after the clean check and make an
    # index-backed archive falsely look clean even if the index is restored.
    tracked = {}
    for line in git("ls-tree", "-r", "--full-tree", "HEAD").splitlines():
        try:
            metadata, name = line.split("\t", 1)
            mode, kind, blob = metadata.split()
        except ValueError:
            raise SystemExit("Unsupported candidate Git tree entry") from None
        if kind != "blob" or mode not in ("100644", "100755") or name in tracked:
            raise SystemExit("Unsupported candidate Git tree entry")
        tracked[name] = (mode, blob)
    paths = [Path(name) for name in tracked]
    paths += sorted(p.relative_to(ROOT) for p in (ROOT / "web/dist").rglob("*") if p.is_file())
    entries = {}
    modes = {}
    for relative in paths:
        path = ROOT / relative
        name = relative.as_posix()
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
            raise SystemExit("Candidate contains an unsupported source entry")
        data = path.read_bytes()
        if name in tracked:
            mode, expected_blob = tracked[name]
            git_blob = b"blob " + str(len(data)).encode("ascii") + b"\0" + data
            if len(expected_blob) != 40 or hashlib.sha1(git_blob).hexdigest() != expected_blob:
                raise SystemExit("Source changed during candidate packaging (Git blob mismatch)")
            modes[name] = 0o755 if mode == "100755" else 0o644
        else:
            modes[name] = 0o755 if path.stat().st_mode & 0o111 else 0o644
        entries[name] = data
    if args.wheels:
        entries.update(bundled_wheels())
        entries["THIRD-PARTY-NOTICES.txt"] = web_notices()
    if not _same_clean_head(head, tree):
        raise SystemExit("Source changed during candidate packaging")
    foundation = json.loads((ROOT / "web/foundation.lock.json").read_text())
    manifest = {
        "schema_version": 1,
        "source_head": head,
        "source_tree": tree,
        "foundation_commit": foundation["commit"],
        "source_state": "clean",
        "dependencies": (
            f"bundled for Python {sys.version_info[0]}.{sys.version_info[1]} "
            f"{sysconfig.get_platform()}" if args.wheels else "not bundled"),
        "publication": "NOT_PUBLISHED",
        "release_readiness": "NOT_ASSERTED",
        "files": {name: sha256(data) for name, data in sorted(entries.items())},
    }
    entries["BUILD-MANIFEST.json"] = (
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    ).encode()
    args.output.mkdir(parents=True, exist_ok=True)
    archive = args.output / ("datarelay-grant-" + head[:12] + ".tar.gz")
    with (
        archive.open("xb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=timestamp) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as bundle,
    ):
        for name, data in sorted(entries.items()):
            info = tarfile.TarInfo("datarelay-grant/" + name)
            info.size = len(data)
            info.mtime = timestamp
            info.mode = modes.get(name, 0o644)
            bundle.addfile(info, io.BytesIO(data))
    if not _same_clean_head(head, tree):
        archive.unlink()
        raise SystemExit("Source changed during candidate packaging")
    digest = sha256(archive.read_bytes())
    archive.with_suffix(archive.suffix + ".sha256").write_text(digest + "  " + archive.name + "\n")
    print(json.dumps({"archive": str(archive), "sha256": digest, "head": head}))


if __name__ == "__main__":
    main()
