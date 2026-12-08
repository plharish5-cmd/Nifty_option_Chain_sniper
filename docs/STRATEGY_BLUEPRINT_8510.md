# 8510 Strategy, Gates & Resume Blueprint

**Purpose:** Plain-English map of what the code actually does today (reconcile `v2.6.0-consolidated`).  
**Sources:** `ema8_prototype_8510.py`, `terminal8510_backend.py`, `reversal_revamp_8510.py`, `mj_sir_stage_reversal_8510.py`, `desk8600_lane_gating_8510.py`, `resume_all3_8510.py`, recovery modules, `open_position_exit_sweep_8510.py`.

All times are **IST**. Cockpit JSON can override defaults below.

---

## 1. 8 EMA Prototype

### 1.1 Setup & arming (15m Nifty spot)

| Step | Rule |
|------|------|
| Timeframe | **15-minute** spot candles (NSE session, 09:15 anchor). |
| Cross detection | On a **completed** 15m close: **bullish cross** = prior close & prior 8EMA on one side, close crosses **above** 8EMA (also handles gap opens). **Bearish cross** = mirror below 8EMA. |
| Ribbon filter (optional) | If `ribbon_filter_enabled`: 4EMA and 8EMA too close (“attached”) → **no arm**. Default **OFF**. |
| Arm direction | Bull cross → **LONG (CE)** arm. Bear cross → **SHORT (PE)** arm. |
| Opposite cross while armed | Flips arm to the new side (logged as FLIP). |
| Session day | State keyed to `session_day`; `arm_until_opposite_close` keeps arm across same day unless opposite close clears it. |

**Dynamic 8 EMA (live):** On each scanner tick (~3s default `e8_refresh_seconds`), 8EMA is recomputed on the **forming** 15m bar using live spot and forming high/low (not only the last closed close). Entry touch uses this **live** line.

### 1.2 `away_seen` (required before first touch)

Default: `retouch_requires_away` = **ON**, `away_min_pts` = **2** (configurable).

- **LONG:** Tick high must first go **above** dynamic 8EMA + away_min_pts → sets `away_seen = true`. Same tick cannot also count as the touch.
- **SHORT:** Tick low must first go **below** dynamic 8EMA − away_min_pts → `away_seen`.
- **Retouch (entry touch):**
  - LONG: `tick_low <= dynamic_8EMA + touch_tol`
  - SHORT: `tick_high >= dynamic_8EMA − touch_tol`
- **No entry on the cross bar itself** — must wait for a later bar/tick.

### 1.3 Entry trigger & gates

| Item | Default / behaviour |
|------|-------------------|
| Touch tolerance | **3 pts** (`touch_tol_pts`). If `slow_market_exact_line` ON → **0 pts** (`touch_tol_slow_pts`). |
| Entry window start | **Not before 09:30** (`no_entry_before_hm`). |
| Entry window end | **No new entries from 15:20** (`no_entry_from_hm`). |
| Open position | **One Prototype trade at a time** — if `proto_state.open` exists, no second entry. |
| Re-entry same side | Default **ON** (`reentry_same_side`): after a **profit** exit, arm stays; must get **away_seen** again before next touch. |
| Stop-loss side block | After **spot/option SL** (`reentry_after_stop_loss` default **OFF**): that side’s arm is removed; `sl_blocked_side` set until an **opposite 15m close** arms the other side. |
| 8600 gates | See §4 — applied at execution via `apply_execution_lane_gating`. |
| Legacy prototype OI filters | Separate `oi_filters` block (default switches **OFF**, mode `log_only`). |

### 1.4 Option strike / premium (execution)

When a signal fires, backend selects contract via `_select_ema8_prototype_contract_any_strike`:

1. Prefer option **LTP ≥ ₹200** (`min_option_premium_inr`).
2. If none, try floor **₹150** (`min_option_premium_floor_inr`).
3. Search strikes up to **500 pts ITM** on the signal side (CE/PE).
4. Respects cockpit **algo strike toggles** (`LONG_CE_ITM`, `LONG_CE_ATM`, etc.).

**Paper / live fill price:** Fresh Dhan **ask** (BUY) via `executable_paper_quote` — not the signal’s stored LTP unless quote missing (then **ESTIMATED_SIGNAL_LTP**).

### 1.5 Exit, target, trail, EOD

| Mechanism | Rule |
|-----------|------|
| Initial spot SL / target | Default **±40 Nifty points** from entry (`sl_pts`, `target_pts`) — stored on position as spot levels. |
| **+40 then trail** (default ON) | Hitting **+40 pts** does **not** exit; it **arms trail**, moves stop to **breakeven** (if `trail_move_to_breakeven`), then ratchets stop to prior **completed 15m** low (LONG) / high (SHORT). Exit on **live tick touching** trail stop (`SPOT_TRAIL_EXIT`). |
| Fixed +40 mode | If `trail_after_target_enabled` OFF → classic exit at fixed target. |
| Opposite 8EMA close | On **completed** 15m close through opposite side of 8EMA → square open Prototype position (`OPPOSITE_8EMA_CLOSE`); clears arm. |
| Prototype EOD | Evaluator **square-off time 15:15** (`square_off_time`) can fire SQUARE_OFF actions. Position monitor / sweep may also use desk `eod_square_off_time` (often **15:20**) for OPEN rows. |
| Profit exit | Does **not** remove arm (re-touch allowed). |
| SL exit | Removes arm; blocks same side until opposite 15m close. |

---

## 2. 8 EMA Reversal (MJ Sir crossover lane)

**Primary path:** `reversal_revamp_8510.run_reversal_revamp` (15m mode), config from `mj_sir_lecture` + `reversal` blocks.

### 2.1 Setup

| Item | Default |
|------|---------|
| Cross | 4EMA vs 8EMA on **15m** (newer cross wins if both exist). |
| Bullish reversal | At cross bar: 4EMA **>** 8EMA. |
| Bearish reversal | At cross bar: 4EMA **<** 8EMA. |
| Wait after cross | **2** completed 15m bars (`reversal_wait_bars_after_cross`). |
| Touch window length | **2** bars after wait (`reversal_touch_window_bars`) — touch must occur inside this window or setup is **“Missed 8 EMA touch window”**. |
| Lookback | Cross must be within **8** bars (`reversal_lookback_bars`). |
| EMA separation (optional) | Reversal config can require min 4/8 separation (default separation filter **OFF** in revamp defaults). |

### 2.2 Entry trigger

- Default **dynamic 8 EMA entry** ON: touch evaluated on **live** 8EMA (same philosophy as Prototype), tolerance **3 pts** (`dynamic_touch_tol_pts`), refresh ~**3s**.
- Entry = **first touch** of dynamic 8EMA in the window (LONG = touch from above setup, SHORT = from below).
- **Not before 09:30** (`no_entry_before_hm` in MJ cfg).
- One fired key per setup (`reversal_fired_key`) — same cross cannot fire twice.
- Optional: Bollinger slope, party-switch, early wait messages, Reversal OI filters (separate from Track-2 8600 gating).

### 2.3 Target & stop

| Item | Default |
|------|---------|
| Target | **20** index pts (`reversal_target_pts`) → option sizing via delta in execution. |
| Stop | **20** index pts (`reversal_sl_pts`). |
| Candle trail (optional) | `candle_trail_enabled` — separate spot trail path on positions with `reversal_candle_trail`. |

### 2.4 “Max touch candles”

Touches only count inside:  
`[cross_bar + wait_bars, cross_bar + wait_bars + touch_window_bars − 1]`  
= **2 bars wait + 2 bars window** by default → effectively **bars 3–4** after cross index (0-based bar math in code).

---

## 3. 1H Flagship (price action)

Evaluated in `terminal8510_backend` scanner block (swing zones + 15m PA + daily/H1 trend).

### 3.1 Context filters

| Filter | Rule |
|--------|------|
| Daily trend | Two-day rule → **BULLISH** / **BEARISH** / **NEUTRAL**. |
| 1H trend | PA trend on 60m — **UP** / **DOWN** / **NEUTRAL**. |
| Daily S/R | S1–S3 / R1–R3 + round levels — used for zone proximity and doji validation. |
| H1 swings | Confirmed swings → 15m zones; skip if swing range **> 120 pts** (`flagship_max_h1_range_pts`). |
| Time | No entries **before 09:30**; none **after 15:00** (`flagship_no_entry_after`). Recovery uses **15:15** as hard stop for rebuild (`flagship_arm_recovery`). |

### 3.2 15m confirmation patterns

`detect_flagship_15m_confirmation` on **last fully closed** 15m bar (not forming bar): hammer, shooting star, engulfing, mother-baby, morning/evening star, etc.

### 3.3 Entry paths (either can fire)

1. **Swing zone + PA:** Price interacts with H1 swing zone on confirmation bar; close inside zone logic; daily bias + H1 trend must align (long: bullish + UP; short: bearish + DOWN).
2. **OR 8EMA path (default ON):** 1H 8EMA support/resistance touch + `came from above` / `well below` rules, with 15m PA, trend filters if `flagship_or_8ema_require_trend` ON.

**Entry reference:** Often **forming bar open** or pattern high/low depending on path.

### 3.4 Target, SL, risk

| Item | Default |
|------|---------|
| Target | **40** pts (`flagship_first_target_pts`) |
| Initial SL | **40** pts (`flagship_initial_sl_pts`) |
| Doji SL cap | **15** pts (`flagship_doji_sl_pts`) when pattern is DOJI |
| EOD flat | Open positions: **15:20** (`flagship_eod_square_off`) in sweep logic |
| Risk (backend cfg) | `flagship_max_trades_per_day` **2**, `flagship_max_daily_loss_inr` **−3000** (cockpit / risk layer) |
| Trail | `flagship_trail_by` (e.g. candle low/high) on premium trail stack |

### 3.5 Resume slice

Persisted `flagship_resume` in MJ state: direction, pattern, confirm bar ts, `entry_ref` — used on restart (§5).

---

## 4. 8600 app gates (four signals × three lanes)

**Config node:** `scanner.desk8600_lane_gating`  
**Engine:** `desk8600_lane_gating_8510.py`  
**Defaults:** Every signal on every lane = **`LOG_ONLY`** (never blocks until you set **`BLOCK`**).

### 4.1 The four signals

| Gate key (config) | Board source id | What it represents |
|-------------------|-----------------|---------------------|
| `pe_ce_change` | `day_oi` | **PE–CE change** (day OI / PE-CE positioning read from 8600 board) |
| `fresh_change_oi` | `fresh_oi` | **Fresh change in OI** |
| `cumulative_total_oi` | `total_oi` | **Cumulative total OI** (positional + intraday components on board) |
| `classic_writer_flow` | `writer_flow` | **Classic writer flow** (call vs put writer pressure) |

Each board row supplies: `direction` (CE / PE / NEUTRAL), `age_sec`, `feed_state`, `detail`.

### 4.2 Vote logic (per signal, per intended side)

| Feed vote | Meaning |
|---------|---------|
| **AGREE** | Board direction matches trade side (LONG→CE, SHORT→PE). |
| **OPPOSE** | Board favors opposite side. |
| **NEUTRAL** | Neutral read — **does not block**. |
| **STALE** | Missing direction or feed stale — **never blocks** (fail-open). |

### 4.3 BLOCK vs LOG_ONLY

| Mode | On OPPOSE |
|------|-----------|
| **LOG_ONLY** (default) | Audit line: “LOG_ONLY: … not blocking”. Trade **allowed**. |
| **BLOCK** | Trade **stopped**; `apply_execution_lane_gating` returns True; audit `TOUCH_BLOCKED`. |

**Lanes:** `prototype`, `reversal`, `flagship` — independent mode per signal.

**Stale (>30s):** `feed_freshness_8510` marks feeds **STALE** after **30s** (`stale_after_seconds`). Gating maps that to vote **STALE** → message **“feed stale — not blocking”** — execution proceeds.

**Execution hook:** `apply_execution_lane_gating` runs at order time with live `board.sources` — only **BLOCK + OPPOSE** stops the ticket.

**Display:** `oi_decision_board_8510.build_track2_gating_panel` mirrors the same table in the UI (8600 lane gating panel).

---

## 5. App close / restart (09:15–15:30 IST)

**Orchestrator:** `bootstrap_all_strategies_on_open` in `resume_all3_8510.py` (called once per session from scanner worker).

### 5.1 Common rules

- **Touches while the app was down are not back-traded.** Recovery **replays completed candles only** to rebuild memory (arm, `away_seen`, fired keys). Any touch that fully happened on closed bars during downtime is marked **consumed** or **fired**, not executed retroactively.
- **Decision audit** records `ARM RESUMED` or `ARM RECOVERED` per lane with session day.
- **Open positions** remain in SQLite; on startup, **`sweep_open_positions`** can close them if spot already past target/SL/trail/EOD (“EXIT RECOVERED — feed gap”).

### 5.2 Prototype

| Situation | What happens |
|-----------|----------------|
| **ARM RESUMED** | SQLite `ema8_prototype_state` loaded (`_proto_arm_loaded_from_db`); valid `arm` for today → log **ARM RESUMED**, keep `direction`, `cross_e8`, `away_seen`, `sl_blocked_side`. Live ticks continue from **now**. |
| **ARM RECOVERED** | No valid persisted arm → `recover_missing_arm` walks **completed** 15m bars only: rebuilds cross, simulates away/touch/SL; may set `away_seen` true; if touch or SL already happened on closed bars, sets `sl_blocked_side` or **no arm** (no order). |
| **Dhan reconstruct path** | If persisted arm disagrees with session replay, `reconstruct_arms_on_startup` may prefer candle replay (ARM REBUILT / RESUMED confirmed by history). |
| **SL-blocked side** | Persisted `sl_blocked_side` survives restart; same side cannot arm until opposite 15m close clears block in evaluator. |
| **Open + trail** | Position rows unchanged; trail flags (`spot_trail_armed`) persist on position; sweep applies `prototype_trail_tick` when evaluating recovery exits. |

### 5.3 Reversal

| Situation | What happens |
|-----------|----------------|
| **ARM RESUMED** | MJ SQLite slice loaded: `reversal_arm`, `reversal_pre_arm_15m`, or fired keys → **ARM RESUMED**, audit row. |
| **ARM RECOVERED** | `recover_reversal_arm`: finds latest valid 4/8 cross on **closed** bars, checks wait/window; if touch happened on closed bars → set `reversal_fired_key` (no trade); else sets `reversal_arm` with `touch_ready` for **next live** dynamic touch. |
| **SL-blocked** | `reversal_sl_blocked_side` in MJ state blocks recovery arm for that side until cleared by session rules. |

### 5.4 1H Flagship

| Situation | What happens |
|-----------|----------------|
| **ARM RESUMED** | `flagship_resume` blob in MJ state with `armed: true` → **ARM RESUMED**, strategy_status `flagship_1h` → **ARMED**. |
| **ARM RECOVERED** | Last **closed** 15m bar scanned for PA pattern; if entry would have fired on that bar during downtime → `flagship_fired_key` (consumed); else `flagship_resume` armed for live evaluator. |
| **After 15:15** | Recovery does not arm new flagship setups (`no_entry_after`). |

### 5.5 Restart flow (decision tree)

```
Session open + first scanner loop
        │
        ├─ Persisted prototype arm in DB?
        │     YES → ARM RESUMED (all three lanes bootstrapped)
        │     NO  → Try Dhan session reconstruct
        │              ├─ Applied → prototype from replay; reversal/flagship bootstrap
        │              └─ Else → ARM RECOVERED per lane from completed candles
        │
        ├─ Run position exit sweep (targets / SL / trail / EOD vs live spot)
        │
        └─ Normal live evaluation (Prototype intrabar ~3s, Reversal dynamic touch, Flagship 15m cycle)
```

### 5.6 What is **not** restored as a trade signal

- Intrabar touches that occurred only while the terminal was offline (unless persisted arm already had `away_seen` and you get a **new** live touch).
- Reversal / flagship setups whose touch or trigger bar **fully completed** during downtime (marked fired/consumed).
- Historical MISSED entries are logged as audit/reconstruct messages, not filled orders.

---

## Quick reference — default numbers

| Parameter | Prototype | Reversal | Flagship |
|-----------|-----------|----------|----------|
| Spot target (pts) | 40 | 20 | 40 |
| Spot SL (pts) | 40 | 20 | 40 (doji cap 15) |
| Touch tol (pts) | 3 (0 slow) | 3 dynamic | zone/OR rules |
| Away before touch | 2 pts | wait 2 bars | PA + structure |
| No entry before | 09:30 | 09:30 | 09:30 |
| No entry after | 15:20 new | (evaluator) | 15:00 |
| EOD flat | 15:15 action; 15:20 monitor | lane rules | 15:20 |
| Min option prem | ₹200 (₹150 floor) | execution delta | contract path |

---

*Document generated for owner verification against cockpit settings and live behaviour. When JSON overrides defaults, the cockpit wins.*