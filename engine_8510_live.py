#!/usr/bin/env python3
"""
engine_8510_live.py — NIFTY Quant Terminal Port 8510 Live Server.

Endpoints:
  - GET/HEAD /                 : Serves Algorithmic_Trading_Workspace_8510.html (no-store)
  - GET  /api/health           : Daemon status
  - GET  /api/telemetry        : Live 1-second tick telemetry & trend confluence
  - GET  /api/funds            : Live Dhan funds + Paper wallet
  - POST /api/funds/paper/update: Add / Decrease / Reset Paper funds
  - POST /api/mode             : Explicit real-money opt-in; paper permanently ON
  - POST /api/kill             : Emergency Kill Switch
  - POST /api/kill/reset       : Disarm Kill Switch
  - POST /api/engine/restart   : Stop this process and relaunch engine (desk reload)
  - POST /api/chaser/config    : Configure aggressive limit chaser
  - POST /api/order/submit     : Aggressive Limit Chaser order submission
  - POST /api/position/modify  : In-flight SL trail, target widen, or square off
  - GET  /api/orders           : Institutional Orders Book
  - GET  /api/positions        : Real-time fluctuating Positions
  - GET  /api/replay/dates     : Available historical replay dates
  - POST /api/replay/run       : Run historical simulation replay
  - POST /api/replay/ema8_prototype_spot : 15m EMA8 prototype NIFTY spot-only replay
  - GET  /api/dhan_oi/matrix : DhanOI PE-CE confluence snapshot
"""
import asyncio
from datetime import datetime
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo
import json
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse

# Path resolution
ROOT_DIR = Path(__file__).resolve().parent
ROOT = ROOT_DIR
sys.path.insert(0, str(ROOT_DIR))

from analyst.terminal8510_backend import QuantTerminalBackend, load_env_safe

load_env_safe()

from analyst.engine_exit_log_8510 import install_engine_exit_logging

ENGINE_EXIT_LOG = install_engine_exit_logging(label="8510")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] 8510_engine: %(message)s"
)
log = logging.getLogger("8510_engine")

app = FastAPI(title="NIFTY Quant Terminal — Port 8510", version="8.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:8510",
        "http://127.0.0.1:8510",
        "http://localhost:8500",
        "http://127.0.0.1:8500",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

backend = QuantTerminalBackend()
_ema_matrix_lock = asyncio.Lock()
from algo_execution_engine.server import router as algo_execution_router
app.include_router(algo_execution_router)


# STOCKMOJO_RESEARCH_V199_BEGIN: no broker, downloader or model startup
# Resilience (v2.0.48): this is an OPTIONAL research/workspace router. If its
# module is missing from the working tree (e.g. an untracked file not restored
# after a pull/stash), a missing optional router must NEVER crash-loop the live
# trading engine — it only cost a 9-min outage on 2026-11-20 (13:22-13:31).
try:
    from analyst.stockmojo_workspace_8510 import router_for
    app.include_router(router_for(ROOT_DIR))
except Exception as _stockmojo_exc:  # pragma: no cover - optional router
    log.warning(
        "Optional stockmojo research router unavailable (%s) — live engine "
        "continues without it.", _stockmojo_exc,
    )
# STOCKMOJO_RESEARCH_V199_END



@app.on_event("startup")
async def startup_event():
    log.info("⚡ NIFTY Quant Terminal 8510 Engine starting up...")
    backend.inst_mgr.ensure_loaded()
    backend.start_recording()
    async def institutional_worker():
        while True:
            try:
                if getattr(backend,'institutional_telemetry_bridge',None) is None:
                    from analyst.institutional_qwen_bridge_8510 import InstitutionalTelemetryBridge
                    backend.institutional_telemetry_bridge=await asyncio.to_thread(InstitutionalTelemetryBridge,backend.ledger_db,backend.market_db)
                if getattr(backend,'institutional_file_collector',None) is None:
                    from analyst.institutional_file_collector_8510 import InstitutionalFileCollector
                    backend.institutional_file_collector=await asyncio.to_thread(InstitutionalFileCollector,backend.ledger_db,
                        os.environ.get('INSTITUTIONAL_DROP_FOLDER'),os.environ.get('INSTITUTIONAL_DOWNLOADS_FOLDER'),backend.institutional_telemetry_bridge)
                await asyncio.to_thread(backend.institutional_file_collector.collect_once)
                await asyncio.to_thread(backend.institutional_telemetry_bridge.watch_once)
            except asyncio.CancelledError:
                break
            except Exception:
                log.warning('Optional institutional file worker unavailable')
            await asyncio.sleep(5)
    app.state.institutional_task=asyncio.create_task(institutional_worker())

    from analyst.ict_smc_signals_8510 import SignalBridge
    app.state.ict_smc_bridge = SignalBridge(backend.cfg['ict_smc_desk_signals'],
        backend.ledger_db.parent / 'ict_smc_signals.sqlite3')
    backend.desk8600_bridge = app.state.ict_smc_bridge   # read-only: the 8600 board reads its last result
    async def ict_signal_poller():
        while True:
            try:
                await asyncio.to_thread(app.state.ict_smc_bridge.evaluate)
                try:
                    await asyncio.to_thread(backend.record_desk8600_matrix_if_live)
                except Exception:
                    pass
            except asyncio.CancelledError:
                break
            except Exception:
                log.exception('ICT SMC Desk Signals evaluation unavailable')
            ics = backend.cfg.get('ict_smc_desk_signals') or {}
            try:
                from analyst.feed_freshness_8510 import load_feed_cfg

                interval = float(load_feed_cfg(backend.cfg).get('fast_feed_seconds', ics.get('fast_feed_seconds', ics.get('cache_seconds', 10))))
            except Exception:
                interval = float(ics.get('fast_feed_seconds', ics.get('cache_seconds', 20)))
            await asyncio.sleep(interval)
    app.state.ict_smc_task = asyncio.create_task(ict_signal_poller())
    try:
        await backend.get_live_telemetry()
        log.info("✔ Initial market telemetry loaded successfully.")
    except Exception as e:
        log.error("Telemetry startup error: %s", e)

    # Dhan connection auto-load & 10-second timeout check
    if backend.broker.is_configured():
        log.info("Auto-loaded saved Dhan API — No need to re-enter.")
        try:
            conn_res = await asyncio.wait_for(backend.test_dhan_connection(), timeout=10.0)
            if conn_res.get("ok"):
                log.info("✔ Dhan connection verified on startup: %s", conn_res.get("message"))
            else:
                log.warning("⚠ Dhan connection test on startup returned: %s", conn_res.get("message"))
        except asyncio.TimeoutError:
            log.warning("❌ Dhan connection check timed out after 10s on startup")
        except Exception as e:
            log.warning("⚠ Dhan connection check exception on startup: %s", e)

    try:
        recovered = await backend.recover_paper_exit_pending_positions()
        if recovered:
            log.info("Startup: finalized %d stuck PAPER EXIT_PENDING row(s)", recovered)
    except Exception as exc:
        log.warning("Startup paper EXIT_PENDING recovery failed: %s", exc)

    try:
        from analyst.dhan_token_manager_8510 import ensure_dhan_token_healthy, dhan_token_health_worker

        tok_res = await ensure_dhan_token_healthy(backend)
        if tok_res.get("action") not in ("none", "profile_ok", "not_configured"):
            log.info("Dhan token startup health: %s", tok_res)
        app.state.dhan_token_task = asyncio.create_task(dhan_token_health_worker(backend))
    except Exception as exc:
        log.warning("Dhan token health worker not started: %s", exc)

    app.state.telemetry_refresh_task = asyncio.create_task(backend.start_telemetry_refresh_worker())
    app.state.ema_live_cross_task = asyncio.create_task(backend.start_ema_live_cross_worker())
    app.state.spot_keepalive_task = asyncio.create_task(backend.start_spot_keepalive_worker())
    app.state.option_warmth_task = asyncio.create_task(backend.start_option_warmth_worker())
    app.state.ema8_proto_task = asyncio.create_task(backend.start_ema8_prototype_intrabar_worker())
    app.state.ema8_proto1hr_task = asyncio.create_task(backend.start_ema8_prototype_1hr_intrabar_worker())
    app.state.mj_dynamic_task = asyncio.create_task(backend.start_mj_dynamic_intrabar_worker())
    backend.scanner_task = asyncio.create_task(backend.start_strategy_scanner_loop())
    log.info("✔ 4-Strategy Live Scanner daemon launched.")
    log.info(
        "✔ Server-side continuity: telemetry, spot keepalive, option warmth, EMA workers, 8600 bridge poll, "
        "Dhan OI, and strategy scanner run without any browser tab."
    )

    async def oi_poller():
        while True:
            try:
                await asyncio.to_thread(backend.dhan_oi.get_dhan_oi_bias)
            except asyncio.CancelledError:
                break
            except Exception:
                log.exception('Dhan OI poll failed; confluence OI vote unavailable')
            await asyncio.sleep(backend.cfg['dhan_oi']['poll_seconds'])
    app.state.dhan_oi_task = asyncio.create_task(oi_poller())

    def should_run_post_market_ingest(now_hhmm, schedule_ist, today_s,
                                      done_for_day, last_attempt_ts,
                                      retry_seconds, now_ts):
        """Pure guard for the post-market ingest. Extracted so it is testable.

        A closure inside an infinite loop is exactly where the 505-ingests-per-
        evening bug lived unnoticed, so the decision is a function with tests
        rather than an inline condition.
        """
        if now_hhmm < schedule_ist:
            return False
        if done_for_day == today_s:
            return False
        if last_attempt_ts and (now_ts - last_attempt_ts) < retry_seconds:
            return False
        return True

    app.state.should_run_post_market_ingest = should_run_post_market_ingest

    async def auto_ingest_background_scheduler():
        """Post-market ingest, ONCE per day, with a bounded retry on failure.

        The previous version fired whenever the clock read >= schedule_ist, a
        condition that stays true until midnight. daily_ingest()'s own early
        return is guarded by `date_str < today`, which is False for today, so
        nothing stopped it: that was a full ingest every 60 seconds from 15:35
        to 23:59 — roughly 505 per evening, each pulling Dhan and rewriting
        analyst/replay_data/<today>.json. The archive subprocesses were safe
        (run_post_market_archivers is idempotent via the post_market_archives
        table) but the Dhan pulls around them were not, which is a plausible
        contributor to the 429 rate-limit stalls.

        Now: at most one successful ingest per calendar day, and on failure a
        retry no sooner than retry_seconds, so a broken feed cannot turn into a
        tight loop against the broker.
        """
        done_for_day = None          # date string of the last SUCCESSFUL ingest
        last_attempt_ts = 0.0
        while True:
            try:
                await asyncio.sleep(60)
                now_ist = datetime.now(ZoneInfo("Asia/Kolkata"))
                today_s = now_ist.strftime("%Y-%m-%d")
                arch_cfg = backend.cfg['post_market_archivers']
                retry_after = float(arch_cfg.get('retry_seconds', 300))
                if not should_run_post_market_ingest(
                        now_ist.strftime('%H:%M'), arch_cfg['schedule_ist'],
                        today_s, done_for_day, last_attempt_ts,
                        retry_after, time.time()):
                    continue
                last_attempt_ts = time.time()
                res = await asyncio.to_thread(backend.daily_ingest, today_s)
                if isinstance(res, dict) and res.get('eod_summary'):
                    done_for_day = today_s
                    log.info("✔ Post-market ingest complete for %s; no further "
                             "ingest will run today.", today_s)
                else:
                    log.warning("Post-market ingest for %s did not complete; "
                                "retrying in %.0fs.", today_s, retry_after)
            except asyncio.CancelledError:
                break
            except Exception as ex:
                log.error("Auto ingest scheduler error: %s", ex)

    app.state.archive_task = asyncio.create_task(auto_ingest_background_scheduler())
    log.info("✔ Auto-Ingest post-market scheduler daemon launched.")


@app.get("/")
@app.head("/")
async def serve_workspace_html():
    """Serves Algorithmic_Trading_Workspace_8510.html with absolute path resolution and no-store headers."""
    html_file = ROOT_DIR / "Algorithmic_Trading_Workspace_8510.html"
    if not html_file.exists():
        html_file = Path(__file__).resolve().parent / "Algorithmic_Trading_Workspace_8510.html"

    if not html_file.exists():
        return HTMLResponse(
            content=f"<h1>Error: Algorithmic_Trading_Workspace_8510.html not found at {html_file}</h1>",
            status_code=404
        )

    content = html_file.read_text(encoding="utf-8")
    return HTMLResponse(
        content=content,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }
    )


@app.get('/api/ict-smc-signals/research')
async def ict_smc_research_report():
    from analyst.ict_smc_research_view_8510 import render
    evidence=ROOT/'analyst/ict_smc_backtest_evidence_8510.json'
    return HTMLResponse(render(json.loads(evidence.read_text())))

@app.get('/api/ict-smc-signals')
async def ict_smc_status():
    bridge=getattr(app.state,'ict_smc_bridge',None)
    return bridge.last if bridge and bridge.last else {'name':'ICT SMC Desk Signals','status':'UNAVAILABLE','rows':[], 'use_for_algo_trades':False}

@app.post('/api/ict-smc-signals/config')
async def ict_smc_settings(req: Request):
    data=await req.json()
    if data.get('use_for_algo_trades') is not False:
        return JSONResponse({'ok':False,'error':'Unvalidated advisory: algo use remains OFF'},status_code=409)
    backend.cfg['ict_smc_desk_signals']['use_for_algo_trades']=False
    return {'ok':True,'use_for_algo_trades':False}

@app.get("/api/feeds/health")
async def api_feeds_health():
    from analyst.feed_freshness_8510 import build_feeds_health

    return JSONResponse(content=await asyncio.to_thread(build_feeds_health, backend))


@app.get("/api/heartbeat")
async def api_heartbeat():
    """O(1) liveness probe for desk stale alarm — must never touch DB or EMA math."""
    return JSONResponse(content={"ok": True, "ts": int(time.time()), "port": 8510})


@app.get("/api/scanner/writer-bias-gate")
async def api_writer_bias_gate_get():
    """Current modes of the DELTA-WEIGHTED writer-bias gate (the one that actually blocks),
    per lane x signal, for the screen toggle + comparison panel."""
    from analyst.desk8600_lane_gating_8510 import load_desk8600_lane_gating, TRACK2_SIGNALS, LANES
    modes = load_desk8600_lane_gating(getattr(backend, "scanner_cfg", {}) or {})
    return JSONResponse(content={"ok": True, "label": "Delta-weighted (writer bias)",
        "lanes": list(LANES),
        "signals": [{"key": k, "name": n} for k, _, n in TRACK2_SIGNALS],
        "modes": modes,
        "note": "Delta-weighted, price-confirmed OI gate. Controls real + paper. STALE never blocks."})


@app.post("/api/scanner/writer-bias-gate")
async def api_writer_bias_gate_post(req: Request):
    """Set the delta-weighted gate mode (BLOCK/LOG_ONLY). Body: {all_mode} | {lane,signal,mode} | {modes}."""
    from analyst.desk8600_lane_gating_8510 import (
        set_lane_gating_mode, set_all_lane_gating_mode, write_lane_gating_modes)
    try:
        body = await req.json()
    except Exception:
        body = {}
    if body.get("all_mode"):
        modes = set_all_lane_gating_mode(body["all_mode"])
    elif isinstance(body.get("modes"), dict):
        modes = write_lane_gating_modes(body["modes"])
    else:
        modes = set_lane_gating_mode(body.get("lane"), body.get("signal"), body.get("mode"))
    # apply at runtime so the toggle takes effect without a restart
    try:
        backend.scanner_cfg["desk8600_lane_gating"] = modes
        # Clear the nested writer_bias override that used to silently win over the
        # toggle (a LOG_ONLY toggle could otherwise stay BLOCK in effect).
        wb = backend.scanner_cfg.get("writer_bias")
        if isinstance(wb, dict) and "desk8600_lane_gating" in wb:
            wb.pop("desk8600_lane_gating", None)
    except Exception:
        pass
    # Verify the EFFECTIVE mode equals what we set; if the overlay still wins, say so.
    try:
        from analyst.desk8600_lane_gating_8510 import load_desk8600_lane_gating
        effective = load_desk8600_lane_gating(getattr(backend, "scanner_cfg", {}) or {})
        if effective != modes:
            return JSONResponse(status_code=409, content={"ok": False,
                "error": "Effective modes do not match the toggle; a config override is winning.",
                "requested": modes, "effective": effective})
        modes = effective
    except Exception:
        pass
    return JSONResponse(content={"ok": True, "modes": modes})


@app.get("/api/audit/decisions")
async def api_trade_decision_audit(day: str = "", lane: str = "", limit: int = 2000):
    """Complete prototype decision trace (SQLite trade_decision_audit) for CSV export."""
    from analyst.trade_decision_audit_8510 import read_trade_decisions_with_status

    rows, err = read_trade_decisions_with_status(backend.ledger_db, day or None, lane or None, limit)
    if err:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": err, "rows": [], "note": "trade_decision_audit read failed"},
        )
    return JSONResponse(
        content={
            "ok": True,
            "rows": rows,
            "note": "Persistent trade_decision_audit — survives restarts.",
        }
    )


@app.get("/api/scanner/decision-audit")
async def api_decision_audit(day: str = "", lane: str = "", limit: int = 100):
    """v254: why each lane (Prototype / Reversal / 1H Flagship) took or skipped a
    trade — recorded decisions only. Missing past diagnostics are not invented."""
    from analyst.decision_audit_8510 import read_with_status

    rows, err = read_with_status(backend.ledger_db, day or None, lane or None, limit)
    if err:
        return JSONResponse(
            status_code=503,
            content={
                "ok": False,
                "error": err,
                "rows": [],
                "note": "strategy_decision_audit read failed",
            },
        )
    return JSONResponse(content={"ok": True, "rows": rows,
        "note": "Recorded decisions only. Log-only OI is not a blocker. An accepted order response is not proof of a real broker fill."})


@app.get("/api/health")
async def api_health():
    m_status = backend.is_nse_market_open()
    payload = {
        "status": "ONLINE",
        "port": 8510,
        "dhan_connected": backend.broker.is_configured(),
        "execution_mode": backend.execution_mode,
        "paper_enabled": True,
        "real_money_enabled": backend.execution_mode == "BOTH",
        "real_money_available": backend.cfg.get("execution_safety_v194", {}).get("live_validation_status") == "APPROVED",
        "directional_bias": backend.directional_bias,
        "algo_only_execution": backend.algo_only_execution,
        "kill_switch_active": backend.kill_switch_active,
        "market": m_status,
        "allow_off_hours_paper_testing": backend.allow_off_hours_paper_testing,
    }
    try:
        from analyst.dhan_ipv4_guard_8510 import ip_guard_payload

        payload.update(ip_guard_payload(backend))
    except Exception:
        pass
    return JSONResponse(content=payload)


@app.get("/api/market/status")
async def api_market_status():
    return JSONResponse(content=backend.is_nse_market_open())


@app.post("/api/settings/testing_override")
async def api_settings_testing_override(req: Request):
    body = await req.json()
    enabled = bool(body.get("allow_off_hours_paper_testing", False))
    res = backend.set_off_hours_paper_testing(enabled)
    return JSONResponse(content=res)


@app.get("/api/bias")
@app.get("/api/directional_bias")
async def api_get_bias():
    return JSONResponse(content={
        "ok": True,
        "directional_bias": backend.directional_bias,
    })


@app.post("/api/bias")
@app.post("/api/directional_bias")
async def api_set_bias(req: Request):
    body = await req.json()
    bias = str(body.get("directional_bias") or body.get("bias", "")).upper()
    if bias in ("LONG_ONLY", "SHORT_ONLY", "BOTH"):
        res = backend.set_directional_bias(bias)
        return JSONResponse(content=res)
    return JSONResponse(
        content={"ok": False, "error": f"Invalid bias: {bias}. Must be LONG_ONLY, SHORT_ONLY, or BOTH."},
        status_code=400
    )
















def institutional_service():
    from fastapi import HTTPException
    bridge=getattr(backend,'institutional_telemetry_bridge',None)
    if bridge is None:raise HTTPException(status_code=503,detail='Telemetry worker not started')
    return bridge

@app.get('/api/institutional_telemetry/live')
async def institutional_live():
    collector=getattr(backend,'institutional_file_collector',None)
    return {**backend.get_institutional_telemetry_cached(),'collector':collector.status() if collector else {'source_mode':'LOCAL_EXPORT_FILES_ONLY','automatic_website_download':False,'status':'NOT_STARTED'}}

@app.get('/api/institutional_telemetry/collector_status')
async def institutional_collector_status():
    collector=getattr(backend,'institutional_file_collector',None)
    return collector.status() if collector else {'status':'NOT_STARTED','automatic_website_download':False}

@app.get('/api/institutional_telemetry/qwen_status')
async def institutional_qwen_status():
    return institutional_service().qwen_status()

@app.post('/api/institutional_telemetry/ingest_file')
async def institutional_ingest_file(req: Request):
    from fastapi import HTTPException
    if req.client is None or req.client.host not in ('127.0.0.1','::1','testclient'):
        raise HTTPException(status_code=403,detail='Local desk only')
    if req.headers.get('origin') not in (None,'http://localhost:8510','http://127.0.0.1:8510'):
        raise HTTPException(status_code=403,detail='Invalid origin')
    try:
        body=await req.json()
        if not isinstance(body,dict) or type(body.get('live',False)) is not bool or type(body.get('use_local',True)) is not bool:raise ValueError('Invalid ingest request')
        return await asyncio.to_thread(institutional_service().ingest_file,body['path'],body.get('live',False),body.get('reference_now'),body.get('use_local',True))
    except (OSError,ValueError,TypeError,KeyError) as exc:
        raise HTTPException(status_code=400,detail=type(exc).__name__)


@app.get("/api/telemetry")
async def api_telemetry():
    """Desk tick stream — serves cached telemetry when refresh is slow (UI polls every 1s)."""
    data = dict(await backend.get_live_telemetry_stale_ok())
    data["institutional_telemetry_live"] = backend.get_institutional_telemetry_cached()
    data["five_factor_confluence"] = backend.institutional_advisory_confluence(
        data.get("five_factor_confluence")
    )
    data["telemetry_served_from_cache"] = bool(
        backend.cached_telemetry and backend._telemetry_refresh_inflight
    )
    ep1 = (backend.strategy_status or {}).get("ema8_prototype_1hr") or {}
    data["ema8_prototype_1hr_checklist"] = getattr(backend, "_proto1hr_checklist", None) or ep1.get("trend_checklist")
    return JSONResponse(content=data)


@app.get("/api/funds")
async def api_funds():
    paper = backend.get_paper_wallet()
    live = await backend.broker.get_fundlimit()
    return JSONResponse(content={
        "paper": paper,
        "live": live,
    })


@app.post("/api/funds/paper/update")
async def api_paper_funds_update(req: Request):
    body = await req.json()
    delta = float(body.get("delta", 0.0))
    reset = bool(body.get("reset", False))
    res = backend.update_paper_wallet(delta_amount=delta, reset=reset)
    return JSONResponse(content=res)


@app.post("/api/funds/paper/reset_ledger")
async def api_paper_reset_ledger(req: Request):
    """Start P&L tracking fresh. Explicit action only — never fires on deploy.

    Open positions are preserved and their margin recomputed, so this is safe to
    run mid-session: only the realised-P&L history is cleared.
    """
    try:
        body = await req.json()
    except Exception:
        body = {}
    res = backend.reset_paper_ledger(
        clear_orders=bool(body.get("clear_orders", False)),
        clear_closed_positions=bool(body.get("clear_closed_positions", False)),
    )
    return JSONResponse(content=res)


@app.post("/api/mode")
async def api_set_mode(req: Request):
    body = await req.json()
    forbidden = {'mode','paper_enabled','paper_execution_enabled','algo_only','algo_only_execution'}
    if forbidden.intersection(body):
        return JSONResponse(status_code=400, content={'ok': False, 'error': 'Paper and algo-only are permanently ON; legacy mode switches are removed'})
    if 'real_money_enabled' in body:
        result = backend.configure_real_money(body['real_money_enabled'], body.get('confirmation',''))
        return JSONResponse(status_code=200 if result['ok'] else 403, content=result)
    if 'directional_bias' in body or 'bias' in body:
        backend.set_directional_bias(str(body.get('directional_bias') or body.get('bias')).upper())
    return {'ok': True, 'execution_mode': backend.execution_mode, 'paper_execution_enabled': True,
            'algo_only_execution': True, 'real_money_enabled': backend.execution_mode == 'BOTH'}


@app.post("/api/kill")
async def api_kill_switch():
    """Emergency Kill Switch."""
    res = await backend.trigger_emergency_kill_switch()
    return JSONResponse(content=res)


@app.post("/api/kill/reset")
async def api_reset_kill():
    """Disarms Kill Switch."""
    res = backend.reset_kill_switch()
    return JSONResponse(content=res)


@app.post("/api/engine/restart")
async def api_engine_restart(req: Request):
    """Stop this 8510 process and spawn a fresh engine after a short delay."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    if str(body.get("confirm", "")).strip().upper() != "RESTART":
        return JSONResponse(
            status_code=400,
            content={"ok": False, "error": "confirm must be RESTART"},
        )

    restart_helper = ROOT / "scripts" / "restart_8510_engine.py"
    if not restart_helper.is_file():
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": "restart helper missing"},
        )

    async def _shutdown_and_relaunch() -> None:
        try:
            backend.scanner_running = False
        except Exception as exc:
            log.warning("scanner stop before restart: %s", exc)
        try:
            task = getattr(app.state, "institutional_task", None)
            if task and not task.done():
                task.cancel()
        except Exception:
            pass
        await asyncio.sleep(0.3)
        try:
            subprocess.Popen(
                [sys.executable, str(restart_helper)],
                cwd=str(ROOT),
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as exc:
            log.error("Failed to spawn restart helper: %s", exc)
            return
        await asyncio.sleep(0.2)
        log.info("8510 engine restart requested — exiting process for relaunch")
        os._exit(0)

    asyncio.create_task(_shutdown_and_relaunch())
    return JSONResponse(
        content={
            "ok": True,
            "message": "8510 engine stopping; fresh process in ~3 seconds. Reloading desk…",
        }
    )


@app.get("/api/desk/alarm-status")
async def api_desk_alarm_status():
    """Returns current pre-open check and alarm status from data/desk_alarm.json."""
    alarm_file = ROOT / "data" / "desk_alarm.json"
    if alarm_file.exists():
        try:
            return JSONResponse(content=json.loads(alarm_file.read_text(encoding="utf-8")))
        except Exception:
            pass
    return JSONResponse(content={"status": "UNKNOWN", "message": "Pre-open alarm not yet triggered"})


@app.post("/api/desk/pre-open-check")
async def api_run_pre_open_check():
    """Runs 08:55 IST Pre-Open Health Check on demand."""
    from scripts.pre_open_alarm import run_pre_open_check
    res = run_pre_open_check()
    return JSONResponse(content=res)


@app.get("/api/candles")
async def api_candles(tf: str = "5m", days: int = 1, inst: str = "NIFTY"):
    """Heartbeat-enabled candle endpoint for chart monitoring and stale checks."""
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"http://127.0.0.1:8600/api/candles?tf={tf}&days={days}&inst={inst}")
            if resp.status_code == 200:
                return JSONResponse(content=resp.json())
    except Exception:
        pass

    spot = backend.cached_telemetry.get("spot", {}).get("price", 24000.0)
    now_ts = int(time.time())
    candle = {
        "ts": now_ts - (now_ts % 300),
        "open": spot,
        "high": spot,
        "low": spot,
        "close": spot,
        "volume": 0,
        "tf": tf,
        "source": "8510_live_telemetry",
    }
    return JSONResponse(content={"candles": [candle], "inst": inst, "tf": tf, "ok": True})


@app.post("/api/chaser/config")
async def api_chaser_config(req: Request):
    body = await req.json()
    if "aggressive_limit_buffer_pts" in body:
        backend.chasing_cfg["aggressive_limit_buffer_pts"] = float(body["aggressive_limit_buffer_pts"])
    if "auto_modify_interval_ms" in body:
        backend.chasing_cfg["auto_modify_interval_ms"] = int(body["auto_modify_interval_ms"])
    if "max_chase_retries" in body:
        backend.chasing_cfg["max_chase_retries"] = int(body["max_chase_retries"])
    if "sl_limit_buffer_pts" in body:
        backend.chasing_cfg["sl_limit_buffer_pts"] = float(body["sl_limit_buffer_pts"])
    return JSONResponse(content={"ok": True, "chasing_cfg": backend.chasing_cfg})


@app.post("/api/order/submit")
@app.post("/api/orders/place")
@app.post("/api/paper/order")
async def api_order_submit(req: Request):
    # Scanner calls the engine internally. A browser cannot impersonate it by supplying a flag.
    return JSONResponse(status_code=403, content={'ok': False, 'status': 'REJECTED',
        'algo_only_blocked': True, 'error': 'Manual trading is permanently disabled; select watchlist strikes for enabled algo setups instead'})


@app.get("/api/matrix_scalp/config")
async def api_matrix_scalp_get():
    """Matrix Scalp settings plus what has been recorded so far."""
    cfg = dict(backend.cfg.get("matrix_scalp", {}) or {})
    out = {"ok": True, "config": cfg}
    try:
        import sqlite3 as _s
        with _s.connect("file:{}?mode=ro".format(backend.ledger_db), uri=True) as c:
            c.row_factory = _s.Row
            out["open_positions"] = [dict(r) for r in c.execute(
                "SELECT * FROM positions WHERE status='OPEN' "
                "AND (strategy_id LIKE 'ribbon_scalp%' OR strategy_id LIKE 'matrix_scalp%')")]
            out["closed_count"] = c.execute(
                "SELECT COUNT(*) FROM positions WHERE status LIKE 'CLOSED%' "
                "AND (strategy_id LIKE 'ribbon_scalp%' OR strategy_id LIKE 'matrix_scalp%')"
            ).fetchone()[0]
            out["sessions_recorded"] = c.execute(
                "SELECT COUNT(DISTINCT substr(entry_time,1,10)) FROM positions "
                "WHERE strategy_id LIKE 'ribbon_scalp%' OR strategy_id LIKE 'matrix_scalp%'"
            ).fetchone()[0]
    except Exception as exc:
        out["ledger_error"] = str(exc)
    return JSONResponse(content=out)


@app.post("/api/matrix_scalp/config")
async def api_matrix_scalp_set(req: Request):
    """Enable/disable and set the spot target and stop width.

    Only these keys are writable. The evidence notes, the deltas and the tier
    filter are not settable from the browser, so the recorded study cannot be
    silently redefined mid-flight.
    """
    body = await req.json()
    cfg = dict(backend.cfg.get("matrix_scalp", {}) or {})
    allowed = {"enabled": bool, "spot_target_pts": float, "spot_stop_pts": float,
               "cooldown_minutes": int, "use_engine_micro_sl": bool,
               "last_entry_ist": str}
    applied, rejected = {}, {}
    for k, v in (body or {}).items():
        if k not in allowed:
            rejected[k] = "not settable from the UI"
            continue
        try:
            cfg[k] = allowed[k](v)
            applied[k] = cfg[k]
        except (TypeError, ValueError):
            rejected[k] = "expected {}".format(allowed[k].__name__)
    if cfg.get("spot_stop_pts", 0) <= 0 or cfg.get("spot_target_pts", 0) <= 0:
        return JSONResponse(status_code=400, content={
            "ok": False, "error": "target and stop must both be positive"})
    backend.cfg["matrix_scalp"] = cfg
    try:
        backend.config_path.write_text(json.dumps(backend.cfg, indent=2))
    except OSError as exc:
        return JSONResponse(status_code=500, content={
            "ok": False, "error": "could not persist: {}".format(exc)})
    return JSONResponse(content={
        "ok": True, "applied": applied, "rejected": rejected, "config": cfg,
        "note": ("Paper only. The stop width is an unvalidated starting point; "
                 "30-60 recorded sessions are needed before any verdict.")})


@app.get("/api/live/status")
async def api_live_status():
    """Header state for the live switch. Read-only; arms nothing."""
    return JSONResponse(content=backend.get_live_status())


@app.post("/api/live/arm")
async def api_live_arm(req: Request):
    """Arms or disarms real money. Delegates to the audited gate.

    The gate is NOT reimplemented here: configure_real_money still requires
    live_validation_status == 'APPROVED' plus the exact typed confirmation, and
    still persists real_money_enabled=False so a restart never re-arms. While
    the verdict is NO_GO this returns 403 with the backend's own wording.
    """
    body = await req.json()
    enabled = body.get("enabled", body.get("real_money_enabled"))
    if not isinstance(enabled, bool):
        return JSONResponse(status_code=400,
                            content={"ok": False, "error": "enabled must be a boolean"})
    result = backend.configure_real_money(enabled, str(body.get("confirmation", "")))
    result["live_status"] = backend.get_live_status()
    return JSONResponse(status_code=200 if result.get("ok") else 403, content=result)


@app.post("/api/live/stop")
async def api_live_stop(req: Request):
    """'STOP LIVE — Switch to PAPER ONLY'.

    Disarms live and cancels pending live orders unconditionally. Does NOT
    auto-square-off: pass {"square_off": true} only after the user answers the
    prompt. The 15:20 EOD square-off is independent of this and still runs, so
    an unanswered prompt cannot leave a live position open overnight.
    """
    try:
        body = await req.json()
    except Exception:
        body = {}
    sq = body.get("square_off", None)
    res = await backend.stop_live_trading(sq if isinstance(sq, bool) else None)
    res["live_status"] = backend.get_live_status()
    return JSONResponse(content=res)


@app.post("/api/super_trail/config")
async def api_super_trail_config(req: Request):
    """Updates Super Trail parameters mid-trade without restart."""
    body = await req.json()
    res = backend.update_super_trail_config(body)
    return JSONResponse(content=res)


@app.post("/api/strike_matrix/selection")
async def api_strike_matrix_selection(req: Request):
    """Updates and persists Algo Trade strike matrix checkboxes."""
    body = await req.json()
    res = backend.update_strike_selection(body)
    return JSONResponse(content=res)


# ── Backtest Lab: runs are separate processes; the engine only starts them and reads their files ──
@app.get("/api/backtest_lab/meta")
async def api_backtest_lab_meta():
    from analyst import backtest_lab_8510 as lab

    def _meta():
        days = lab.trading_days(Path(backend.market_db))
        return {
            "ok": True, "lanes": lab.LANES, "defaults": lab.DEFAULT_SPEC,
            "data": {"days": len(days), "first_day": days[0] if days else None, "last_day": days[-1] if days else None,
                     "recent_days": days[-40:]},
            "running_id": lab.running_job(), "runs": lab.list_jobs(),
        }
    return JSONResponse(content=await asyncio.to_thread(_meta))


@app.post("/api/backtest_lab/start")
async def api_backtest_lab_start(req: Request):
    from analyst import backtest_lab_8510 as lab

    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse(content=await asyncio.to_thread(lab.start_job, body if isinstance(body, dict) else {}))


@app.get("/api/backtest_lab/status")
async def api_backtest_lab_status(req: Request):
    from analyst import backtest_lab_8510 as lab

    return JSONResponse(content=await asyncio.to_thread(lab.job_status, str(req.query_params.get("id") or "")))


@app.get("/api/backtest_lab/result")
async def api_backtest_lab_result(req: Request):
    from analyst import backtest_lab_8510 as lab

    jid = str(req.query_params.get("id") or "")
    with_trades = str(req.query_params.get("trades") or "") in ("1", "true")
    return JSONResponse(content=await asyncio.to_thread(lab.job_result, jid, lab.JOBS_DIR, with_trades))


@app.get("/api/backtest_lab/day")
async def api_backtest_lab_day(req: Request):
    from analyst import backtest_lab_8510 as lab

    jid, day = str(req.query_params.get("id") or ""), str(req.query_params.get("day") or "")[:10]
    return JSONResponse(content=await asyncio.to_thread(lab.job_day, jid, day, Path(backend.market_db)))


@app.post("/api/backtest_lab/cancel")
async def api_backtest_lab_cancel(req: Request):
    from analyst import backtest_lab_8510 as lab

    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse(content=await asyncio.to_thread(lab.cancel_job, str((body or {}).get("id") or "")))


@app.get("/api/backtest/date_range")
@app.post("/api/backtest/date_range")
async def api_backtest_date_range(req: Request):
    """Runs Super Trail vs Fixed 40/40 backtest over historical date range with 4-Strategy & Data-Type filters."""
    from_date = "2026-06-01"
    to_date = "2026-11-05"
    custom_cfg = None
    enforce_ma = False
    bias = None
    include_today_paper = True
    strategy_filter = "ALL"
    data_type_filter = "ALL"
    use_previous_scanner = False

    if req.method == "POST":
        try:
            body = await req.json()
            from_date = str(body.get("from_date", from_date))
            to_date = str(body.get("to_date", to_date))
            custom_cfg = body.get("super_trail_cfg") or body.get("custom_cfg")
            enforce_ma = bool(body.get("enforce_ma_stack", False))
            bias = body.get("directional_bias") or body.get("bias")
            strategy_filter = str(body.get("strategy_filter", strategy_filter))
            data_type_filter = str(body.get("data_type_filter", data_type_filter))
            use_previous_scanner = bool(body.get("use_previous_scanner", False))
            if "include_today_paper" in body:
                include_today_paper = bool(body.get("include_today_paper"))
        except Exception:
            pass
    else:
        from_date = str(req.query_params.get("from_date", from_date))
        to_date = str(req.query_params.get("to_date", to_date))
        enforce_ma = req.query_params.get("enforce_ma_stack") == "true"
        bias = req.query_params.get("directional_bias") or req.query_params.get("bias")
        strategy_filter = str(req.query_params.get("strategy_filter", strategy_filter))
        data_type_filter = str(req.query_params.get("data_type_filter", data_type_filter))
        use_previous_scanner = req.query_params.get("use_previous_scanner") == "true"
        if "include_today_paper" in req.query_params:
            include_today_paper = req.query_params.get("include_today_paper") == "true"

    if enforce_ma:
        custom_cfg = custom_cfg or {}
        custom_cfg["enforce_ma_stack"] = True
    res = backend.run_date_range_backtest(
        from_date=from_date,
        to_date=to_date,
        custom_cfg=custom_cfg,
        bias=bias,
        include_today_paper=include_today_paper,
        strategy_filter=strategy_filter,
        data_type_filter=data_type_filter,
        use_previous_scanner=use_previous_scanner,
    )
    return JSONResponse(content=res)


@app.get("/api/scanner/status")
async def api_scanner_status():
    """Returns active 4-strategy scanner telemetry and Party-Switch state."""
    return JSONResponse(content=backend.get_scanner_status())


@app.get("/api/desk8600/link")
async def api_desk8600_link_get():
    """Is the 8600 app connected and live; which build this engine runs."""
    return JSONResponse(content={"ok": True, **backend.desk8600_link()})


@app.get("/api/real-order/preflight")
async def api_real_order_preflight_get():
    """Readiness check for a real order (connected/token/IP/funds/live-arm). Places NOTHING."""
    return JSONResponse(content={"ok": True, **(await backend.real_order_preflight())})


@app.post("/api/real-order/test")
async def api_real_order_test_post(req: Request):
    """Place ONE 1-lot test order (BUY CE/PE). Requires body {opt_side, confirm:'PLACE'}.
    Respects every live gate — real only if the desk is LIVE-armed, else paper."""
    try:
        data = await req.json()
    except Exception:
        data = {}
    opt_side = str((data or {}).get("opt_side") or "CE")
    confirm = str((data or {}).get("confirm") or "")
    return JSONResponse(content=await backend.place_real_test_order(opt_side=opt_side, confirm=confirm))


@app.get("/api/desk8600/ticket-lane")
async def api_desk8600_ticket_lane_get():
    """8600 Ticket lane: switches and what the lane sees now."""
    return JSONResponse(content={"ok": True, **backend.desk8600_ticket_lane_status()})


@app.post("/api/desk8600/ticket-lane")
async def api_desk8600_ticket_lane_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    return JSONResponse(content=backend.update_desk8600_ticket_lane(data if isinstance(data, dict) else {}))


@app.get("/api/desk8600/board")
async def api_desk8600_board_get():
    """Every 8600 / option-chain source with its current reading and its switch."""
    return JSONResponse(content={"ok": True, **backend.desk8600_board()})


@app.get("/api/dhan-live-sheet/gates")
async def api_dhan_live_sheet_gates():
    from analyst.dhan_live_sheet_gates_8510 import snapshot

    return await asyncio.to_thread(snapshot, backend)


@app.post("/api/desk8600/board")
async def api_desk8600_board_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    return JSONResponse(content=backend.update_desk8600_board(data if isinstance(data, dict) else {}))


@app.get("/api/scanner/gates")
async def api_scanner_gates_get():
    """Bollinger + 4/8 separation master switches for all 4 strategies."""
    return JSONResponse(content={"ok": True, **backend.get_scanner_gate_config()})


@app.post("/api/scanner/gates")
async def api_scanner_gates_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    try:
        return JSONResponse(content=backend.update_scanner_gate_config(data))
    except Exception as exc:
        log.exception("[BB-GATE] POST failed: %s", exc)
        return JSONResponse(
            status_code=500,
            content={"ok": False, "error": str(exc)},
        )


@app.get("/api/scanner/ema8_prototype/filters")
async def api_ema8_proto_filters_get():
    return JSONResponse(content=backend.get_ema8_prototype_filter_config())


@app.get("/api/scanner/ema8_prototype/log")
async def api_ema8_proto_log_get(limit: int = 50):
    return JSONResponse(content={"ok": True, "log": backend.get_ema8_prototype_log(limit=limit)})


@app.get("/api/scanner/oi_3m_feature")
async def api_oi_3m_feature_get():
    return JSONResponse(content=backend.get_oi_3m_feature_config())


@app.post("/api/scanner/oi_3m_feature")
async def api_oi_3m_feature_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    try:
        return JSONResponse(content=backend.update_oi_3m_feature_config(data))
    except Exception as exc:
        log.exception("[OI_3M] feature update failed: %s", exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.get("/api/scanner/reversal")
async def api_reversal_cfg_get():
    try:
        return JSONResponse(content=backend.get_reversal_revamp_config())
    except Exception as exc:
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.post("/api/scanner/reversal")
async def api_reversal_cfg_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    try:
        return JSONResponse(content=backend.update_reversal_revamp_config(data))
    except Exception as exc:
        log.exception("[REVERSAL] config update failed: %s", exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.get("/api/scanner/ema8_prototype_1hr/filters")
async def api_ema8_proto1hr_filters_get():
    return JSONResponse(content=backend.get_ema8_prototype_1hr_filter_config())


@app.get("/api/scanner/ema8_prototype_1hr/log")
async def api_ema8_proto1hr_log_get(limit: int = 50):
    return JSONResponse(content={"ok": True, "log": backend.get_ema8_prototype_1hr_log(limit=limit)})


@app.post("/api/scanner/ema8_prototype_1hr/filters")
async def api_ema8_proto1hr_filters_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    try:
        return JSONResponse(content=backend.update_ema8_prototype_1hr_filter_config(data))
    except Exception as exc:
        log.exception("[EMA8_PROTOTYPE_1HR] filter update failed: %s", exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.post("/api/scanner/real_daily_stop")
async def api_real_daily_stop(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    bucket = data.get("strategy") or data.get("bucket") or ""
    updates = {k: v for k, v in data.items() if k not in ("strategy", "bucket")}
    try:
        return JSONResponse(content=backend.update_real_daily_stop_config(bucket, updates))
    except Exception as exc:
        log.exception("[REAL_DAILY_STOP] update failed: %s", exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.post("/api/scanner/ema8_prototype/filters")
async def api_ema8_proto_filters_post(req: Request):
    try:
        data = await req.json()
    except Exception:
        data = {}
    try:
        out = backend.update_ema8_prototype_filter_config(data)
        if isinstance(out, dict) and out.get("ok") is False:
            return JSONResponse(status_code=400, content=out)
        return JSONResponse(content=out)
    except Exception as exc:
        log.exception("[EMA8_PROTOTYPE] filter update failed: %s", exc)
        return JSONResponse(status_code=500, content={"ok": False, "error": str(exc)})


@app.post("/api/scanner/toggle")
async def api_scanner_toggle(req: Request):
    """Enables or pauses the live 4-strategy scanner; optional bollinger_enabled in body."""
    body: Dict[str, Any] = {}
    try:
        body = await req.json()
        if not isinstance(body, dict):
            body = {}
    except Exception:
        body = {}
    if "bollinger_enabled" in body:
        try:
            out = backend.update_scanner_gate_config(
                {"bollinger_enabled": body["bollinger_enabled"]}
            )
            out["enabled"] = backend.scanner_enabled
            return JSONResponse(content=out)
        except Exception as exc:
            log.exception("[BB-GATE] toggle via scanner/toggle failed: %s", exc)
            return JSONResponse(
                status_code=500,
                content={"ok": False, "error": str(exc)},
            )
    enabled = bool(body.get("enabled", not backend.scanner_enabled))
    backend.scanner_enabled = enabled
    log.info("Scanner enabled toggled to: %s", enabled)
    return JSONResponse(content={"ok": True, "enabled": backend.scanner_enabled})


@app.get("/api/proven_edges/config")
async def api_get_proven_edges_config():
    """Returns the status and configuration for Goldilocks and Futures Volume Surge."""
    return JSONResponse(content=backend.get_proven_edges_config())


@app.post("/api/proven_edges/config")
async def api_post_proven_edges_config(req: Request):
    """Updates toggleable configuration for Goldilocks and Futures Volume Surge."""
    try:
        data = await req.json()
    except Exception:
        data = {}
    return JSONResponse(content=backend.update_proven_edges_config(data))


@app.get('/api/recording/coverage')
async def recording_coverage():
    recorder = getattr(backend, 'recording_service', None)
    return {**recorder.health, 'last_error': recorder.store.last_error, 'last_write': recorder.store.last_write, 'queue_dropped': recorder.dropped, 'last_cycle_at': recorder.last_cycle_at} if recorder else {'status': 'UNAVAILABLE', 'reason': 'Recorder not started; check server log'}

@app.get('/api/recording/history')
async def recording_history():
    recorder = getattr(backend, 'recording_service', None)
    return {'ema_rows': recorder.today_history, 'radar': recorder.radars} if recorder else {'ema_rows': [], 'radar': {}}

async def recording_export(request, table, prefix):
    recorder = getattr(backend, 'recording_service', None)
    if not recorder: return JSONResponse(status_code=503, content={'error': 'Recorder unavailable'})
    today = datetime.now(ZoneInfo('Asia/Kolkata')).date().isoformat()
    start = request.query_params.get('from', today); end = request.query_params.get('to', today)
    fmt = request.query_params.get('format', 'csv')
    try:
        recorder.store.validate_range(start, end)
        if fmt not in ('csv', 'xlsx'): raise ValueError('format must be csv or xlsx')
    except ValueError as exc:
        return JSONResponse(status_code=400, content={'error': str(exc)})
    name = prefix + '_' + start + ('_to_' + end if end != start else '') + '.' + fmt
    if fmt == 'csv':
        chunks = recorder.store.export_csv(table, start, end); mime = 'text/csv; charset=utf-8'
    else:
        try: file = await asyncio.to_thread(recorder.store.export_xlsx, table, start, end)
        except Exception:
            log.exception('Recording xlsx export failed')
            return JSONResponse(status_code=503, content={'error': 'Excel export unavailable; CSV remains available'})
        def chunks_file():
            try:
                while True:
                    chunk = file.read(65536)
                    if not chunk: break
                    yield chunk
            finally: file.close()
        chunks = chunks_file(); mime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return StreamingResponse(chunks, media_type=mime, headers={'Content-Disposition': 'attachment; filename="'+name+'"'})

@app.get('/api/ema_proximity/export')
async def ema_export(request: Request):
    return await recording_export(request, 'ema_proximity_history', 'EMA_Proximity')

@app.get('/api/radar_tier/export')
async def radar_export(request: Request):
    return await recording_export(request, 'radar_tier_signals', 'Radar_Tier_Signals')

@app.get("/api/ema_proximity/live_cross")
async def api_ema_proximity_live_cross():
    """Dhan-style live 4/8 EMA on 15m & 1H (forming bar + live spot tick)."""
    spot = float(backend.broker._ltp_cache.get("13", 0.0) or 0.0)
    if spot <= 0:
        spot = float((backend.cached_telemetry.get("spot") or {}).get("price") or 0.0)
    if spot <= 0 or not backend.ema_proximity_engine:
        return JSONResponse(content={"ok": False, "error": "spot or engine unavailable"})
    res = await asyncio.to_thread(backend.ema_proximity_engine.get_dhan_live_ema_cross, spot)
    if isinstance(res, dict):
        res["prototype_check"] = backend.ema8_prototype_check_status()
        res["server_time_ist"] = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%H:%M:%S")
        try:
            res["market_open"] = bool((backend.cached_telemetry.get("market_status") or {}).get("is_open"))
        except Exception:
            res["market_open"] = None
    return JSONResponse(content=res)


@app.get("/api/ema_proximity/table")
async def api_ema_proximity_table(req: Request):
    """Returns minute-by-minute 4-EMA & 8-EMA Proximity Matrix with summary KPIs (v1.8)."""
    date_str = str(req.query_params.get("date", "LIVE")).strip()
    timeframe = str(req.query_params.get("timeframe", "1m")).strip()
    filter_state = str(req.query_params.get("filter_state", "ALL")).strip()
    async with _ema_matrix_lock:
        res = await asyncio.to_thread(
            backend.get_ema_proximity_table,
            date_str,
            timeframe,
            filter_state,
        )
    return JSONResponse(content=res)


@app.get("/api/ema_proximity/config")
async def api_ema_proximity_get_config():
    """Returns persisted 4/8 EMA Proximity Radar configuration."""
    return JSONResponse(content=backend.get_ema_proximity_config())


@app.post("/api/ema_proximity/config")
async def api_ema_proximity_post_config(req: Request):
    """Updates and persists 4/8 EMA Proximity Radar configuration."""
    try:
        data = await req.json()
    except Exception:
        data = {}
    return JSONResponse(content=backend.update_ema_proximity_config(data))


@app.post("/api/position/modify")
@app.post("/api/positions/squareoff")
@app.post("/api/paper/squareoff")
async def api_position_modify(req: Request):
    body = await req.json()
    position_id = str(body.get("position_id") or body.get("id") or "")
    action = str(body.get("action") or "SQUARE_OFF")
    res = backend.modify_open_position(position_id=position_id, action=action)
    status_code = 200 if res.get("ok") else 400
    return JSONResponse(content=res, status_code=status_code)


@app.get("/api/orders")
async def api_orders():
    orders = backend.get_order_book()
    return JSONResponse(content=orders)


@app.get("/api/positions")
async def api_positions():
    positions = backend.get_active_positions({})
    return JSONResponse(content=positions)


@app.get('/api/history/recorded')
async def api_recorded_history(from_date: str = '1900-01-01', to_date: str = '9999-12-31'):
    try:
        return await asyncio.to_thread(backend.get_unified_trades_report, from_date, to_date)
    except ValueError as exc:
        return JSONResponse({'ok':False,'error':str(exc)},status_code=400)

@app.get("/api/replay/dates")
async def api_replay_dates(req: Request):
    dates = backend.get_available_dates()
    if req.query_params.get("raw") == "true":
        return JSONResponse(content=dates)
    return JSONResponse(content={"ok": True, "dates": dates, "latest": dates[0] if dates else None})


@app.post("/api/daily_ingest")
@app.post("/api/ingest/pull_date")
async def api_ingest_pull_date(req: Request):
    """Pulls and persists 8 daily entities for date into unified store."""
    body = {}
    try:
        body = await req.json()
    except Exception:
        pass
    target_date = str(body.get("date", datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat())).strip()
    overwrite = bool(body.get("overwrite", False))
    res = await asyncio.to_thread(backend.daily_ingest,target_date,overwrite=overwrite)
    return JSONResponse(content=res)


@app.get("/api/ingest/status")
async def api_ingest_status(req: Request):
    """Returns ingestion status and checklist for target date."""
    target_date = req.query_params.get("date", "2026-11-05").strip()
    res = await asyncio.to_thread(backend.daily_ingest,target_date,overwrite=False)
    return JSONResponse(content=res)


@app.get("/api/ingest/eod_summary")
async def api_ingest_eod_summary(req: Request):
    """Returns structured End-of-Day digest and WhatsApp plain-text."""
    target_date = req.query_params.get("date", "2026-11-05").strip()
    summary = backend.get_eod_summary(target_date)
    return JSONResponse(content=summary)


@app.get("/api/algo/execution-master")
@app.post("/api/algo/execution-master")
async def api_algo_execution_master(req: Request):
    from_date = "2026-06-01"
    to_date = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    strategy_filter = "ALL"
    if req.method == "POST":
        try:
            body = await req.json()
            from_date = str(body.get("from_date") or body.get("start_date") or from_date)
            to_date = str(body.get("to_date") or body.get("end_date") or to_date)
            strategy_filter = str(body.get("strategy_filter") or body.get("strategy") or "ALL")
        except Exception:
            pass
    else:
        from_date = req.query_params.get("from_date") or req.query_params.get("start_date") or from_date
        to_date = req.query_params.get("to_date") or req.query_params.get("end_date") or to_date
        strategy_filter = req.query_params.get("strategy_filter") or req.query_params.get("strategy") or "ALL"
    trades = backend.get_algo_execution_master(from_date, to_date, strategy_filter)
    return JSONResponse(
        content={
            "ok": True,
            "from_date": from_date,
            "to_date": to_date,
            "strategy_filter": strategy_filter,
            "immutable": True,
            "trades_count": len(trades),
            "trades": trades,
        }
    )


@app.get("/api/replay/trades")
@app.post("/api/replay/trades")
async def api_replay_trades(req: Request):
    target_date = "2026-11-04"
    bias = None
    if req.method == "POST":
        try:
            body = await req.json()
            target_date = str(body.get("date", "2026-11-04"))
            bias = body.get("directional_bias") or body.get("bias")
        except Exception:
            pass
    else:
        target_date = req.query_params.get("date", "2026-11-04")
        bias = req.query_params.get("bias") or req.query_params.get("directional_bias")
    trades = backend.get_replay_trades_for_date(target_date, bias=bias)
    return JSONResponse(content={"ok": True, "date": target_date, "directional_bias": bias or backend.directional_bias, "trades": trades, "trades_count": len(trades)})


@app.get("/api/replay")
async def api_replay_get(req: Request):
    date = req.query_params.get("date", "2026-11-04")
    bias = req.query_params.get("bias") or req.query_params.get("directional_bias")
    try:
        speed = float(req.query_params.get("speed", 10.0))
    except Exception:
        speed = 10.0
    res = await backend.run_date_replay(selected_date=date, speed_multiplier=speed, bias=bias)
    return JSONResponse(content=res)


@app.get("/api/replay/candles")
async def api_replay_candles(req: Request):
    session_date = str(req.query_params.get("date") or req.query_params.get("session") or "")
    tf = str(req.query_params.get("tf") or "15m")
    if not session_date:
        return JSONResponse(content={"ok": False, "error": "date required"}, status_code=400)
    return JSONResponse(content=backend.get_replay_session_candles(session_date, tf=tf))


@app.post("/api/replay/run")
async def api_replay_run(req: Request):
    body = await req.json()
    target_date = str(body.get("date", ""))
    speed = float(body.get("speed", 10.0))
    bias = body.get("directional_bias") or body.get("bias")
    strategy_filter = body.get("strategy_filter") or body.get("strategy")
    spot_replay = bool(body.get("spot_replay", False))
    if str(strategy_filter or "").upper() == "EMA8_PROTOTYPE":
        spot_replay = True
    res = await backend.run_date_replay(
        selected_date=target_date,
        speed_multiplier=speed,
        bias=bias,
        strategy_filter=strategy_filter,
        spot_replay=spot_replay,
    )
    return JSONResponse(content=res)


@app.post("/api/replay/ema8_prototype_spot")
async def api_replay_ema8_prototype_spot(req: Request):
    """Spot-only 15m 8 EMA Prototype replay (sec_id=13); no option chain required."""
    try:
        body = await req.json()
    except Exception:
        body = {}
    try:
        from analyst.ema8_prototype_spot_replay_api_8510 import run_ema8_prototype_spot_replay_request

        res = await asyncio.to_thread(run_ema8_prototype_spot_replay_request, body or {})
        return JSONResponse(content=res)
    except ValueError as exc:
        return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        log.exception("ema8_prototype_spot replay failed")
        return JSONResponse(content={"ok": False, "error": str(exc)}, status_code=500)


@app.post("/api/reconcile/homework")
@app.get("/api/reconcile/homework")
async def api_reconcile_homework(req: Request):
    """
    Scans mentor homework chart screenshots from folder (default: data/UI_screenshot)
    and reconciles them side-by-side with Algo Backtest/Replay ledger.
    """
    folder = "data/UI_screenshot"
    if req.method == "POST":
        try:
            body = await req.json()
            folder = str(body.get("folder") or body.get("path") or body.get("folder_path") or folder)
        except Exception:
            pass
    elif req.method == "GET":
        q_folder = req.query_params.get("folder") or req.query_params.get("path")
        if q_folder:
            folder = q_folder
    res = backend.homework_reconciler.scan_and_reconcile(folder_path=folder, backend=backend)
    return JSONResponse(content=res)


# ─────────────────────────────────────────────────────────────────────────────
# DHAN OI / PE-CE FLOW — direct official option-chain observations.
# Compatibility writer-flow routes expose this same source; no third-party feed.
# Receipt timestamps and freshness are retained; missing history stays UNKNOWN.
# ─────────────────────────────────────────────────────────────────────────────

@app.get('/api/dhan_oi/bias')
async def api_dhan_oi_bias(force: bool = False):
    return JSONResponse(content=await asyncio.to_thread(backend.dhan_oi.get_dhan_oi_bias,force))

@app.get("/api/five_factor_confluence/config")
async def api_five_factor_config_get():
    return JSONResponse(content=backend.get_five_factor_config())


@app.post("/api/five_factor_confluence/config")
async def api_five_factor_config_post(req: Request):
    try:
        body = await req.json()
    except Exception:
        body = {}
    return JSONResponse(content=backend.update_five_factor_config(body))

@app.get('/api/oi/pe_ce_table')
@app.get('/api/oi/pe_ce_dual')
@app.get('/api/dhan_oi/pe_ce_dual')
async def api_oi_pe_ce_table(limit: int = 60):
    return JSONResponse(content=backend.dhan_oi.get_pe_ce_table(limit))

@app.get('/api/dhan_oi/live_oi')
@app.get('/api/dhan_oi/synergy_status')
async def api_oi_live():
    return JSONResponse(content=await asyncio.to_thread(backend.dhan_oi.get_dhan_oi_bias))

@app.get('/api/oi/synergy_config')
@app.get('/api/dhan_oi/synergy_config')
async def api_get_synergy_config():
    return JSONResponse(content={'ok':True,'dhan_oi_synergy':backend.get_synergy_config()})

@app.post('/api/oi/synergy_config')
@app.post('/api/dhan_oi/synergy_config')
async def api_post_synergy_config(req: Request):
    return JSONResponse(content=backend.update_synergy_config(await req.json()))

@app.on_event('shutdown')
async def stop_background_tasks():
    recorder = getattr(backend, "recording_service", None)
    if recorder: recorder.stop()
    bridge=getattr(backend,'institutional_telemetry_bridge',None)
    if bridge:await asyncio.to_thread(bridge.close)
    for task in (getattr(app.state,'telemetry_refresh_task',None),getattr(app.state,'institutional_task',None),getattr(app.state,'ict_smc_task',None),getattr(app.state,'dhan_oi_task',None),getattr(app.state,'archive_task',None),backend.scanner_task):
        if task:task.cancel()

@app.get("/api/dhan/config")
async def api_dhan_get_config():
    """Returns Dhan credentials metadata (masked) and IP match status."""
    return JSONResponse(content=backend.get_dhan_config())


@app.get("/api/dhan/ip-check")
async def api_public_ip_check(
    force: bool = False,
    saved_ip: str = "",
    ip_whitelist_enabled: Optional[bool] = None,
):
    from analyst.public_ip_check_8510 import public_ip_status

    dhan_cfg = (backend.cfg or {}).get("dhan") or {}
    saved = (saved_ip or "").strip() or backend.broker.whitelisted_ip
    result = await public_ip_status(
        saved,
        force=force,
        dhan_cfg=dhan_cfg,
        ip_whitelist_enabled_flag=ip_whitelist_enabled,
    )
    return JSONResponse(content=result, headers={"Cache-Control": "no-store"})


@app.post("/api/dhan/whitelisted-ip")
async def api_dhan_whitelisted_ip(req: Request):
    """Save Dhan static IPv4 allowlist fields only (no token rotation)."""
    body = await req.json()
    res = backend.update_dhan_whitelist_only(body)
    status = 200 if res.get("ok") else 400
    return JSONResponse(content=res, status_code=status)


@app.get("/api/dhan/status")
async def api_dhan_status():
    """Returns Dhan status, masked credentials, token validity and auto-load details."""
    return JSONResponse(content=backend.get_dhan_status())


@app.post("/api/dhan/config")
@app.post("/api/config/dhan")
async def api_dhan_post_config(req: Request):
    """Safely updates Dhan credentials into .env and config without leaking secrets."""
    body = await req.json()
    res = backend.update_dhan_config(body)
    return JSONResponse(content=res)


@app.post("/api/dhan/logout")
async def api_dhan_logout():
    """Explicitly clears Dhan config from disk and env upon user request."""
    res = backend.logout_dhan()
    return JSONResponse(content=res)


@app.post("/api/dhan/connect")
@app.post("/api/dhan/test")
async def api_dhan_connect_test():
    """Runs a live connection test against Dhan HQ v2 API, querying /fundlimit and /marketfeed/ltp with 10s timeout."""
    res = await backend.test_dhan_connection()
    return JSONResponse(content=backend._public_dhan_status(res), status_code=200)


def main() -> int:
    port = int(backend.cfg.get("port", 8510))
    host = str(backend.cfg.get("host", "127.0.0.1"))

    # ── CLAIM THE PORT BEFORE THE STARTUP EVENT CAN TRADE ────────────────────
    # The startup event launches the strategy scanner, which can place a FILLED
    # order within milliseconds. uvicorn runs that event BEFORE it binds, so a
    # second instance started by accident would place a live trade and only then
    # die on "address already in use" — leaving a real position behind with no
    # running app to manage it.
    #
    # Binding here, and handing the bound socket to uvicorn, means a duplicate
    # launch exits before the scanner or the broker are ever touched, and leaves
    # no bind race for uvicorn to lose.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        from analyst.engine_exit_log_8510 import note_abnormal_exit

        note_abnormal_exit(ENGINE_EXIT_LOG, f"Port {port} bind failed: {exc}", kind="PORT_CONFLICT")
        log.error("Port %d on %s is already in use (%s).", port, host, exc)
        log.error("8510 is ALREADY RUNNING. Nothing was started: no scanner, "
                  "no broker call, no order placed.")
        log.error("To see what holds the port:   ss -ltnp \"sport = :%d\"", port)
        return 1
    sock.listen(2048)

    log.info("Starting Port %d server on %s...", port, host)
    cfg = uvicorn.Config(app, host=host, port=port, reload=False, log_level="info")
    uvicorn.Server(cfg).run(sockets=[sock])
    return 0




# --- In-App System Health Strip Probe (8510 + 8600) ---
_HEALTH_8600_CACHE = {"ts": 0.0, "up": False}

@app.get("/api/health_strip")
def api_health_strip(force: int = 0):
    import time as _t, urllib.request as _ur
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    now = _t.time()
    if force or (now - _HEALTH_8600_CACHE["ts"]) > 2.5:
        up = False
        try:
            with _ur.urlopen("http://127.0.0.1:8600/", timeout=0.6) as resp:
                up = (resp.status == 200)
        except Exception:
            up = False
        _HEALTH_8600_CACHE["ts"] = now
        _HEALTH_8600_CACHE["up"] = up
    ist = _dt.now(_tz(_td(hours=5, minutes=30))).strftime("%H:%M:%S")
    return {"ok": True, "port_8510": True, "port_8600": _HEALTH_8600_CACHE["up"], "checked_at_ist": ist}


if __name__ == "__main__":
    raise SystemExit(main())
