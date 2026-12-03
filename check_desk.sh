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
    armed = t.get("live_armed", t.get("desk_live_armed", s.get("live_armed")))
    spot = t.get("spot") or t.get("nifty_spot") or s.get("spot")
    age = t.get("spot_age_s", t.get("spot_age", s.get("spot_age_s")))
    tok = t.get("token_status") or t.get("dhan_token_status") or ("OK" if spot else "CHECK TOKEN")
    board = t.get("desk8600_board") or s.get("desk8600_board") or t.get("selected_settings", {}).get("desk8600_board") or {}
    strats = [k for k in ("ema8_prototype", "ema8_prototype_1hr", "flagship", "reversal")
              if (s.get(k, {}) or t.get("selected_settings", {}).get(k, {})).get("enabled")]
    print(f"  Desk Live Armed     : {armed}")
    print(f"  NIFTY Spot / Age    : {spot} (age: {age}s)")
    print(f"  Dhan Token Status   : {tok}")
    print(f"  Active Strategies   : {', '.join(strats) if strats else 'check UI'}")
    print(f"  8600 Board Bridge   : {json.dumps(board) if board else 'idle / awaiting 8600 ticks'}")
else:
    print("  8510 /api/telemetry : unreachable (start with ./restart_8510.sh)")

print("\n=== 3. RECENT 8600 -> 8510 SIGNAL LOGS ===")
for logf in ("data/logs/desk_8510.log", "data/logs/desk_8600.log"):
    if os.path.exists(logf):
        lines = subprocess.check_output(["tail", "-n", "120", logf], text=True).splitlines()
        hits = [l for l in lines if any(k in l.lower() for k in ("8600", "board", "signal", "ingest", "webhook", "live_cross"))]
        print(f"  {logf}: {len(hits)} signal/cross events in last 120 lines")
        if hits:
            print(f"    latest -> {hits[-1][:115]}")
    else:
        print(f"  {logf}: log file not created yet")
PYEOF
