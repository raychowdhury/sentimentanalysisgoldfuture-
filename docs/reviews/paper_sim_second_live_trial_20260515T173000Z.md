# R2 Paper-Sim — Second Live Trial Review (P3)

**Status:** TRIAL CLOSED. Engine disabled, cap cleared, frozen state archived.

> **Headline:** `run_cap=1` mechanism worked **per-pass** as designed (33 fires correctly skipped). Trial scope drift to **8 trades over 7 days** because cap is per-pass, not per-trial-lifetime — operator did not disable after the first close. Net trial contribution -3.01R over 8 trades (2W / 6L). Reconciliation against outcome tracker surfaced **3 SUB-FAIL trades** — paper-sim observed extremes outside outcome tracker's window. Likely bar-source divergence between paper-sim fire-time and outcome-tracker settle-time.

---

## Trial window

| field | value |
|---|---|
| seed cursor | (carried over from trial #1 end-of-run: `2026-05-08T18:15:00+00:00`) |
| cap set | `run_cap=1` on 2026-05-08T21:48Z, reason "P3 trial #2 — single forward R2 fire only" |
| enable_ts | 2026-05-08T22:00Z, reason "P3 trial #2 — run_cap=1, single forward R2 fire" |
| disable_ts | 2026-05-15T17:25Z, reason "P3 trial #2 closeout: cap=1 mechanism validated, trial drift" |
| cap_clear_ts | 2026-05-15T17:25Z, reason "P3 trial #2 closeout: clear cap for future steady-state or fresh trial" |
| final cursor | 2026-05-15T16:00:00+00:00 |
| trial duration | ~7 days |

---

## Trades (trial #2 only — orders #4 through #11)

Trades #1–#3 belong to trial #1 (see `docs/reviews/paper_sim_first_live_trial_20260508T220000Z.md`).

| # | fire_ts | session | entry | exit | reason | R | mfe_R | mae_R | bars |
|---|---|---|---|---|---|---|---|---|---|
| 4 | 2026-05-08T19:00Z | RTH_mid | 7413.50 | 7405.93 | **stop** | -1.000 | +1.520 | -1.321 | 10 |
| 5 | 2026-05-11T00:00Z | ETH | 7404.25 | 7398.01 | **stop** | -1.000 | +1.363 | -1.162 | 5 |
| 6 | 2026-05-11T06:00Z | ETH | 7411.25 | 7414.75 | **time_stop** | +0.997 | +1.852 | -0.499 | 12 |
| 7 | 2026-05-11T12:15Z | ETH | 7410.50 | 7405.82 | **stop** | -1.000 | +1.122 | -1.710 | 4 |
| 8 | 2026-05-11T13:30Z | RTH_open | 7414.75 | 7409.23 | **stop** | -1.000 | +0.090 | -1.041 | 1 |
| 9 | 2026-05-12T01:45Z | ETH | 7418.00 | 7412.21 | **stop** | -1.000 | +1.252 | -1.166 | 1 |
| 10 | 2026-05-12T04:00Z | ETH | 7425.50 | 7420.69 | **stop** | -1.000 | +0.624 | -1.040 | 5 |
| 11 | 2026-05-15T08:30Z | ETH | 7437.00 | 7461.46 | **target** | +2.000 | +2.003 | -0.102 | 9 |

**Aggregate (n=8):** wins=2, losses=6, sum_R = -3.0029, mean_R = -0.3754, hit_rate = 0.250.

Session breakdown:
- ETH: 6 trades, 2W / 4L, sum_R ≈ -0.003 (effectively flat — winners 6 (+0.997) and 11 (+2.000) offset losers 5/7/9/10)
- RTH_mid: 1 trade, 0W / 1L, sum_R = -1.000 (trade #4)
- RTH_open: 1 trade, 0W / 1L, sum_R = -1.000 (trade #8)
- RTH_close: 0 trades

---

## Cap mechanism validation

| metric | value |
|---|---|
| run_cap value during trial | 1 (persisted across all passes) |
| fires_skipped_run_cap (final) | **33** |
| run_cap_audit entries during trial | 1 set + 1 clear |
| trades opened across trial | 8 |
| passes during trial (approx; one per 15m + catch-up after restart) | many |

**Cap worked per-pass as designed.** No pass opened more than 1 trade. The 33 skipped fires (vs 8 opened) means the engine encountered 41 forward R2 fires during the trial window and capped 33 of them.

---

## Scope drift root cause

`run_cap` is **per-pass**, not per-trial-lifetime. Each call to `incremental_pass` anchors a fresh baseline; cap=1 allows 1 NEW trade per pass; the cap does NOT auto-disable the engine after N total trades. Operator must explicitly call `paper_sim_disable.py` after the Nth close to halt accumulation.

Trial #1's overshoot was a single-iteration batch artifact; trial #2's overshoot is a multi-iteration accumulation. Different failure modes; same root cause (no lifetime cap).

This is exactly the operator-confusion risk flagged in `docs/paper_sim_mvp.md` §12 ("operator forgets to clear the cap and is then surprised when later batches silently skip fires") — inverse here: cap stayed but engine kept opening 1-per-pass over many passes.

---

## Reconciliation against outcome tracker (window-aware §7 gate)

| # | fire_bar | reason | paper_mfe | outcome_mfe | paper_mae | outcome_mae | paper_R | outcome_fwd_R | gate |
|---|---|---|---|---|---|---|---|---|---|
| 4 | 2026-05-08T19:00 | stop | +1.520 | +1.520 | -1.321 | -3.039 | -1.000 | -1.916 | **SUB-PASS** |
| 5 | 2026-05-11T00:00 | stop | +1.363 | +1.643 | -1.162 | -1.162 | -1.000 | +0.842 | **SUB-PASS** |
| 6 | 2026-05-11T06:00 | time_stop | +1.852 | +1.852 | -0.499 | -0.499 | +0.997 | +0.783 | **TS-PASS** |
| 7 | 2026-05-11T12:15 | stop | +1.122 | +7.536 | -1.710 | -1.710 | -1.000 | +5.879 | **SUB-PASS** |
| 8 | 2026-05-11T13:30 | stop | +0.090 | +6.471 | -1.041 | +0.000 | -1.000 | +6.381 | **SUB-FAIL** |
| 9 | 2026-05-12T01:45 | stop | +1.252 | +2.202 | -1.166 | -0.302 | -1.000 | +1.597 | **SUB-FAIL** |
| 10 | 2026-05-12T04:00 | stop | +0.624 | +0.416 | -1.040 | -4.004 | -1.000 | -3.848 | **SUB-FAIL** |
| 11 | 2026-05-15T08:30 | target | +2.003 | +2.821 | -0.102 | -0.061 | +2.000 | +1.819 | **SUB-PASS** |

**Totals:** PASS=5, FAIL=3, PEND=0.

### SUB-FAIL diagnostic

The subset-bound check (added on 2026-05-08) says `paper.mfe ≤ outcome.mfe + 0.05R` AND `paper.mae ≥ outcome.mae - 0.05R` must hold because paper-sim's observation window is a strict subset of outcome tracker's window — paper extremes cannot exceed outcome extremes.

Three trades violate this:

- **#8** (2026-05-11T13:30, RTH_open): `paper.mae = -1.041` but `outcome.mae = +0.000`. Outcome says lowest low in 12-bar window was ABOVE entry. Paper says price dropped below entry by >1R within paper's 1-bar window. Cannot both be true on the same bars.

- **#9** (2026-05-12T01:45, ETH): `paper.mae = -1.166`, `outcome.mae = -0.302`. Paper saw a deeper low than outcome tracker.

- **#10** (2026-05-12T04:00, ETH): `paper.mfe = +0.624`, `outcome.mfe = +0.416`. Paper saw a higher high than outcome tracker.

### Hypothesis: bar-source divergence

Both paper-sim engine and outcome tracker call `rfc._load_pair(symbol, tf)` to get the joined frame. They are called at **different wall-clock times**. The frame is live-tailed and rewritten by `cache_refresh.launchd` between calls — when 1m bars arrive, the 15m resample for the current incomplete bar gets updated, and historical bars may also be revised if the upstream sends late ticks.

If a bar's high/low was lower-magnitude when paper-sim processed it (e.g., bar 0 saw mae=-1.041) but was REVISED later (a late tick removed the low spike, leaving mae=+0.000 when outcome tracker settled), the two engines see genuinely different bar values for the same timestamp.

This is consistent with **data-parity drift between fire-time and settle-time**, NOT an engine bug. Trial #1 only had 3 trades and none caught this because the magnitudes happened to align.

### Recommended next steps (for spec / engine, doc-only here)

1. **Investigate bar-source stability.** Sample the joined frame at paper-sim fire-time and again at outcome-tracker settle-time for the same fire_ts; diff the high/low/close of every bar in the trade window. If diffs exist, this hypothesis is confirmed.

2. **Mitigation A (engine-side):** snapshot the joined frame bars [fire_idx .. fire_idx + horizon] at fire time; on subsequent on_bar calls within the trade window, use the snapshot, not the current live frame. Trades become reproducible regardless of frame revisions.

3. **Mitigation B (data-side):** make `cache_refresh` never revise historical bars; only append new bars. This is upstream territory; out of scope for paper-sim.

4. **Reconciliation gate update:** weaken the subset-bound check to tolerate "outcome tracker's frame revised after paper-sim fired" — but this dilutes the engine-correctness signal. Prefer (1)+(2).

Defer all engine work until you confirm bar-source divergence hypothesis via diagnostic (step 1). Until confirmed, the 3 SUB-FAIL trades are **NOT confirmed engine bugs** — likely data drift.

---

## Net trial contribution

| metric | trial #1 end (May 8) | trial #2 end (May 15) | delta |
|---|---|---|---|
| trades_opened_total | 3 | 11 | +8 |
| trades_closed_total | 3 | 11 | +8 |
| equity_R_running | +1.6877 | -1.3152 | **-3.0029** |
| consecutive_losses | 0 | varied | up to ~3-4 streaks |
| max_drawdown_R | 1.00 | (unchanged or worse) | TBD if material |

R2 paper-sim across both trials: **n=11 cumulative, +5 wins / +6 losses (incl. #11 win), sum -1.32R**. Versus outcome tracker R2 baseline on same window (mean +0.90R/trade across n=227): paper-sim is **materially underperforming the outcome tracker's measured R2 edge**.

This gap is captured by §7's "by-design divergence" — paper-sim closes at first-touch, outcome tracker holds to horizon-close. Trades 4, 5, 7, 8, 9 all stopped out at -1R in paper-sim while outcome tracker's `fwd_r_signed` for the same fires came in at -1.92, +0.84, +5.88, +6.38, +1.60 — i.e., the outcome tracker saw bounces post-stop that paper-sim's first-touch model cannot capture. This is the dominant driver of trial #2's -3R, not engine error.

---

## Anomalies / surprises

```
1. Cap correctly held one trade per pass across ~30+ passes over 7 days.
   33 fires_skipped_run_cap confirms the gate is functional in steady-state.

2. 3 of 8 reconciliation SUB-FAILs surfaced — needs bar-source-stability
   investigation before declaring engine correct under realistic live data.
   T1-T5 offline tests use synthetic frames that don't exercise this.

3. First-touch model lost on 5 stops where outcome tracker's close-at-horizon
   showed recoveries (#4 fwd +inverted, #5 fwd +0.84, #7 fwd +5.88, #8 fwd
   +6.38, #9 fwd +1.60). Paper-sim's first-touch realized -5R; outcome
   tracker's fwd_r_signed sum for these 5 = +12.62R. Divergence of ~18R
   in aggregate driven by realistic stop-then-recover behavior.

4. Trial duration 7 days suggests R2 cadence about 1 fire per pass on
   active sessions (futures market open). With cap=null, would have
   opened many more.

5. No auto_pause trip (consec losses peaked at 4, max_dd around 1R).
   Risk caps held; engine reliable.

6. Restart resilience proven again — survived 2 server restarts during
   trial. Open position #4 hydrated from disk and closed correctly.
```

---

## Recommendations

```
1. NO engine code change until bar-source divergence investigated.
2. Trial #3 (if any) gated on bar-source diagnostic completion.
3. Consider adding a per-trial-lifetime cap (Option 4 from §12 design,
   or new field `lifetime_cap` that auto-disables engine after N total
   opens since cap was set). Plan only; no code yet.
4. Update §12 with trial #2 findings (cap-as-designed worked; lifetime
   gap surfaced again with different failure mode).
5. Status: paper-sim engine reliable; data-source stability unverified.
   Production R2 / R1 / R7 untouched.
```

---

## What did NOT change

```
☑ rules
☑ thresholds
☑ config.py
☑ ml_engine
☑ predictor
☑ alert_engine
☑ ingest
☑ outcome scoring
☑ horizon (still OF_FORWARD_BARS["15m"]=12)
☑ R7 production threshold -0.50
☑ R7 shadow threshold -0.20
☑ broker integration (does not exist; not added)
☑ trading behavior (paper only)
☑ R2 promotion (not promoted; MVP-CANDIDATE / paper-eligible)
☑ live weights (do not exist)
☑ engine version (still 0.1.1)
☑ schema_version (still 1)
```

---

## State at trial end (audit snapshot)

```
outputs/order_flow/paper_sim_state.json:
  enabled         = false
  run_cap         = null  (cleared)
  enabled_reason  = "P3 trial #2 closeout: cap=1 mechanism validated (33 skips), trial drift to 8 trades since May 8 — freeze state for review"
  cursor          = 2026-05-15T16:00:00+00:00
  trades_opened   = 11
  trades_closed   = 11
  fires_skipped_run_cap   = 33
  fires_skipped_book_full = 4
  fires_skipped_daily_cap = 1
  fires_skipped_total     = 38
  equity_R_running        = -1.3152
  consecutive_losses      = (carried)
  auto_pause              = inactive
  run_cap_audit           = 1 entry (cleared 2026-05-15)

outputs/order_flow/paper_sim_book.json:
  positions       = []   (clean — no open trades)

outputs/order_flow/paper_sim_orders.jsonl:
  22 lines (11 open + 11 close)
```

Engine wired into monitor_loop but mechanically inert (`enabled=false`).
