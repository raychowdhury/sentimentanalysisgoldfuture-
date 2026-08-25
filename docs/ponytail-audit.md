# Ponytail audit — repo-wide over-engineering scan

Run: 2026-08-25 · scope: 219 Python files / 40,584 lines + 13 templates / 19,666 lines.
Scope is over-engineering and duplication only. Correctness, security, and performance are
out of scope — see the tail of this doc for what got routed elsewhere.

Tags: `delete:` dead weight · `stdlib:` hand-rolled stdlib · `native:` platform already does it ·
`yagni:` abstraction/config nobody needs · `shrink:` same logic, fewer lines.

## Findings, biggest cut first

1. ~~`delete:` four backup files committed to git. Nothing — git is the backup. `-4,157 lines`~~
   **APPLIED** — untracked (left on disk) and added to `.gitignore`, along with 14 further
   `*.parquet.stale_*` snapshots the first pass missed: 19 files, 4,157 lines + 172 KB out of
   the tree. `PROJECT_STATE.md` and `RUNBOOK.md` updated where they referenced them.
   `templates/realflow_diagnostic.html.pre-checkpoints-20260501T191441Z` (1,321),
   `templates/realflow_diagnostic.html.pre-redesign-20260501T183358Z` (1,344),
   `order_flow_engine/src/dashboard.py.pre-checkpoints-20260501T191441Z` (1,190),
   `scripts/health_monitor.py.pre-checkpoints-20260501T191441Z` (302),
   plus `order_flow_engine/data/processed/ESM6_15m_realflow_history.parquet.bak` (58 KB).

2. `shrink:` `gold-autoResearch/` and `stocks-autoResearch/` are the same pipeline copy-pasted.
   657 byte-identical non-blank lines across 11 file pairs. One `autoresearch/` package
   parameterised by asset; keep only what genuinely diverges. `-550 lines`
   Worst offenders: `agents/meta_optimizer.py` (121 identical), `agents/orchestrator.py` (113),
   `models/model_registry.py` (89), `agents/training_agent.py` (67), `api.py` (65).

3. `shrink:` `_atr` is defined **8 times**, `_rsi` 3 times, `_ema` twice — and
   `market/indicators.py` already exists to hold them. The three `ml_engine` copies are
   byte-identical to each other; both `_rsi` copies are byte-identical. Hoist to one
   indicators module, import it. `-90 lines`
   `ml_engine/features/builder.py:13`, `ml_engine/labels/path_builder.py:22`,
   `ml_engine/labels/builder.py:17`, `carver/engine.py:222`,
   `gold-autoResearch/data/pipeline.py:142`, `order_flow_engine/src/feature_engineering.py:103`,
   `order_flow_engine/src/realtime_databento_live.py:123`, `market/indicators.py:30`.

4. `shrink:` five `scripts/paper_sim_*.py` CLIs share ~189 lines of identical arg-parsing,
   state-loading and printing boilerplate; `enable.py` and `disable.py` differ mainly by one
   boolean. One `paper_sim_ctl.py` with a subcommand, or a shared `_paper_sim_cli.py`. `-140 lines`
   `scripts/paper_sim_{enable,disable,close,seed_cursor,set_run_cap}.py`

5. `shrink:` `_atomic_write_json` and `_now_iso` are byte-identical across 6 files each
   (84 lines total), while `utils/io_helpers.py:save_json` already covers the non-atomic case.
   Add `atomic_write_json` + `now_iso` there and import. `-70 lines`
   `scripts/paper_sim_{seed_cursor,set_run_cap,enable,disable,close}.py`,
   `order_flow_engine/src/paper_sim_engine.py`, `order_flow_engine/src/realflow_outcome_tracker.py`

6. **APPLIED** — `delete:` two unused dependencies. `accelerate` — zero imports, zero `device_map` use.
   `openpyxl` — zero imports, zero `.xlsx`/`to_excel`/`read_excel` anywhere. `-2 deps`
   (`pyarrow` looks unused by grep but backs 44 parquet calls through pandas — keep it.)
   `requirements.txt`

7. `yagni:` nine `trading_platform/` modules hardcode `Path("/Users/ray/Dev/Sentiment analysis projtect")`
   (typo included). One `PROJECT_ROOT = Path(__file__).resolve().parents[1]` in a shared module. `-8 lines`
   `trading_platform/{audit,dashboard,signal_consumer,oms,risk,positions,strategy_registry}.py`,
   `scripts/{live_sdk_watchdog,health_monitor}.py`

8. `shrink:` 13 templates, zero `{% extends %}`. Nine carry their own drifted `:root` palette
   and every one re-inlines its own head and `<style>`. A `_base.html` removes 103 literally
   duplicated CSS lines and stops the palettes drifting further. `-103 lines`
   `templates/*.html` (only `_ticker_tape.html` is shared today, via 3 `{% include %}`)

9. `stdlib:` `utils/logger.py:setup_logger` is a 19-line reimplementation of
   `logging.basicConfig(format=…, datefmt=…)` called once at entry plus
   `logging.getLogger(__name__)` — which 28 call sites already use directly. `-19 lines`
   (74 callers, so this is the one finding with real churn; batch it or skip it.)

10. `stdlib:` `percentiles()` hand-rolls a sorted-index lookup with numpy installed.
    `np.percentile(values, [p*100 for p in pcts])`. `-11 → -3 lines`
    `scripts/r7_shadow_vs_production_report.py:80`

11. `stdlib:` `audit.tail(n)` reads the whole JSONL into a list, then slices the last n.
    `collections.deque(f, maxlen=n)`. `-8 lines`
    `trading_platform/audit.py:29`

12. `yagni:` `gold-autoResearch/agents/data_agent.py` — 24 lines, `async def` that awaits
    nothing, wrapping one call to `build_feature_matrix`. Inline it into the orchestrator. `-20 lines`
    (`stocks-autoResearch/agents/data_agent.py` is the same file, 23 lines.)

13. `shrink:` `_rolling_sharpe` defined twice in one file — module-level at :413 and again
    nested at :596 with different windows. One function, window as an argument. `-6 lines`
    `carver/engine.py`

14. `yagni:` `stocks/stock_queries.py` — a 21-line module whose entire body is a three-element
    f-string list, with one importer. Inline into `stocks/stock_pipeline.py`. `-18 lines`

## Operator call: finished experiments

These are documented one-shot tools, not dead imports — but they read as completed
experiments whose results are already written up in `docs/reviews/`. Delete if the numbers
are banked; they are recoverable from git either way. `-2,234 lines if cut`

- `order_flow_engine/src/realflow_denominator_test.py` (437)
- `order_flow_engine/src/realflow_threshold_sweep.py` (353)
- `order_flow_engine/src/realflow_r7_sweep.py` (265)
- `scripts/validate_chatgpt_response.py` (534), `scripts/update_chatgpt_brief.py` (342),
  `scripts/ask_chatgpt_review.py` (303) — a three-script external-review loop, one doc ref each
- `scripts/{threshold_retune,vol_forecast_now,train_vol_forecast}.py` (279) — zero doc refs

## net: -5,196 lines, -2 deps. -7,430 lines if the finished experiments go too.

**Applied so far: findings 1 and 6** — 4,157 lines + 172 KB untracked, 2 deps dropped.
Findings 2-5 and 7-14 (-1,039 lines) are still open and touch live code; they want their own
reviewed passes rather than one sweep.

## Routed out of scope

Not over-engineering — these belong in a correctness review, not here:

- 113 bare `except:` / `except Exception:` handlers, 46 of them `except: pass`.
- `numpy` is imported in 56 files but absent from `requirements.txt` (transitive via pandas).
