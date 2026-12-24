#!/usr/bin/env bash
# Reproducible product checks. Isolated tools; no system package or policy changes.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PATH="$ROOT/.dev/node-runtime/node_modules/.bin:$ROOT/.dev/toolchain/bin:$PATH"
# Vite builds replace web/dist. Serialize only web and browser qualifications,
# preventing a concurrent Playwright run from observing FRONTEND_NOT_BUILT.
if [[ "${1:-}" == "web" || "${1:-}" == "browser" ]] && command -v flock >/dev/null 2>&1; then
  if [[ "${GRANT_WEB_BROWSER_LOCK_HELD:-}" != "1" ]]; then
    mkdir -p "$ROOT/.dev"
    exec flock -w 180 "$ROOT/.dev/web-browser-qualification.lock"       env GRANT_WEB_BROWSER_LOCK_HELD=1 bash "$0" "$@"
  fi
fi
case "${1:-all}" in
  setup-api)
    if [[ "$(uv --version 2>/dev/null || true)" != uv\ 0.12.18* ]]; then
      python3 -m venv .dev/toolchain
      .dev/toolchain/bin/python -m pip install --disable-pip-version-check 'uv==0.12.18'
    fi
    uv sync --frozen
    ;;
  setup-node)
    if [[ "$(node --version 2>/dev/null || true)" != 'v24.21.0' ]]; then
      npm install --prefix .dev/node-runtime --no-audit --no-fund --package-lock=false 'node@24.21.0'
    fi
    test "$(node --version)" = 'v24.21.0'
    ;;
  setup-web)
    bash scripts/checks.sh setup-node
    if [[ -n "${GRANT_FOUNDATION_SOURCE:-}" ]]; then
      python3 tools/prepare_foundation.py --source "$GRANT_FOUNDATION_SOURCE"
    else
      python3 tools/prepare_foundation.py
    fi
    npm --prefix web ci --no-audit --no-fund
    ;;
  setup) bash scripts/checks.sh setup-api; bash scripts/checks.sh setup-web ;;
  api) uv run --frozen pytest ;;
  renderer)
    npm --prefix mail-renderer ci --ignore-scripts --no-audit --no-fund
    node --max-old-space-size=256 mail-renderer/build.mjs --check
    ;;
  web-public) python3 tools/public_web_tests.py ;;
  web) python3 tools/verify_foundation.py; npm --prefix web test; npm --prefix web run check ;;
  static) python3 tools/verify_foundation.py --metadata-only; uv run --frozen ruff check deploy grant tests tools/prepare_foundation.py tools/verify_foundation.py tools/public_web_tests.py tools/build_candidate.py tools/verify_candidate.py; git diff --check ;;
  browser)
    # A pre-existing user-local runtime can be selected on minimal Linux hosts.
    if [[ -n "${GRANT_BROWSER_LIBRARY_PATH:-}" ]]; then
      export LD_LIBRARY_PATH="$GRANT_BROWSER_LIBRARY_PATH${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    fi
    # Each disposable Playwright webServer uses an independent ephemeral
    # database. Reusing one server for every authenticated scenario exceeds
    # the real 15-per-user/300s login limit near the end of this suite.
    # Preserve that security limit: partition the complete discovered test
    # list into bounded, separately started fixture servers. Every test
    # must still PASS; never retry a failing scenario as a qualification.
    mkdir -p "$ROOT/.dev"
    batch_dir="$(mktemp -d "$ROOT/.dev/grant-browser-batches-XXXXXX")"
    trap 'rm -rf -- "$batch_dir"' EXIT
    GRANT_BROWSER_DISCOVERY=1 npm --prefix web run test:browser -- --list > "$batch_dir/collected.txt"
    sed -n '/^  .* › /s/^  //p' "$batch_dir/collected.txt" > "$batch_dir/all-tests.txt"
    expected="$(sed -n 's/^Total: \([0-9][0-9]*\) tests* in .*/\1/p' "$batch_dir/collected.txt" | tail -1)"
    discovered="$(wc -l < "$batch_dir/all-tests.txt" | tr -d ' ')"
    if [[ -z "$expected" || "$expected" -eq 0 || "$discovered" -ne "$expected" ]]; then
      printf 'BROWSER_DISCOVERY_INVALID expected=%s actual=%s\n' "$expected" "$discovered" >&2
      exit 2
    fi
    # Four scenarios per fixture keeps login/state accumulation well under
    # the enforced per-user window and bounds disposable server lifetime.
    # All URLs and credentials stay in the local disposable browser fixture;
    # never modify live auth limits.
    # The real MFA browser case enrolls the disposable admin; follow-up
    # password-only admin sessions on that same fixture must not inherit it.
    # Reuse the already-contracted isolated MFA selector, not auth/rate-limit
    # bypasses. Reconcile every discovered test exactly once before execution.
    python3 - "$batch_dir" <<'PYBATCH'
from collections import Counter
from pathlib import Path
import sys
from tools.run_browser_e2e_shards import MFA_LIFECYCLE_TEST

root = Path(sys.argv[1])
collected = (root / "all-tests.txt").read_text().splitlines()
mfa = [line for line in collected if MFA_LIFECYCLE_TEST in line]
if len(mfa) != 1:
    raise SystemExit(f"BROWSER_MFA_SELECTOR_INVALID expected=1 actual={len(mfa)}")
regular = [line for line in collected if MFA_LIFECYCLE_TEST not in line]
groups = [regular[i:i+4] for i in range(0, len(regular), 4)]
groups.append(mfa)
if len(groups) > 99 or Counter(line for group in groups for line in group) != Counter(collected):
    raise SystemExit("BROWSER_PARTITION_INCOMPLETE_OR_DUPLICATE")
for i, group in enumerate(groups):
    (root / f"batch-{i:02d}").write_text("\n".join(group) + "\n")
print(f"BROWSER_MFA_ISOLATION=1/{len(collected)} batches={len(groups)}")
PYBATCH
    evidence_dir="$(mktemp -d "$ROOT/.dev/grant-browser-evidence-XXXXXX")"
    verified=0
    batches=0
    for test_list in "$batch_dir"/batch-[0-9][0-9]; do
      batch_count="$(wc -l < "$test_list" | tr -d ' ')"
      printf 'BROWSER_BATCH_START=%s tests=%s isolated_backend=YES\n' "$batches" "$batch_count"
      batch_port="$(python3 - <<'PYPORT'
import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()
PYPORT
)"
      batch_fixture="$batch_dir/fixture-$batches.json"
      batch_output="$batch_dir/results-$batches"
      printf 'BROWSER_BATCH_PORT=%s fixture=isolated output=isolated\n' "$batch_port"
      GRANT_E2E_PORT="$batch_port" GRANT_E2E_FIXTURE_PATH="$batch_fixture" \
        GRANT_E2E_OUTPUT_DIR="$batch_output" \
        npm --prefix web run test:browser -- --test-list "$test_list"
      # The Playwright JSON report is overwritten by the next standalone
      # run. Retain every batch's actual evidence rather than claiming the
      # final batch's JSON qualifies the entire browser suite.
      python3 - "$batch_output/browser-results.json" "$batch_count" <<'PYREPORT'
import json
import sys
from pathlib import Path
report = json.loads(Path(sys.argv[1]).read_text())
stats = report.get("stats") or {}
expected = int(sys.argv[2])
assert stats.get("expected") == expected, (stats, expected)
assert stats.get("unexpected") == 0 and stats.get("skipped") == 0
assert stats.get("flaky") == 0 and not report.get("errors")
print(f"BROWSER_BATCH_VERIFIED={expected}/{expected}")
PYREPORT
      cp "$batch_output/browser-results.json" "$evidence_dir/batch-$batches.json"
      verified=$((verified + batch_count))
      batches=$((batches + 1))
    done
    test "$verified" -eq "$expected"
    printf 'BROWSER_NATIVE_FULL_PASS=%s/%s batches=%s evidence=%s\n' "$verified" "$expected" "$batches" "$evidence_dir"
    ;;
  all) bash scripts/checks.sh static; bash scripts/checks.sh api; bash scripts/checks.sh web; bash scripts/checks.sh browser ;;
  *) printf 'Usage: bash scripts/checks.sh setup|setup-api|setup-node|setup-web|api|web|web-public|renderer|static|browser|all\n' >&2; exit 2 ;;
esac
