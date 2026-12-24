#!/usr/bin/env bash
# One complete acceptance run of an installed package. Usage, as root on a test host:
#   tests/acceptance/run.sh ARCHIVE HEAD SHA256 NEW_WORK_DIRECTORY CHECKOUT_USER [EARLIER_RUN_DIRECTORY]
# GRANT_SCREEN_READER may name the result of screen_reader.sh for the same package.
# It creates the datarelay-grant service and account; remove them afterwards as
# described in docs/INSTALL_GUIDE.md. The checkout supplies only the test tools.
set -euo pipefail
export PATH="$PATH:/usr/sbin:/sbin" PYTHONDONTWRITEBYTECODE=1
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
archive=$1 head=$2 sha256=$3 work=$4 user=$5 earlier=${6:-}
tools="$ROOT/.venv/bin/python"
mkdir -m 0755 "$work"
status=0
"$tools" "$ROOT/tests/acceptance/core.py" --archive "$archive" --head "$head" --sha256 "$sha256" \
  --service systemd --work "$work/site" --output "$work/core.json" > "$work/core.log" 2>&1 || status=1
tail -n 1 "$work/core.log"
installed="$work/site/opt/current"
install -d -o "$user" "$work/load" "$work/browser"
runuser -u "$user" -- env PYTHONPATH="$installed" "$installed/.venv/bin/python" \
  "$installed/tests/performance/load_profile.py" --people 9 --per-person 6 --soak 60 \
  --output "$work/load/load.json" > "$work/load/load.log" 2>&1 || status=1
tail -n 1 "$work/load/load.log" | cut -c1-300
runuser -u "$user" -- env GRANT_E2E_INSTALLED="$(readlink -f "$installed")" \
  bash "$ROOT/scripts/checks.sh" browser > "$work/browser/browser.log" 2>&1 || status=1
evidence="$(sed -n 's/^BROWSER_NATIVE_FULL_PASS=.* evidence=//p' "$work/browser/browser.log")"
tail -n 1 "$work/browser/browser.log" | cut -c1-300
[ -n "$evidence" ] || { echo "ACCEPTANCE_INCOMPLETE: browser scenarios did not all pass"; exit 1; }
"$tools" "$ROOT/tests/acceptance/ledger.py" --core "$work/core.json" --load "$work/load/load.json" \
  --browser "$evidence" ${earlier:+--previous "$earlier/core.json"} \
  ${GRANT_SCREEN_READER:+--screen-reader "$GRANT_SCREEN_READER" --manifest "$installed/BUILD-MANIFEST.json"} --output "$work/ledger.tsv" \
  --reconciliation "$work/reconciliation.tsv" || status=1
exit $status
