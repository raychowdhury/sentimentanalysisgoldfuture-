"""
Carver futures strategy registry.

34 units extracted from Robert Carver's *Advanced Futures Trading Strategies*:
30 numbered strategies (S01–S30) + 4 operational tactics (T01–T04).

Structure is cumulative: many later strategies (S12, S14, S15, S16, S17)
are overlays on earlier ones — flagged via the `overlay_of` field.

Priority tiers reflect normalized ranking (lower = build first):
  1 ops tactics (plumbing)
  2 trend + carry hybrid
  3 risk-targeted core
  4 trend
  5 carry
  6 cross-sectional / factor
  7 relative-value spreads
  8 fast mean reversion (deferred — Carver 2025 correction)
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Literal

Horizon  = Literal["short", "medium", "long", "cross-horizon"]
Status   = Literal["implemented", "stub", "deferred"]
Family   = Literal[
    "ops",
    "risk_core",
    "trend",
    "carry",
    "trend_carry",
    "cross_sectional",
    "optimizer",
    "mean_reversion",
    "relative_value",
]

FAMILY_LABELS: dict[str, str] = {
    "ops":             "Operational Tactics",
    "risk_core":       "Risk-Targeted Beta Core",
    "trend":           "Trend Family",
    "carry":           "Carry Family",
    "trend_carry":     "Trend + Carry Hybrid",
    "cross_sectional": "Cross-Sectional / Factor",
    "optimizer":       "Dynamic Optimizer",
    "mean_reversion":  "Fast Mean Reversion",
    "relative_value":  "Relative Value",
}

FAMILY_TIER: dict[str, int] = {
    "ops":             1,
    "trend_carry":     2,
    "risk_core":       3,
    "trend":           4,
    "carry":           5,
    "cross_sectional": 6,
    "optimizer":       6,
    "relative_value":  7,
    "mean_reversion":  8,
}


@dataclass(frozen=True)
class StrategyUnit:
    id:           str
    name:         str
    family:       Family
    horizon:      Horizon
    description:  str
    status:       Status = "stub"
    overlay_of:   tuple[str, ...] = field(default_factory=tuple)
    note:         str = ""

    @property
    def tier(self) -> int:
        return FAMILY_TIER[self.family]

    @property
    def family_label(self) -> str:
        return FAMILY_LABELS[self.family]

    @property
    def is_overlay(self) -> bool:
        return bool(self.overlay_of)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["tier"]         = self.tier
        d["family_label"] = self.family_label
        d["is_overlay"]   = self.is_overlay
        d["overlay_of"]   = list(self.overlay_of)
        return d


# ─── 30 strategies + 4 tactics ───────────────────────────────────────────────

REGISTRY: tuple[StrategyUnit, ...] = (
    # Risk-targeted beta core ────────────────────────────────────────────────
    StrategyUnit("S01", "Risk Targeted Position Sizing", "risk_core", "long",
                 "Size each contract from capital × risk target ÷ instrument volatility.",
                 status="implemented"),
    StrategyUnit("S02", "Volatility Targeting", "risk_core", "long",
                 "Scale exposure dynamically so realized vol tracks target."),
    StrategyUnit("S03", "Diversified Futures Portfolio", "risk_core", "long",
                 "Multi-instrument portfolio with per-instrument variable-risk sizing."),
    StrategyUnit("S04", "Forecast Scaling / Risk Normalization", "risk_core", "long",
                 "Normalize forecasts to a common scale across instruments and rules."),

    # Trend family ───────────────────────────────────────────────────────────
    StrategyUnit("S05", "Fast EWMAC Trend", "trend", "medium",
                 "EWMAC(16,64) — exponentially weighted moving average crossover.",
                 status="implemented"),
    StrategyUnit("S06", "Medium EWMAC Trend", "trend", "medium",
                 "EWMAC(32,128) — slower crossover capturing multi-week trends.",
                 status="implemented"),
    StrategyUnit("S07", "Slow EWMAC Trend", "trend", "long",
                 "EWMAC(64,256) — slowest crossover, multi-month trend capture.",
                 status="implemented"),
    StrategyUnit("S08", "Multi-Speed EWMAC Stack", "trend", "medium",
                 "Stack fast + medium + slow EWMAC rules with equal weights.",
                 status="implemented"),
    StrategyUnit("S09", "Trend Forecast Combination", "trend", "medium",
                 "Forecast-combination engine across EWMAC speeds with FDM scaling.",
                 status="implemented"),
    StrategyUnit("S12", "Trend Overlay / Filter", "trend", "medium",
                 "Reversal-aware overlay — reduce trend forecast when reversal probable.",
                 overlay_of=("S05", "S06", "S07", "S08", "S09")),
    StrategyUnit("S14", "Trend Regime Adjustment", "trend", "medium",
                 "Use synthetic spot price as EWMAC input — separates trend from carry.",
                 overlay_of=("S05", "S06", "S07", "S08", "S09")),
    StrategyUnit("S17", "Trend with Volatility Overlay", "trend", "medium",
                 "Vol-normalized price series as EWMAC input.",
                 overlay_of=("S09",)),
    StrategyUnit("S18", "Trend with Diversification Overlay", "trend", "medium",
                 "Asset-class-level latent trend from normalized prices.",
                 overlay_of=("S17",)),
    StrategyUnit("S21", "Trend with Dynamic Forecast Scaling", "trend", "medium",
                 "Breakout-style forecast: position relative to recent range."),
    StrategyUnit("S23", "Trend Portfolio Overlay", "trend", "medium",
                 "Acceleration overlay — rate of change in trend forecast.",
                 overlay_of=("S09",)),

    # Carry family ───────────────────────────────────────────────────────────
    StrategyUnit("S10", "Futures Carry / Curve Premium", "carry", "medium",
                 "Forecast = (near − far) / volatility, scaled to common forecast scale."),
    StrategyUnit("S15", "Carry Overlay", "carry", "medium",
                 "Accurate carry — adjust raw carry for seasonality and curve shape.",
                 overlay_of=("S10",)),
    StrategyUnit("S20", "Multi-Market Carry", "carry", "medium",
                 "Cross-sectional carry within asset class — relative carry ranking."),

    # Trend + carry hybrid ───────────────────────────────────────────────────
    StrategyUnit("S11", "Trend + Carry Combined Forecast", "trend_carry", "medium",
                 "Weighted average of trend and carry forecasts on common scale."),
    StrategyUnit("S13", "Trend + Carry Regime Overlay", "trend_carry", "medium",
                 "Modulate combined forecast strength by volatility regime.",
                 overlay_of=("S11",)),
    StrategyUnit("S16", "Adaptive Trend + Carry Weights", "trend_carry", "medium",
                 "Tactically vary weights between trend and carry sleeves.",
                 overlay_of=("S11",)),

    # Cross-sectional / factor ───────────────────────────────────────────────
    StrategyUnit("S19", "Cross-Sectional Momentum", "cross_sectional", "medium",
                 "Long relative winners, short losers within asset class."),
    StrategyUnit("S22", "Slow Value / Relative Value Factor", "cross_sectional", "long",
                 "5-year relative underperformance long / outperformance short."),
    StrategyUnit("S24", "Skew / Asymmetry Factor", "cross_sectional", "long",
                 "Buy negative-skew assets, short positive-skew — niche evidence base."),

    # Dynamic optimizer ──────────────────────────────────────────────────────
    StrategyUnit("S25", "Dynamic Capital-Constrained Optimizer", "optimizer",
                 "cross-horizon",
                 "Integer-position optimizer approximating ideal portfolio under capital limits."),

    # Fast mean reversion — DEFERRED ─────────────────────────────────────────
    StrategyUnit("S26", "Fast Mean Reversion 1", "mean_reversion", "short",
                 "Fast mean-reverting forecast over hours-to-days.",
                 status="deferred",
                 note="Carver 2025 correction: backtest error; does not work as specified."),
    StrategyUnit("S27", "Fast Mean Reversion 2", "mean_reversion", "short",
                 "Trend-aligned MR with vol throttle — 'safer' variant.",
                 status="deferred",
                 note="Carver 2025 correction: backtest error; does not work as specified."),

    # Relative value ─────────────────────────────────────────────────────────
    StrategyUnit("S28", "Calendar Spread", "relative_value", "medium",
                 "Pairs of instruments traded as relative-value spreads."),
    StrategyUnit("S29", "Inter-Market Spread", "relative_value", "medium",
                 "Triplets — one instrument against two others (butterfly-like)."),
    StrategyUnit("S30", "Triplet / Relative Value Basket", "relative_value", "medium",
                 "Calendar spreads and triplets across expiries of same instrument."),

    # Operational tactics ────────────────────────────────────────────────────
    StrategyUnit("T01", "Contract Rolling", "ops", "cross-horizon",
                 "Expiry selection, roll calendar, spread-execution policy.",
                 status="implemented"),
    StrategyUnit("T02", "Execution / Slippage / Costs", "ops", "cross-horizon",
                 "Cost-aware execution: spreads, commissions, implementation shortfall.",
                 status="implemented"),
    StrategyUnit("T03", "Cash and Margin Management", "ops", "cross-horizon",
                 "Free-cash policy, margin headroom, compounding rules.",
                 status="implemented"),
    StrategyUnit("T04", "Portfolio Risk Controls", "ops", "cross-horizon",
                 "Enterprise risk process: vol caps, margin escalation, trim protocol.",
                 status="implemented"),
)


REGISTRY_BY_ID: dict[str, StrategyUnit] = {u.id: u for u in REGISTRY}


def all_units() -> list[StrategyUnit]:
    return list(REGISTRY)


def by_id(uid: str) -> StrategyUnit | None:
    return REGISTRY_BY_ID.get(uid)


def by_family() -> dict[str, list[StrategyUnit]]:
    out: dict[str, list[StrategyUnit]] = {k: [] for k in FAMILY_LABELS}
    for u in REGISTRY:
        out[u.family].append(u)
    return out


def families_in_tier_order() -> list[str]:
    return sorted(FAMILY_LABELS.keys(), key=lambda f: FAMILY_TIER[f])
