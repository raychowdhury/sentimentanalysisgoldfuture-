# NewsSentimentScanner + Order-Flow + Carver

Local single-host system for discretionary futures trading support. Four cooperating subsystems share a Flask dashboard at `:5001`: a gold sentiment/bias engine (root), an ES order-flow monitor (`order_flow_engine/`), a Carver futures strategy pager (`carver/`), and an ML training pipeline (`ml_engine/`).

## Language

### Outputs and alerts

**Bias**:
Directional output (`BUY` / `SELL` / `NEUTRAL`) produced by the NewsSentimentScanner combining sentiment scores with market factors. Emitted per run by `signals/signal_engine.py::run()`.
_Avoid_: signal, sentiment signal, directional signal.

**Strategy Fire**:
A Carver strategy crossing its entry threshold and emitting a trade alert (typically posted to Telegram via `carver/telegram_signal.py`). One per strategy per fire.
_Avoid_: Carver signal, strategy signal, pager alert.

**Rule Fire**:
An order-flow rule (R1–R7) hitting its configured threshold on the live ESM6 bar stream and being recorded by `order_flow_engine`. Does not place trades.
_Avoid_: order-flow signal, OF signal, fire (without qualifier).

### Carver pager

**Strategy**:
A Carver P&L-generating rule (trend, carry, risk-targeted core, etc.) identified by an `S##` prefix (S01–S30). Produces forecasts, positions, and Strategy Fires. Lives in `carver/registry.py` REGISTRY.
_Avoid_: rule (clashes with Rule Fire), system, model.

**Tactic**:
A Carver operational plumbing unit identified by a `T##` prefix (T01–T04), in the `ops` family. Supports Strategies but generates no P&L on its own.
_Avoid_: tool, helper.

**Family**:
The grouping a Strategy or Tactic belongs to: `ops`, `risk_core`, `trend`, `carry`, `trend_carry`, `cross_sectional`, `optimizer`, `mean_reversion`, `relative_value`. Drives the tier order in `FAMILY_TIER`.
_Avoid_: group, category.

**Horizon**:
Expected hold-time bucket for a Strategy: `short`, `medium`, `long`, or `cross-horizon`. Independent of NSS's Day/Swing modes — those describe the *NSS pipeline profile*, not a Carver strategy hold time.
_Avoid_: timeframe (in Carver context), duration.

**Overlay**:
A Strategy that modifies the position produced by one or more other Strategies rather than standing alone. Declared via the `overlay_of` tuple on `StrategyUnit`.
_Avoid_: extension, modifier.

**Forecast**:
Carver-specific term for a Strategy's raw signal after scaling and capping to the range ±20 (`FORECAST_CAP=20`). Divided by `FORECAST_SCALE=10` to convert to a target position. Not a "prediction" in the everyday sense.
_Avoid_: prediction, score (in Carver context).

### Order-flow engine

**Rule**:
An OFE pattern detector indexed `R1`–`R7` in `order_flow_engine/src/rule_engine.py`. Each fires when its threshold is crossed on the current bar. Distinct from a Carver **Strategy**: a Rule scores a single-bar order-flow pattern; a Strategy produces ongoing positions.
_Avoid_: pattern, signal, OFE strategy.

**Delta**:
Per-bar `buy_vol − sell_vol`. In Proxy mode derived from candle shape (Close Location Value, Lee-Ready fallback); in Real mode summed from tick-level bid/ask aggressor classification.
_Avoid_: order-flow delta (redundant), net flow.

**CVD**:
Cumulative Volume Delta — running sum of Delta. `cvd_z` is its rolling z-score, used by R7's price-vs-CVD correlation rule.
_Avoid_: cumulative delta (use the acronym).

**Absorption**:
Pattern (R3, R4) and OFE Label (`buyer_absorption`, `seller_absorption`) where heavy directional volume hits a level but price fails to follow through. Interpreted as the other side absorbing the aggression.
_Avoid_: stall, exhaustion.

**Trap**:
Pattern (R5, R6) and OFE Label (`bullish_trap`, `bearish_trap`) where price pokes outside a prior range and closes back inside. Interpreted as a failed breakout.
_Avoid_: fakeout, false breakout.

**Proxy mode**:
OFE execution path where buy/sell volume is *estimated* from OHLCV candle shape because tick data is unavailable. Always present; thresholds tuned independently (e.g. `RULE_DELTA_DOMINANCE = 0.30`). Carried on each output as `data_quality.proxy_mode`.
_Avoid_: OHLCV mode (less precise).

**Real mode**:
OFE execution path using tick-level bid/ask sizes (Databento feed) to compute Delta directly. Activated per-bar when feed data is present (`bar_proxy_mode` column). Uses its own threshold set (`RULE_DELTA_DOMINANCE_REAL` etc., currently in Phase 2A calibration — see `PROJECT_STATE.md` for live values).
_Avoid_: tick mode (legacy name still in README), live mode.

**Shadow mode**:
A Rule variant that records what it *would* have fired without surfacing alerts in production. Currently used to evaluate alternative R7 thresholds. See `realflow_r7_shadow.py`.
_Avoid_: dry-run, ghost mode.

**OFE Label** (a.k.a. *outcome label*):
The supervised classifier output for an OFE bar. One of: `normal_behavior`, `buyer_absorption`, `seller_absorption`, `bullish_trap`, `bearish_trap`, `possible_reversal`. Distinct from ml_engine "labels" (training targets).
_Avoid_: outcome (alone), tag.

### NSS scoring and inputs

**Day mode** (a.k.a. day profile):
NSS pipeline profile tuned for intraday horizons: 30-day lookback, 5/13 EMAs, 1-day return window, 1:1.5 minimum RR, tighter ATR stop, event-blackout gate ON, COT contrarian OFF. Lives in `config.TIMEFRAME_PROFILES["day"]`.
_Avoid_: intraday mode (use this term instead).

**Swing mode** (a.k.a. swing profile):
NSS pipeline profile tuned for position trading: 90-day lookback, 20/50 EMAs, 5-day return window, 1:3 minimum RR, 60-bar max hold, event-blackout gate OFF, COT contrarian ON. Lives in `config.TIMEFRAME_PROFILES["swing"]`.
_Avoid_: position mode, long-term mode.

**Veto**:
A scoring rule in NSS that overrides a directional Bias when contradictory factors are present (e.g. sentiment says BUY but DXY and yields both strong). Implemented in `signals/signal_engine.py::_veto`. Vetoed runs emit `NEUTRAL` plus a reasoning entry naming the contradiction.
_Avoid_: filter, block.

**Trade Setup**:
NSS output describing a tradeable plan derived from a non-NEUTRAL Bias: entry price, stop-loss, take-profit, and the computed RR. Subject to a `MIN_RR` floor (3.0 for swing, 1.5 for day). When RR fails, the Setup is suppressed and reasoning notes "RR below minimum".
_Avoid_: trade plan, setup levels.

**Real yield gate**:
NSS scoring rule using the *real* 10-year Treasury yield (FRED `DFII10`) in place of the nominal 10Y. Improved Day mode expectancy by ~30% in backtest; mixed for Swing. Sourced from FRED CSV endpoint (no API key required).
_Avoid_: yield gate (ambiguous with nominal), DFII10 rule.

**Event blackout gate**:
NSS scoring rule that suppresses a Bias if a high-impact USD economic event falls within ±1 trading day. ON for Day mode (boosts expectancy +50%, cuts DD -65%); OFF for Swing mode (clipped expectancy -0.06R because swing trades hold weeks).
_Avoid_: event filter, news blackout.

**COT contrarian factor**:
NSS scoring rule fading the CFTC Commitment-of-Traders managed-money net z-score. When MM positioning is extreme long, the factor leans short, and vice versa. ON for Swing (weekly cadence matches swing hold horizon); OFF for Day (weekly stale for daily signal).
_Avoid_: COT factor (ambiguous direction), positioning factor.

### ml_engine

**ml_engine Label**:
The supervised training target for the ml_engine classifier, produced by triple-barrier labeling: `TP_ATR_MULT × ATR` vs `SL_ATR_MULT × ATR` over `HORIZON_BARS` forward. Binary per side (`long.xgb`, `short.xgb`). Distinct from **OFE Label** (a classifier *output*, not a target).
_Avoid_: target (alone), y, outcome.

**ml_engine Horizon**:
The forward bar count over which ml_engine evaluates a label or makes a prediction. Configured via `HORIZON_BARS` in `ml_engine/config.py`. Distinct from **Carver Horizon** (hold-time bucket on a Strategy: short/medium/long).
_Avoid_: lookahead (use this term instead), prediction window.

### Flagged ambiguities

- **"Signal"** — historically used for all three of Bias, Strategy Fire, and Rule Fire. File names and some legacy code still use it. In new docs, issues, PRs, and commit messages: pick the specific term above. The word "signal" alone is banned in new prose.
- **"Label"** — two meanings: **OFE Label** (classifier output for an order-flow bar) vs **ml_engine Label** (supervised training target). Always qualify with the subsystem prefix.
- **"Horizon"** — two meanings: **Carver Horizon** (Strategy hold-time bucket: short/medium/long) vs **ml_engine Horizon** (`HORIZON_BARS` forward prediction window). Always qualify with the subsystem prefix.
- **"Phase 2A", "KEEP/WARN/STAY-SHADOW"** — operational calibration state, not glossary terms. Lives in `PROJECT_STATE.md` and changes as research advances.

## Example dialogue

> **Dev**: The dashboard fired three things on the same ES bar this morning — what do I actually look at?
>
> **Trader**: Different subsystems. The NSS run produced a `BUY` **Bias** with a **Trade Setup** at 5240/5232/5260. That's swing — **Swing mode**, 1:3 RR. Carver's S05 Fast EWMAC also crossed and posted a **Strategy Fire** to Telegram. The order-flow alert is a **Rule Fire** — R3 absorption near resistance. Three separate inputs, not three confirmations of the same thing.
>
> **Dev**: R3 means absorption — so the OFE label was `buyer_absorption`?
>
> **Trader**: That's the OFE Label, yes. Don't confuse with ml_engine **Labels** — those are the triple-barrier training targets, not classifier outputs. Different subsystem.
>
> **Dev**: Got it. Why didn't the Real yield gate or COT factor flip the Bias to NEUTRAL?
>
> **Trader**: Real yields dropped 4 bps, that's bullish gold. COT showed managed money still net short — contrarian factor leans long. Both agreed with sentiment. If they'd disagreed strongly the **Veto** would have downgraded to NEUTRAL and the Trade Setup wouldn't have rendered.
>
> **Dev**: And the OFE rule — that uses Real mode now?
>
> **Trader**: Per-bar. Look at `bar_proxy_mode` — if Databento tick data is live for that bar it's Real, otherwise Proxy. R3 threshold is `0.20` on the Real path right now, that's Phase 2A calibration. The Proxy threshold is `0.50`. Same rule, different code path.
>
> **Dev**: One last thing — Carver says S05 is "medium horizon" but ml_engine config says HORIZON_BARS is 24. Same horizon?
>
> **Trader**: No. Carver **Horizon** = expected hold-time bucket (medium ≈ weeks). ml_engine **Horizon** = the forward-bar prediction window. Unrelated. The shared word is unfortunate — always qualify which subsystem.
