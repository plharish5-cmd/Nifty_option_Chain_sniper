"""Observability only. Records decisions already made; never evaluates a gate.

Reconstructed from ChatGPT's v254-gate-diagnostics working tree (lost before
commit; code recovered verbatim from the session transcript). This module only
RECORDS why each lane (Prototype / Reversal / 1H Flagship) took or skipped a
trade — the exact evaluator reason, the selected cockpit settings, and the OI
gate readings at decision time. It never evaluates a gate and never blocks a
trade: every failure path here is swallowed so diagnostics can never break
execution.
"""
import hashlib
import json
import logging
import math
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)
RULES = json.loads(Path(__file__).with_name('decision_audit_rules_8510.json').read_text())
IST = ZoneInfo('Asia/Kolkata')
SCHEMA = '''CREATE TABLE IF NOT EXISTS strategy_decision_audit (
 id INTEGER PRIMARY KEY, recorded_at TEXT NOT NULL, session_day TEXT NOT NULL,
 lane TEXT NOT NULL, strategy_id TEXT, side TEXT, stage TEXT, reason TEXT,
 context_json TEXT NOT NULL)'''


def ensure_strategy_decision_audit(conn: sqlite3.Connection) -> None:
    conn.execute(SCHEMA)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_strategy_decision_audit_day_id "
        "ON strategy_decision_audit(session_day, id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_strategy_decision_audit_lane_day_id "
        "ON strategy_decision_audit(lane, session_day, id)"
    )


def lane_for(sid):
    sid = str(sid or '').upper()
    if sid.startswith('EMA8_PROTOTYPE'):
        return 'prototype'
    if sid.startswith(('CROSSOVER', 'STAGE_2', 'STAGE_3')):
        return 'reversal'
    if 'FLAGSHIP' in sid or sid.startswith(('H1_', 'PA_1H')):
        return 'flagship'
    return None


def _safe(value):
    if isinstance(value, dict):
        return {str(k): _safe(v) for k, v in value.items()
                if not any(x in str(k).lower() for x in ('token', 'secret', 'password', 'credential', 'api_key'))}
    if isinstance(value, (list, tuple)):
        return [_safe(x) for x in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return str(value)


def record(backend, sig, stage, reason, *, lane=None, state=None):
    """Return True when appended. All failures remain observational, not trading errors."""
    lane = lane or lane_for(sig.get('strategy_id'))
    if not lane:
        return False
    try:
        cfg = getattr(backend, 'scanner_cfg', {}) or {}
        settings = {k: v for k, v in cfg.items() if not isinstance(v, (dict, list))}
        for key in (
            'ema8_prototype',
            'reversal',
            'mj_sir',
            'desk_scope_8510',
            'oi_3m_feature',
            'desk8600_board',
            'desk8600_lane_gating',
            'local_pece_momentum',
        ):
            if key in cfg:
                settings[key] = cfg[key]
        row = state or {}
        safe_settings = _safe(settings)
        context = _safe({'evaluator_state': row,
                         'candidate': sig, 'desk_live_armed': bool(getattr(backend, '_real_money_enabled', False)),
                         'desk_execution_mode': getattr(backend, 'execution_mode', None),
                         'orders_routed_paper_default': not bool(getattr(backend, '_real_money_enabled', False)),
                         'kill_switch_active': bool(getattr(backend, 'kill_switch_active', False)),
                         'directional_bias': getattr(backend, 'directional_bias', None),
                         'lane_lock': getattr(getattr(backend, '_ema_lane_lock', None), 'holder', None)})
        try:
            pece = getattr(backend, 'local_pece_momentum', None)
            if pece is not None:
                context['local_pece_momentum'] = pece.public_dict()
            elif isinstance(getattr(backend, 'cached_telemetry', None), dict):
                lm = backend.cached_telemetry.get('local_pece_momentum')
                if isinstance(lm, dict):
                    context['local_pece_momentum'] = lm
        except Exception:
            pass
        from analyst.audit_settings_compact_8510 import compact_selected_settings, settings_fingerprint

        compact_selected_settings(backend, context, safe_settings, stage=str(stage))
        settings_fp = settings_fingerprint(safe_settings)
        text = str(reason or 'No reason supplied by evaluator')
        extra = row.get('extra') or {}
        oi = extra.get('oi_filters') or sig.get('reversal_oi_telemetry') or {}
        if isinstance(oi, dict) and oi.get('reads'):
            votes = []
            for name, read in oi['reads'].items():
                if not isinstance(read, dict) or not read.get('switch_on'):
                    continue
                votes.append(str(read.get('label') or name) + ': ' + str(read.get('vote'))
                             + ' (' + str(read.get('direction') or 'no direction') + ', age ' + str(read.get('age_sec')) + 's)')
            text += ' | OI ' + str(oi.get('mode') or 'unknown mode') + '/' + str(oi.get('rule') or '') + ': ' + '; '.join(votes)
            if str(oi.get('mode')) == 'log_only':
                text += '; informational only — OI did not block'
        stale_feed = False
        if isinstance(oi, dict) and oi.get('reads'):
            for r in oi['reads'].values():
                if isinstance(r, dict) and r.get('switch_on') and r.get('vote') == 'STALE':
                    stale_feed = True
                    break
        oi3 = extra.get('oi_3m') or {}
        if isinstance(oi3, dict) and (oi3.get('stale') or oi3.get('feed_stale')):
            stale_feed = True
        if row.get('feed_stale') or sig.get('feed_stale') or row.get('ema_stale') or row.get('stale') or stale_feed or 'stale' in text.lower():
            if 'not blocking' not in text.lower():
                text += ' | feed stale — not blocking'
        outcome = sig.get('execution_result') or {}
        if stage == 'ORDER_REJECTED' and outcome.get('position_id'):
            text += ' | Execution rejected; separate paper position recorded: ' + str(outcome['position_id'])
        # Dedup signature ignores volatile numbers (cooldown "12.3s remaining",
        # OI "age 3s") so an unchanged repeating state collapses to one row per
        # window, while a genuinely different reason (different gate/filter) still
        # writes. The STORED text keeps full detail; only the dedup key is normalized.
        reason_key = re.sub(r'\d+(?:\.\d+)?', '#', text)
        signature = hashlib.sha256(
            json.dumps([lane, sig.get('direction'), stage, reason_key, settings_fp], sort_keys=True, default=str).encode()
        ).hexdigest()
        last = backend.__dict__.setdefault('_decision_audit_seen', {})
        now = time.monotonic()
        if stage in (
            'STATE',
            'TOUCH_BLOCKED',
            'WAITING',
            'BLOCKED',
            'CANDIDATE',
            'EVALUATING',
        ) and now - last.get(signature, -1e20) < RULES['repeat_state_seconds']:
            return False
        if (
            stage == 'ORDER_REJECTED'
            and 'market closed' in text.lower()
            and (lane == 'flagship' or str(sig.get('strategy_id') or '').upper().startswith('FLAGSHIP'))
        ):
            premkt_sig = f"premarket_flagship_reject|{lane}"
            until = last.get(premkt_sig, -1e20)
            if now - until < float(RULES.get('repeat_state_seconds', 60)):
                return False
            last[premkt_sig] = now
        at = datetime.now(IST)
        session_day = str(
            (state or {}).get('session_day')
            or row.get('session_day')
            or row.get('day')
            or at.date().isoformat()
        )
        from analyst.ledger_sqlite_8510 import connect_ledger_audit_failfast

        with connect_ledger_audit_failfast(str(backend.ledger_db)) as c:
            ensure_strategy_decision_audit(c)
            c.execute('INSERT INTO strategy_decision_audit(recorded_at,session_day,lane,strategy_id,side,stage,reason,context_json) VALUES(?,?,?,?,?,?,?,?)',
                      (at.isoformat(), session_day, lane, str(sig.get('strategy_id') or ''),
                       str(sig.get('direction') or row.get('direction') or ''), stage, text,
                       json.dumps(context, default=str, allow_nan=False)))
            c.commit()
        last[signature] = now
        # Mirror to the user-facing Signal audit log ONLY the meaningful, mostly-terminal
        # events — a gate that blocked an actual touch, and real order outcomes. WAITING
        # (cooldown/retry) and generic per-tick BLOCKED fire every tick and would bury the
        # ARM / ENTRY / TARGET lines the owner reads; they stay in the audit DB only.
        legacy = getattr(backend, 'log_ema8_prototype_event', None)
        legacy1 = getattr(backend, 'log_ema8_prototype_1hr_event', None)
        if lane == 'prototype_1hr' and stage in ('TOUCH_BLOCKED', 'ORDER_REJECTED', 'ORDER_ACCEPTED') and callable(legacy1):
            legacy1(event=stage, direction=sig.get('direction') or row.get('direction'),
                   reason=at.date().isoformat() + ' | ' + text)
        elif lane == 'prototype' and stage in ('TOUCH_BLOCKED', 'ORDER_REJECTED', 'ORDER_ACCEPTED') and callable(legacy):
            legacy(event=stage, direction=sig.get('direction') or row.get('direction'),
                   reason=at.date().isoformat() + ' | ' + text)
        return True
    except Exception as exc:
        log.warning('Decision audit unavailable: %s', type(exc).__name__)
        return False


def record_evaluation(backend, lane, row, signals=()):
    row = row or {}
    side = row.get('direction') or row.get('reversal_side') or row.get('pre_arm_side')
    sid = {
        'prototype': 'EMA8_PROTOTYPE',
        'prototype_1hr': 'EMA8_PROTOTYPE_1HR',
        'reversal': 'CROSSOVER',
        'flagship': 'FLAGSHIP_1H',
    }.get(lane, 'EMA8_PROTOTYPE')
    sig = {'strategy_id': sid, 'direction': side}
    touch = any(x.get('type') == 'RETOUCH_SEEN' for x in row.get('actions', []) if isinstance(x, dict))
    stage = 'CANDIDATE' if signals else 'TOUCH_BLOCKED' if touch else 'WAITING' if (row.get('state') == 'WAITING' or row.get('stage') == 'WAITING') else 'STATE'
    reason = (row.get('block_reason') or row.get('mj_no_trade') or row.get('diagnostic_reason')
              or row.get('phase') or row.get('state') or 'Evaluator supplied no setup reason')
    if signals:
        reason = 'Technical candidate emitted; waiting for downstream gates, contract and execution result'
    return record(backend, sig, stage, reason, lane=lane, state=row)


def read(db, day=None, lane=None, limit=None):
    rows, _err = read_with_status(db, day=day, lane=lane, limit=limit)
    return rows


def read_with_status(db, day=None, lane=None, limit=None):
    limit = max(1, min(int(limit or RULES['default_read_limit']), RULES['max_read_limit']))
    day = day or datetime.now(IST).date().isoformat()
    if not Path(db).is_file():
        return [], None
    try:
        from analyst.ledger_sqlite_8510 import connect_ledger

        with connect_ledger(str(db), read_only=True, timeout_sec=1.0, busy_timeout_ms=1000) as c:
            c.row_factory = sqlite3.Row
            where = 'session_day=?'
            args = [day]
            if lane:
                where += ' AND lane=?'
                args.append(lane)
            rows = c.execute(
                'SELECT * FROM strategy_decision_audit WHERE ' + where + ' ORDER BY id DESC LIMIT ?',
                (*args, limit),
            ).fetchall()
        from analyst.audit_settings_compact_8510 import expand_settings_in_audit_rows

        out = [dict(r) | {'context': json.loads(r['context_json'])} for r in rows]
        out = expand_settings_in_audit_rows(out)
        return out, None
    except sqlite3.Error as exc:
        log.warning('strategy_decision_audit read failed: %s', exc)
        return [], str(exc)
