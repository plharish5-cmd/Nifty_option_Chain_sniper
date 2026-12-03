#!/usr/bin/env bash
# One-command restart for the Algo Terminal (8510) — does not touch Paper Desk ports.
set -euo pipefail
OC="$(cd "$(dirname "$0")" && pwd)"
cd "$OC" || exit 1

pkill -f "engine_8510_live.py" 2>/dev/null || true
deadline=$((SECONDS + 3))
while [ "$SECONDS" -lt "$deadline" ]; do
  if ! ss -tlnp 2>/dev/null | grep -q ':8510 '; then
    break
  fi
  sleep 0.1
done

"$OC/scripts/desk_launch.sh" 8510
echo "--- Port 8510 listeners ---"
ss -tlnp 2>/dev/null | grep 8510 || true
echo "Open: http://127.0.0.1:8510"