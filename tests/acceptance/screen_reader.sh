#!/usr/bin/env bash
# What a blind person hears in Grant: the Orca screen reader, Chrome and the keyboard only.
#   tests/acceptance/screen_reader.sh OUTPUT.json
# Runs on the files of this checkout or unpacked package, including the built web/dist, with the
# disposable browser fixture. Needs orca, speech-dispatcher, pulseaudio, at-spi2-core, xvfb,
# openbox, xdotool and Google Chrome, and playwright-core in $PLAYWRIGHT_MODULES (node_modules).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
output="$(realpath -m "$1")"
orca=("${ORCA_PYTHON:-/usr/bin/python3}" "$(command -v orca)")
work="$(mktemp -d)"; chmod 700 "$work"
started=()
finish() {
  kill "${started[@]}" 2>/dev/null || true; sleep 2
  kill -9 "${started[@]}" 2>/dev/null || true; rm -rf "$work"
}
trap finish EXIT
port="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
(cd "$ROOT" && GRANT_E2E_FIXTURE_PATH="$work/fixture.json" GRANT_E2E_PORT="$port" PYTHONPATH=. \
  exec "${GRANT_PYTHON:-.venv/bin/python}" tests/browser_server.py) & started+=($!)

export HOME="$work" XDG_RUNTIME_DIR="$work/run" DISPLAY=":$((20000 + $$ % 10000))"
export GTK_MODULES=gail:atk-bridge GNOME_ACCESSIBILITY=1 NO_AT_BRIDGE=0
mkdir -m 700 "$XDG_RUNTIME_DIR"
eval "$(dbus-launch --sh-syntax)"; started+=("$DBUS_SESSION_BUS_PID")
quietly() { "$@" > /dev/null 2>&1 & started+=($!); }
quietly Xvfb "$DISPLAY" -screen 0 1366x900x24; sleep 1
quietly openbox
quietly /usr/libexec/at-spi-bus-launcher --launch-immediately; sleep 1
gsettings set org.gnome.desktop.interface toolkit-accessibility true 2>/dev/null || true
# Orca speaks into a sound device that nobody hears; its log says what was spoken.
quietly pulseaudio --exit-idle-time=-1 -n -L 'module-null-sink sink_name=n' -L module-native-protocol-unix; sleep 1
quietly speech-dispatcher -s -t 0
quietly "${orca[@]}" --replace --disable=braille --disable=braille-monitor \
  --debug-file="$work/orca.log"; sleep 6
timeout 60 sh -c 'until [ -s "$0" ]; do sleep 1; done' "$work/fixture.json"
READER="$("${orca[@]}" --version 2>/dev/null | tail -n 1)" \
  node "$ROOT/tests/acceptance/screen_reader.mjs" "$work/fixture.json" "$work/orca.log" "$ROOT" "$output"
