#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

.venv/bin/python - << 'PYEOF'
import json, os, subprocess, urllib.request

def fetch(port, path="/"):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=1.5) as r:
            return r.status, r.read().decode("utf-8", "ignore")
    except Exception as e:
        return None, str(e)

print("=== 1. DESK PORTS (8510 & 8600) ===")
for label, port in [("8510 Algo Terminal", 8510), ("8600 ICT/SMC Desk", 8600)]:
    st, _ = fetch(port, "/")
    print(f"  {label:20s}: {'RUNNING (HTTP 200)' if st == 200 else 'DOWN / NOT LISTENING'}")

print("\n=== 2. 8510 TELEMETRY & 8600 SIGNAL BRIDGE ===")
st_t, body_t = fetch(8510, "/api/telemetry")
st_s, body_s = fetch(8510, "/api/scanner")
if st_t == 200:
    t = json.loads(body_t)
    s = json.loads(body_s) if st_s == 200 else {}
    armed = next((v for v in (
        t.get("live_armed"), t.get("desk_live_armed"), t.get("real_money_armed"),
        s.get("live_armed"), s.get("desk_live_armed"), s.get("real_money_armed"),
        t.get("selected_settings", {}).get("live_armed")
    ) if v is not None), False)
    spot_obj = t.get("spot") or s.get("spot") or {}
    price = spot_obj.get("price") if isinstance(spot_obj, dict) else spot_obj
    st_lbl = spot_obj.get("status", "OK") if isinstance(spot_obj, dict) else "OK"
    ts_ist = spot_obj.get("time_ist", "") if isinstance(spot_obj, dict) else ""
    board = t.get("desk8600_board") or s.get("desk8600_board") or {}
    srcs = board.get("sources", [])
    live_srcs = sum(1 for x in srcs if x.get("feed_state") not in (None, "WAITING_FOR_SYNC"))
    print(f"  Desk Live Armed     : {armed}")
    print(f"  NIFTY Spot          : {price} ({st_lbl} {ts_ist})".strip())
    print(f"  8600 Signal Bridge  : enabled={board.get('enabled')} | as_of={board.get('as_of')} | synced_sources={live_srcs}/{len(srcs)} | filters_on={board.get('filters_on', 0)} | apply_to={board.get('apply_to', [])}")
else:
    print("  8510 /api/telemetry : unreachable (start with ./restart_8510.sh)")

print("\n=== 3. RECENT 8600 -> 8510 SIGNAL LOGS ===")
for logf in ("data/logs/desk_8510.log", "data/logs/desk_8600.log"):
    if os.path.exists(logf):
        lines = subprocess.check_output(["tail", "-n", "120", logf], text=True).splitlines()
        hits = [l for l in lines if any(k in l.lower() for k in ("8600", "board", "signal", "ingest", "webhook", "live_cross"))]
        print(f"  {logf}: {len(hits)} signal/cross events in last 120 lines" + (f" | latest -> {hits[-1][:95]}" if hits else ""))
PYEOF
