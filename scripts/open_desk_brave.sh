#!/usr/bin/env bash
set -euo pipefail
OC="$(cd "$(dirname "$0")/.." && pwd)"
cd "$OC"
PORT="${1:-8510}"
URL="http://127.0.0.1:${PORT}/"
PY="$OC/.venv/bin/python"

is_up() {
  "$PY" -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('$URL',timeout=1.5).status==200 else 1)" 2>/dev/null
}

if ! is_up; then
  STUB="$(mktemp -d)"
  printf '#!/bin/sh
exit 0
' > "$STUB/xdg-open"
  chmod +x "$STUB/xdg-open"
  PATH="$STUB:$PATH" nohup "$OC/scripts/desk_launch.sh" "$PORT" >/dev/null 2>&1 &
  for _ in $(seq 1 40); do sleep 1; is_up && break; done
  rm -rf "$STUB"
fi

for b in "$(command -v brave-browser 2>/dev/null || true)" "$(command -v brave 2>/dev/null || true)" /usr/bin/brave-browser /snap/bin/brave /opt/brave.com/brave/brave-browser; do
  if [ -n "$b" ] && [ -x "$b" ]; then
    nohup "$b" "$URL" >/dev/null 2>&1 &
    exit 0
  fi
done
nohup xdg-open "$URL" >/dev/null 2>&1 &
