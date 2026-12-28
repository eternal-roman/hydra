#!/usr/bin/env python3
"""
HYDRA Engine — Hyper-adaptive Dynamic Regime-switching Universal Agent
Core strategy engine: indicators, regime detection, signal generation, position sizing.
Portable pure-Python. No dependencies beyond standard library + json.

Decision clock: the daily trend (docs/TRADE_PLAN.md). With 210 completed daily
closes an engine is long while the ensemble score is >= 0.6 and flat otherwise,
vol-targeted and re-sized every 30 days. Hourly signals are context: they trade
only while the daily series is warming up, and only if intraday_entries is on.

Usage:
    from hydra_engine import HydraEngine
    engine = HydraEngine()
    engine.ingest_candle({"open": 95000, "high": 95500, "low": 94500, "close": 95200, "volume": 150})
    state = engine.tick()
    print(state)  # {'regime': 'RANGING', 'strategy': 'MEAN_REVERSION', 'signal': {...}, ...}
"""

import math
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

# pair_registry is pure stdlib (dataclasses/typing only); importing it
# does NOT violate the engine's "no numpy/pandas" isolation rule.
from hydra_pair_registry import STABLE_QUOTES, default_registry

# ═══════════════════════════════════════════════════════════════
# ENUMS
# ═══════════════════════════════════════════════════════════════


class Regime(str, Enum):
    TREND_UP = "TREND_UP"
    TREND_DOWN = "TREND_DOWN"
    RANGING = "RANGING"
    VOLATILE = "VOLATILE"


class Strategy(str, Enum):
    MOMENTUM = "MOMENTUM"
    MEAN_REVERSION = "MEAN_REVERSION"
    GRID = "GRID"
    DEFENSIVE = "DEFENSIVE"
    TREND = "TREND"  # daily ensemble; the only strategy that trades once warm


class SignalAction(str, Enum):
    BUY = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


# ═══════════════════════════════════════════════════════════════
# DATA CLASSES
# ═══════════════════════════════════════════════════════════════


@dataclass
class Candle:
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp: float = field(default_factory=time.time)


@dataclass
class Signal:
    action: SignalAction
    confidence: float
    reason: str
    strategy: Strategy
    indicators: Dict[str, float] = field(default_factory=dict)


@dataclass
class Trade:
    action: str  # BUY or SELL
    asset: str
    price: float
    amount: float
    value: float
    reason: str
    confidence: float
    strategy: str
    timestamp: float = field(default_factory=time.time)
    profit: Optional[float] = None
    params_at_entry: Optional[Dict[str, float]] = None


@dataclass
class Position:
    asset: str
    size: float = 0.0
    avg_entry: float = 0.0
    unrealized_pnl: float = 0.0
    params_at_entry: Optional[Dict[str, float]] = None
    realized_pnl: float = 0.0  # Accumulated profit across partial sells of this position

    def update_pnl(self, current_price: float):
        if self.size > 0:
            self.unrealized_pnl = (current_price - self.avg_entry) * self.size
        else:
            self.unrealized_pnl = 0.0


# ═══════════════════════════════════════════════════════════════
# INDICATORS (Pure Python, no pandas/numpy)
# ═══════════════════════════════════════════════════════════════


class Indicators:
    """All indicator calculations. Input: list of floats. Output: float."""

    @staticmethod
    def ema(prices: List[float], period: int) -> float:
        """Exponential Moving Average."""
        if len(prices) < period:
            return prices[-1] if prices else 0.0
        k = 2.0 / (period + 1)
        ema_val = sum(prices[:period]) / period
        for i in range(period, len(prices)):
            ema_val = prices[i] * k + ema_val * (1 - k)
        return ema_val

    @staticmethod
    def sma(prices: List[float], period: int) -> float:
        """Simple Moving Average."""
        if len(prices) < period:
            return prices[-1] if prices else 0.0
        return sum(prices[-period:]) / period

    @staticmethod
    def rsi(prices: List[float], period: int = 14) -> float:
        """Relative Strength Index (0–100) using Wilder's exponential smoothing."""
        if len(prices) < period + 1:
            return 50.0
        # Seed with SMA of first `period` changes
        avg_gain = 0.0
        avg_loss = 0.0
        for i in range(1, period + 1):
            diff = prices[i] - prices[i - 1]
            if diff > 0:
                avg_gain += diff
            else:
                avg_loss -= diff
        avg_gain /= period
        avg_loss /= period
        # Wilder's exponential smoothing for remaining prices
        for i in range(period + 1, len(prices)):
            diff = prices[i] - prices[i - 1]
            gain = diff if diff > 0 else 0.0
            loss = -diff if diff < 0 else 0.0
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            return 100.0 if avg_gain > 0 else 50.0
        rs = avg_gain / avg_loss
        return 100.0 - 100.0 / (1.0 + rs)

    @staticmethod
    def atr(candles: List[Candle], period: int = 14) -> float:
        """Average True Range using Wilder's exponential smoothing."""
        if len(candles) < period + 1:
            return 0.0
        # Seed: SMA of the first `period` true ranges
        atr_val = 0.0
        for i in range(1, period + 1):
            atr_val += max(
                candles[i].high - candles[i].low,
                abs(candles[i].high - candles[i - 1].close),
                abs(candles[i].low - candles[i - 1].close),
            )
        atr_val /= period
        # Wilder's smoothing for all remaining candles
        for i in range(period + 1, len(candles)):
            tr = max(
                candles[i].high - candles[i].low,
                abs(candles[i].high - candles[i - 1].close),
                abs(candles[i].low - candles[i - 1].close),
            )
            atr_val = (atr_val * (period - 1) + tr) / period
        return atr_val

    @staticmethod
    def atr_pct_series(candles: List[Candle], period: int = 14) -> List[float]:
        """Rolling ATR-as-%-of-price series using Wilder's smoothing.

        Returns one ATR% value per candle from index ``period`` onward.
        Single O(n) pass — same math as :meth:`atr` but records intermediates.
        """
        n = len(candles)
        if n < period + 1:
            return []
        # Seed: SMA of first `period` true ranges
        atr_val = 0.0
        for i in range(1, period + 1):
            atr_val += max(
                candles[i].high - candles[i].low,
                abs(candles[i].high - candles[i - 1].close),
                abs(candles[i].low - candles[i - 1].close),
            )
        atr_val /= period
        close = candles[period].close
        series = [(atr_val / close * 100) if close > 0 else 0.0]
        # Wilder's smoothing for remaining candles
        for i in range(period + 1, n):
            tr = max(
                candles[i].high - candles[i].low,
                abs(candles[i].high - candles[i - 1].close),
                abs(candles[i].low - candles[i - 1].close),
            )
            atr_val = (atr_val * (period - 1) + tr) / period
            close = candles[i].close
            series.append((atr_val / close * 100) if close > 0 else 0.0)
        return series

    @staticmethod
    def bb_width_series(
        prices: List[float], period: int = 20, std_mult: float = 2.0
    ) -> List[float]:
        """Rolling Bollinger Band width series.

        Returns one width value per price from index ``period-1`` onward.
        Width = (2 * std_mult * std) / mean, same formula as :meth:`bollinger_bands`.
        """
        n = len(prices)
        if n < period:
            return []
        series: List[float] = []
        for end in range(period, n + 1):
            sl = prices[end - period : end]
            mean = sum(sl) / period
            if mean <= 0:
                series.append(0.0)
                continue
            variance = sum((x - mean) ** 2 for x in sl) / period
            std = math.sqrt(variance)
            series.append((std_mult * 2 * std) / mean)
        return series

    @staticmethod
    def bollinger_bands(
        prices: List[float], period: int = 20, std_mult: float = 2.0
    ) -> Dict[str, float]:
        """Bollinger Bands: upper, middle, lower, width."""
        if len(prices) < period:
            p = prices[-1] if prices else 0.0
            return {"upper": p, "middle": p, "lower": p, "width": 0.0}
        sl = prices[-period:]
        mean = sum(sl) / period
        variance = sum((x - mean) ** 2 for x in sl) / period
        std = math.sqrt(variance)
        upper = mean + std_mult * std
        lower = mean - std_mult * std
        width = (std_mult * 2 * std) / mean if mean > 0 else 0.0
        return {"upper": upper, "middle": mean, "lower": lower, "width": width}

    @staticmethod
    def macd(
        prices: List[float], fast: int = 12, slow: int = 26, signal_period: int = 9
    ) -> Dict[str, float]:
        """MACD: macd_line, signal_line, histogram."""
        if len(prices) < slow:
            return {"macd": 0.0, "signal": 0.0, "histogram": 0.0}
        # Build historical MACD series by computing EMA-fast minus EMA-slow at each point
        k_fast = 2.0 / (fast + 1)
        k_slow = 2.0 / (slow + 1)
        ema_f = sum(prices[:fast]) / fast
        ema_s = sum(prices[:slow]) / slow
        # Advance fast EMA to slow start point
        for i in range(fast, slow):
            ema_f = prices[i] * k_fast + ema_f * (1 - k_fast)
        # Index slow-1 is a real MACD point. Starting the loop at `slow`
        # dropped it and left a 26-close series at zero.
        macd_hist = [ema_f - ema_s]
        for i in range(slow, len(prices)):
            ema_f = prices[i] * k_fast + ema_f * (1 - k_fast)
            ema_s = prices[i] * k_slow + ema_s * (1 - k_slow)
            macd_hist.append(ema_f - ema_s)
        macd_line = macd_hist[-1] if macd_hist else 0.0
        # Signal line = EMA of MACD series
        if len(macd_hist) >= signal_period:
            k_sig = 2.0 / (signal_period + 1)
            sig = sum(macd_hist[:signal_period]) / signal_period
            for i in range(signal_period, len(macd_hist)):
                sig = macd_hist[i] * k_sig + sig * (1 - k_sig)
            signal_line = sig
        else:
            signal_line = macd_line
        histogram = macd_line - signal_line
        return {"macd": macd_line, "signal": signal_line, "histogram": histogram}


# ═══════════════════════════════════════════════════════════════
# REGIME DETECTOR
# ═══════════════════════════════════════════════════════════════


class RegimeDetector:
    """Detects market regime from indicator values."""

    @staticmethod
    def detect(
        candles: List[Candle],
        prices: List[float],
        volatile_atr_mult: float = 1.8,
        volatile_bb_mult: float = 1.8,
        trend_ema_ratio: float = 1.005,
        volatile_atr_floor: float = 1.5,
        volatile_bb_floor: float = 0.03,
    ) -> Regime:
        if not prices:
            return Regime.RANGING

        ema20 = Indicators.ema(prices, 20)
        ema50 = Indicators.ema(prices, 50)
        atr = Indicators.atr(candles)
        bb = Indicators.bollinger_bands(prices)
        current = prices[-1]
        atr_pct = (atr / current) * 100 if current > 0 else 0

        # Adaptive volatility threshold — derived from asset's own history.
        # VOLATILE fires only when current volatility is significantly above
        # the asset's own median, not a fixed absolute number.
        # No absolute floor until this asset has its own median. A short
        # book of ordinary 2% candles is not a volatility regime.
        atr_hot = False
        atr_series = Indicators.atr_pct_series(candles)
        if len(atr_series) >= 20:
            median_atr = statistics.median(atr_series)
            atr_threshold = max(volatile_atr_mult * median_atr, volatile_atr_floor)
            atr_hot = atr_pct > atr_threshold

        bb_hot = False
        bb_series = Indicators.bb_width_series(prices)
        if len(bb_series) >= 20:
            median_bb = statistics.median(bb_series)
            bb_threshold = max(volatile_bb_mult * median_bb, volatile_bb_floor)
            bb_hot = bb["width"] > bb_threshold

        if atr_hot or bb_hot:
            return Regime.VOLATILE

        # Trend detection with tunable threshold
        down_ratio = 1.0 / trend_ema_ratio  # multiplicative mirror: 1.005 → 0.99502
        if ema20 > ema50 * trend_ema_ratio and current > ema20:
            return Regime.TREND_UP
        if ema20 < ema50 * down_ratio and current < ema20:
            return Regime.TREND_DOWN

        return Regime.RANGING

    @staticmethod
    def trend_down(prices: List[float], trend_ema_ratio: float = 1.005) -> bool:
        """The TREND_DOWN condition alone, whatever the volatility test says.

        detect() checks VOLATILE first, so a dump — exactly when ATR and BB
        width spike — is labelled VOLATILE and never TREND_DOWN. The
        hold-through flatten keyed off the label and rode those dumps.
        """
        if len(prices) < 50:
            return False
        ema20 = Indicators.ema(prices, 20)
        ema50 = Indicators.ema(prices, 50)
        return ema20 < ema50 * (1.0 / trend_ema_ratio) and prices[-1] < ema20


# ═══════════════════════════════════════════════════════════════
# STRATEGY SELECTOR
# ═══════════════════════════════════════════════════════════════

REGIME_STRATEGY_MAP = {
    Regime.TREND_UP: Strategy.MOMENTUM,
    Regime.TREND_DOWN: Strategy.DEFENSIVE,
    Regime.RANGING: Strategy.MEAN_REVERSION,
    Regime.VOLATILE: Strategy.GRID,
}


# ═══════════════════════════════════════════════════════════════
# SIGNAL GENERATOR
# ═══════════════════════════════════════════════════════════════


def _env_default_on(name: str) -> bool:
    """A default-ON switch is off only for an explicit off value.

    Accepting only "1/true/yes/on" meant an empty or unexpected value
    (HYDRA_HOLD_THROUGH="" or "enabled") silently turned the rails off.
    """
    raw = os.environ.get(name)
    if raw is None:
        return True
    return raw.strip().lower() not in ("0", "false", "no", "off")


def trend_target_vol_setting(environ=None) -> float:
    """HYDRA_TREND_TARGET_VOL (annualized %, default 30) as the engine reads it.

    A non-finite or unparseable value is the default: NaN would otherwise
    pass every comparison and size entries at the cap.
    """
    env = os.environ if environ is None else environ
    try:
        value = float(env.get("HYDRA_TREND_TARGET_VOL") or 30.0)
    except (TypeError, ValueError):
        return 30.0
    return value if math.isfinite(value) else 30.0


def is_rules_force_hold_reason(reason: str) -> bool:
    """Quant-rules HOLD. Hold-through must not turn it back into a sell."""
    return str(reason or "").startswith("[QUANT RULES FORCE_HOLD]")


def is_protected_flatten_reason(reason: str) -> bool:
    """Risk-reducing SELLs the rules, the LLM and the coordinator keep.

    The hold-through flatten and the daily trend's exit and re-size trim
    survive a zero size multiplier.
    """
    low = str(reason or "").lower()
    return (
        "hold_through:force_flatten" in low
        or low.startswith("trend:exit")
        or is_trend_trim_reason(low)
    )


def is_trend_trim_reason(reason: str) -> bool:
    """The daily trend's re-size SELL: a partial sell, not an exit."""
    return str(reason or "").lower().startswith("trend:trim")


def is_entry_veto(action: str, reason: str) -> bool:
    """HOLD that means do not enter. An ordinary engine HOLD is not a veto."""
    if str(action or "").upper() != "HOLD":
        return False
    text = str(reason or "")
    return text.startswith(
        (
            "[QUANT RULES FORCE_HOLD]",
            "[API DOWN BLOCK]",
            "[AI OVERRIDE]",
            "[BRAIN CACHE]",
            "[CONFIDENCE]",
            "TREND:flat",
        )
    )


def _fmt_price(p: float) -> str:
    """Format a price for human-readable signal reasons.
    Uses full precision for small prices (e.g. SOL/BTC at 0.0012)."""
    if p < 0.01:
        return f"{p:.6f}"
    if p < 1:
        return f"{p:.4f}"
    return f"{p:.0f}"


def _chaikin_signed_volume(candle: "Candle") -> float:
    """OHLC-based proxy for trade-tape CVD. Chaikin Money Flow multiplier:
    signed_volume = volume × ((close − low) − (high − close)) / (high − low).
    Positive when close is near the high (net buying pressure within the
    candle); negative when close is near the low. Zero when high == low
    (flat candle — neither side dominant). Returns 0.0 for zero-volume
    candles so divergence math stays well-defined."""
    rng = candle.high - candle.low
    if rng <= 0 or candle.volume <= 0:
        return 0.0
    multiplier = ((candle.close - candle.low) - (candle.high - candle.close)) / rng
    return candle.volume * multiplier


def _linear_slope(values: List[float]) -> Optional[float]:
    """Ordinary least-squares slope over evenly-spaced (x=0,1,2…) samples.
    Used for divergence detection — absolute slope magnitude matters less
    than the SIGN DIFFERENCE between CVD and price slopes."""
    n = len(values)
    if n < 2:
        return None
    x_mean = (n - 1) / 2.0
    y_mean = sum(values) / n
    num = sum((i - x_mean) * (v - y_mean) for i, v in enumerate(values))
    den = sum((i - x_mean) ** 2 for i in range(n))
    if den == 0:
        return None
    return num / den


class SignalGenerator:
    """Generates BUY/SELL/HOLD signals based on active strategy.

    Confidence = BASE + signal_strength * weight + vol_bonus, where:
    - BASE (0.50) = signal generation floor (execution requires min_confidence ≥ 0.65)
    - signal_strength = 0-1 from dimensionless market ratios (MACD/ATR, BB penetration, RSI position)
    - weight = fills range from BASE to cap (self-consistent: BASE + weight + vol = cap)
    - vol_bonus = volume confirmation (small, confirmatory)

    All normalizations use dimensionless ratios so confidence is identical
    across the active triangle (e.g. SOL/USD ~$150, SOL/BTC ~0.0012, BTC/USD ~$95k).
    """

    # Signal generation floor — signals start at BASE and build upward.
    # Execution requires min_confidence (0.65), so only strong signals trade.
    BASE = 0.50
    # Volume is confirmatory, not primary — caps at VOLUME_WEIGHT above average
    VOLUME_WEIGHT = 0.05

    @staticmethod
    def generate(
        strategy: Strategy,
        prices: List[float],
        candles: List[Candle],
        momentum_rsi_lower: float = 30.0,
        momentum_rsi_upper: float = 70.0,
        mean_reversion_rsi_buy: float = 35.0,
        mean_reversion_rsi_sell: float = 65.0,
    ) -> Signal:
        if not prices:
            return Signal(
                action=SignalAction.HOLD,
                confidence=0.0,
                reason="No price yet",
                strategy=strategy,
            )

        rsi = Indicators.rsi(prices)
        macd = Indicators.macd(prices)
        bb = Indicators.bollinger_bands(prices)
        atr = Indicators.atr(candles) if len(candles) >= 15 else 0.0
        current = prices[-1]

        # Confirm with the bars before this one. Including the bar being
        # judged pulls a 2x spike toward 1.
        if len(candles) >= 2:
            prior = candles[-21:-1] if len(candles) >= 21 else candles[:-1]
            volumes = [c.volume for c in prior]
            avg_volume = sum(volumes) / len(volumes) if volumes else 1.0
            vol_ratio = candles[-1].volume / avg_volume if avg_volume > 0 else 1.0
        else:
            vol_ratio = 1.0

        atr_pct = (atr / current * 100) if current > 0 else 0.0

        # BB width factor: how expanded/compressed BB is vs ATR-derived reference.
        # BB = 2*std above + 2*std below = 4*std.  ATR approximates std for typical
        # candle distributions.  Reference bb_width = 4 * ATR / price = 4 * atr_pct/100.
        ref_bb_width = 4.0 * atr_pct / 100.0 if atr_pct > 0 else bb["width"]
        bb_width_factor = (
            min(1.25, max(0.75, bb["width"] / ref_bb_width)) if ref_bb_width > 0 else 1.0
        )

        # Previous MACD histogram for momentum direction detection (crossover/acceleration).
        # Avoids signaling on steady-state histogram — only signals fresh moves.
        prev_histogram = Indicators.macd(prices[:-1])["histogram"] if len(prices) >= 27 else 0.0

        ctx = {
            "atr": atr,
            "atr_pct": atr_pct,
            "vol_ratio": vol_ratio,
            "bb_width": bb["width"],
            "bb_width_factor": bb_width_factor,
            "prev_histogram": prev_histogram,
        }

        # 8 decimals everywhere — no price-dependent formatting threshold
        indicators = {
            "rsi": round(rsi, 2),
            "macd_line": round(macd["macd"], 8),
            "macd_signal": round(macd["signal"], 8),
            "macd_histogram": round(macd["histogram"], 8),
            "bb_upper": round(bb["upper"], 8),
            "bb_middle": round(bb["middle"], 8),
            "bb_lower": round(bb["lower"], 8),
            "bb_width": round(bb["width"], 6),
            "price": round(current, 8),
            "atr_pct": round(atr_pct, 4),
            "vol_ratio": round(vol_ratio, 4),
        }

        if strategy == Strategy.MOMENTUM:
            return SignalGenerator._momentum(
                rsi,
                macd,
                bb,
                current,
                indicators,
                ctx,
                rsi_lower=momentum_rsi_lower,
                rsi_upper=momentum_rsi_upper,
            )
        elif strategy == Strategy.MEAN_REVERSION:
            return SignalGenerator._mean_reversion(
                rsi,
                bb,
                current,
                indicators,
                ctx,
                rsi_buy=mean_reversion_rsi_buy,
                rsi_sell=mean_reversion_rsi_sell,
            )
        elif strategy == Strategy.GRID:
            return SignalGenerator._grid(bb, current, indicators, ctx)
        elif strategy == Strategy.DEFENSIVE:
            return SignalGenerator._defensive(rsi, current, indicators, ctx)
        else:
            return Signal(
                action=SignalAction.HOLD,
                confidence=SignalGenerator.BASE,
                reason="Unknown strategy",
                strategy=strategy,
                indicators=indicators,
            )

    @staticmethod
    def _vol_bonus(ctx) -> float:
        """Volume confirmation: 0 at average volume, VOLUME_WEIGHT at 2x average."""
        excess = max(0.0, ctx["vol_ratio"] - 1.0)
        return min(1.0, excess) * SignalGenerator.VOLUME_WEIGHT

    @staticmethod
    def _momentum(
        rsi, macd, bb, price, indicators, ctx, rsi_lower: float = 30.0, rsi_upper: float = 70.0
    ) -> Signal:
        BASE = SignalGenerator.BASE
        hist = macd["histogram"]
        prev = ctx["prev_histogram"]

        # Dead zone: MACD must exceed 10% of ATR to count as meaningful.
        # Filters noise oscillations around zero that cause whipsaw churn.
        noise_floor = ctx["atr"] * 0.10 if ctx["atr"] > 0 else 0.0

        # BUY: meaningful positive momentum that is building or a fresh crossover.
        # "Building" = histogram increasing; "fresh" = previous was at/below zero.
        if (
            rsi_lower < rsi < rsi_upper
            and hist > noise_floor
            and price > bb["middle"]
            and (hist > prev or prev <= 0)
        ):
            macd_strength = min(1.0, abs(hist) / ctx["atr"]) if ctx["atr"] > 0 else 0.0
            vol = SignalGenerator._vol_bonus(ctx)
            # Cap 0.95: 3 entry conditions + direction confirmed
            conf = min(0.95, BASE + macd_strength * 0.40 + vol)
            return Signal(
                action=SignalAction.BUY,
                confidence=conf,
                reason=f"Momentum confirmed: MACD hist {hist:.2f} > 0, "
                f"price {_fmt_price(price)} > BB mid {_fmt_price(bb['middle'])}, RSI {rsi:.1f}",
                strategy=Strategy.MOMENTUM,
                indicators=indicators,
            )

        # SELL: symmetric with BUY — require ALL of {RSI meaningful, MACD
        # fading past noise, price below BB mid, fading-or-fresh}. Previously
        # SELL used OR of just {rsi > upper+5, macd_fading}, letting a single
        # indicator noise flip us out of trending winners. Fix 5 makes entry
        # and exit structurally symmetric — "losing entries is just as bad as
        # losing exits" per the capital-discipline mandate.
        #
        # Emergency override at rsi > rsi_upper + 15: a truly extreme
        # overbought reading is still enough on its own (e.g., RSI > 85 on
        # default 70 threshold) — this preserves the "panic exit" capability
        # without letting moderate overbought (75-85) alone trigger.
        symmetric_sell = (
            rsi_lower < rsi < rsi_upper
            and hist < -noise_floor
            and price < bb["middle"]
            and (hist < prev or prev >= 0)
        )
        # RSI cannot exceed 100. A tuned upper of 85 makes upper+15 == 100,
        # and a strict `>` then never fires.
        panic_line = rsi_upper + 15.0
        if panic_line >= 100.0:
            extreme_overbought = rsi >= 100.0
        else:
            extreme_overbought = rsi > panic_line
        if symmetric_sell or extreme_overbought:
            rsi_strength = (
                max(0.0, rsi - rsi_upper) / (100.0 - rsi_upper) if rsi_upper < 100 else 0.0
            )
            macd_strength = min(1.0, abs(hist) / ctx["atr"]) if hist < 0 and ctx["atr"] > 0 else 0.0
            primary = max(rsi_strength, macd_strength)
            vol = SignalGenerator._vol_bonus(ctx)
            conf = min(0.90, BASE + primary * 0.35 + vol)
            if extreme_overbought and not symmetric_sell:
                shown = 100.0 if panic_line >= 100.0 else panic_line
                op = ">=" if panic_line >= 100.0 else ">"
                reason = f"Momentum fading: RSI {rsi:.1f} {op} {shown:.0f} extreme overbought"
            else:
                reason = (
                    f"Momentum fading: MACD hist {hist:.2f} < 0, "
                    f"price {_fmt_price(price)} < BB mid {_fmt_price(bb['middle'])}, RSI {rsi:.1f}"
                )
            return Signal(
                action=SignalAction.SELL,
                confidence=conf,
                reason=reason,
                strategy=Strategy.MOMENTUM,
                indicators=indicators,
            )
        return Signal(
            action=SignalAction.HOLD,
            confidence=BASE,
            reason=f"Awaiting momentum confirmation (RSI {rsi:.1f}, MACD hist {hist:.6f})",
            strategy=Strategy.MOMENTUM,
            indicators=indicators,
        )

    @staticmethod
    def _mean_reversion(
        rsi, bb, price, indicators, ctx, rsi_buy: float = 35.0, rsi_sell: float = 65.0
    ) -> Signal:
        BASE = SignalGenerator.BASE
        wf = ctx["bb_width_factor"]
        vol = SignalGenerator._vol_bonus(ctx)
        band_span = bb["upper"] - bb["lower"]
        # A collapsed band is "not enough closes for Bollinger", not a touch.
        if band_span <= 0:
            return Signal(
                action=SignalAction.HOLD,
                confidence=BASE,
                reason=f"Price {_fmt_price(price)} — bands not formed",
                strategy=Strategy.MEAN_REVERSION,
                indicators=indicators,
            )

        if price <= bb["lower"] and rsi < rsi_buy:
            # Penetration: how far below lower band, normalized by band span
            # 0.5 at the band (signal just triggered), 1.0 at one full span below
            penetration = (bb["lower"] - price) / band_span if band_span > 0 else 0.0
            primary = min(1.0, 0.5 + penetration)
            # Range: BASE(0.50) + primary(0.30)*wf + vol(0.05) = 0.90 at wf=1.17
            conf = min(0.90, BASE + primary * 0.30 * wf + vol)
            return Signal(
                action=SignalAction.BUY,
                confidence=conf,
                reason=f"Mean reversion BUY: price {_fmt_price(price)} at/below BB lower {_fmt_price(bb['lower'])}, RSI {rsi:.1f} oversold",
                strategy=Strategy.MEAN_REVERSION,
                indicators=indicators,
            )
        if price >= bb["upper"] and rsi > rsi_sell:
            penetration = (price - bb["upper"]) / band_span if band_span > 0 else 0.0
            primary = min(1.0, 0.5 + penetration)
            conf = min(0.90, BASE + primary * 0.30 * wf + vol)
            return Signal(
                action=SignalAction.SELL,
                confidence=conf,
                reason=f"Mean reversion SELL: price {_fmt_price(price)} at/above BB upper {_fmt_price(bb['upper'])}, RSI {rsi:.1f} overbought",
                strategy=Strategy.MEAN_REVERSION,
                indicators=indicators,
            )
        return Signal(
            action=SignalAction.HOLD,
            # Use BASE for consistency with momentum/defensive HOLD signals.
            # HOLD confidence is informational only (no trade executes), but
            # inconsistent values were misleading on the dashboard.
            confidence=BASE,
            reason=f"Price {_fmt_price(price)} within bands ({_fmt_price(bb['lower'])}--{_fmt_price(bb['upper'])}), no reversion signal",
            strategy=Strategy.MEAN_REVERSION,
            indicators=indicators,
        )

    @staticmethod
    def _grid(bb, price, indicators, ctx) -> Signal:
        BASE = SignalGenerator.BASE
        if bb["upper"] == bb["lower"]:
            return Signal(
                action=SignalAction.HOLD,
                confidence=BASE,
                reason="Grid HOLD: bands not formed",
                strategy=Strategy.GRID,
                indicators=indicators,
            )
        grid_spacing = (bb["upper"] - bb["lower"]) / 5
        dist_from_lower = (price - bb["lower"]) / grid_spacing if grid_spacing > 0 else 2.5

        # Band span vs ATR: reference = 4*ATR (BB = 4*std, std approx ATR)
        band_span = bb["upper"] - bb["lower"]
        ref_span = 4.0 * ctx["atr"] if ctx["atr"] > 0 else band_span
        wf = min(1.25, max(0.75, band_span / ref_span)) if ref_span > 0 else 1.0

        if dist_from_lower < 1:
            zone_depth = 1.0 - dist_from_lower  # 0 at zone edge, 1 at band bottom
            # Range: (BASE + depth*0.35) * wf, cap 0.90
            conf = min(0.90, (BASE + zone_depth * 0.35) * wf)
            return Signal(
                action=SignalAction.BUY,
                confidence=conf,
                reason=f"Grid BUY: price {_fmt_price(price)} in bottom zone (zone {dist_from_lower:.1f}/5)",
                strategy=Strategy.GRID,
                indicators=indicators,
            )
        if dist_from_lower > 4:
            zone_depth = dist_from_lower - 4.0
            conf = min(0.90, (BASE + zone_depth * 0.35) * wf)
            return Signal(
                action=SignalAction.SELL,
                confidence=conf,
                reason=f"Grid SELL: price {_fmt_price(price)} in top zone (zone {dist_from_lower:.1f}/5)",
                strategy=Strategy.GRID,
                indicators=indicators,
            )
        # HOLD: distance from grid center (2.5) normalized to [0, 1]
        center_distance = abs(dist_from_lower - 2.5) / 2.5
        conf = 0.30 + center_distance * 0.15
        return Signal(
            action=SignalAction.HOLD,
            confidence=conf,
            reason=f"Grid HOLD: price in neutral zone {dist_from_lower:.1f}/5",
            strategy=Strategy.GRID,
            indicators=indicators,
        )

    @staticmethod
    def _defensive(rsi, price, indicators, ctx) -> Signal:
        BASE = SignalGenerator.BASE
        if rsi < 25:
            # Severity: 0 at RSI 25, 1 at RSI 5 (range = 20, from threshold to extreme)
            rsi_severity = (25.0 - rsi) / 20.0
            vol = SignalGenerator._vol_bonus(ctx)
            # Cap 0.75: defensive buys are cautious counter-trend nibbles
            # Range: BASE(0.50) + severity(0.20) + vol(0.05) = 0.75
            conf = min(0.75, BASE + rsi_severity * 0.20 + vol)
            return Signal(
                action=SignalAction.BUY,
                confidence=conf,
                reason=f"Defensive: extreme oversold RSI {rsi:.1f} — cautious nibble",
                strategy=Strategy.DEFENSIVE,
                indicators=indicators,
            )
        # Sell threshold: midpoint of TA-standard oversold (30) and neutral (50) = 40.
        # In TREND_DOWN, RSI oscillates 20-45; old threshold of 50 never fired.
        # Threshold 40 captures bounce exits before dead-cat-bounce failure.
        if rsi > 40:
            # PR-A / A3: floor conf at 0.65 so dashboard + any residual conf
            # gates agree with "SELL when RSI>40". Execution no longer needs
            # min_confidence on SELL (A2), but operators reading conf still
            # saw soft 0.50–0.64 SELLs that looked non-actionable.
            # Severity: 0 at RSI 40 → conf 0.65; 1 at RSI 100 → conf 0.90.
            rsi_severity = (rsi - 40.0) / 60.0
            conf = min(0.90, 0.65 + rsi_severity * 0.25)
            return Signal(
                action=SignalAction.SELL,
                confidence=conf,
                reason=f"Defensive: RSI {rsi:.1f} > 40 in downtrend — reducing exposure",
                strategy=Strategy.DEFENSIVE,
                indicators=indicators,
            )
        return Signal(
            action=SignalAction.HOLD,
            confidence=BASE,
            reason=f"Defensive HOLD: preserving capital (RSI {rsi:.1f})",
            strategy=Strategy.DEFENSIVE,
            indicators=indicators,
        )


# ═══════════════════════════════════════════════════════════════
# POSITION SIZER (Quarter-Kelly Criterion)
# ═══════════════════════════════════════════════════════════════

# ─── Sizing Presets ───

SIZING_CONSERVATIVE = {
    "kelly_multiplier": 0.25,  # Quarter-Kelly
    "min_confidence": 0.65,
    "max_position_pct": 0.30,
}

SIZING_COMPETITION = {
    "kelly_multiplier": 0.50,  # Half-Kelly — more aggressive
    "min_confidence": 0.65,  # Quality filter — only ≥15% Kelly edge
    "max_position_pct": 0.40,  # Larger positions allowed
}


class PositionSizer:
    # Kraken minimum order sizes per base asset (ordermin). Class-level on
    # purpose: Kraken's ordermin/costmin are exchange-wide constants (same
    # value for SOL regardless of which pair loaded it), and hydra_agent.py
    # + tests access these as a shared registry. Multi-engine "isolation"
    # does not apply to exchange constants.
    # Fallbacks must equal hydra_pair_registry's (the source of truth); live
    # boot overlays both with `kraken pairs`. BTC said 0.00005 here and
    # 0.0001 there, so paper sizing and dust write-off disagreed with the
    # registry whenever live constants were unavailable.
    MIN_ORDER_SIZE = {
        "SOL": 0.05,
        "BTC": 0.00006,
        "ETH": 0.002,
        "ZEC": 0.004,
    }

    # Kraken minimum order cost per quote currency (costmin)
    MIN_COST = {
        "USDC": 0.5,
        "USD": 0.5,
        "BTC": 0.00002,
    }

    def __init__(
        self,
        kelly_multiplier: float = 0.25,
        min_confidence: float = 0.65,
        max_position_pct: float = 0.30,
    ):
        self.kelly_multiplier = kelly_multiplier
        self.min_confidence = min_confidence
        self.max_position_pct = max_position_pct

    def apply_pair_limits(self, pair_constants: dict):
        """Update MIN_ORDER_SIZE and MIN_COST from dynamically loaded pair data.

        Mutates the class-level dicts so all PositionSizer instances see
        the updated values.  Hardcoded defaults remain for any asset not
        present in pair_constants.
        """
        for _friendly, info in pair_constants.items():
            base = info.get("base", "")
            quote = info.get("quote", "")
            if base and "ordermin" in info:
                PositionSizer.MIN_ORDER_SIZE[base] = info["ordermin"]
            if quote and "costmin" in info:
                PositionSizer.MIN_COST[quote] = info["costmin"]

    def min_order_size(self, asset: str) -> Optional[float]:
        """Ordermin, or None when the base is unknown. Never invent 0.02."""
        base = asset.split("/")[0] if asset and "/" in asset else (asset or "")
        if base in self.MIN_ORDER_SIZE:
            return float(self.MIN_ORDER_SIZE[base])
        if not asset or "/" not in asset:
            return None
        pair = default_registry().get(asset)
        if pair is None:
            return None
        return float(pair.ordermin)

    def min_cost(self, asset: str) -> Optional[float]:
        """Costmin for the quote, or None when that quote is unknown."""
        if asset and "/" in asset:
            quote = asset.split("/")[1]
        elif asset in self.MIN_COST:
            quote = asset
        else:
            quote = "USD" if not asset else ""
        if quote in self.MIN_COST:
            return float(self.MIN_COST[quote])
        if not asset or "/" not in asset:
            return None
        pair = default_registry().get(asset)
        if pair is None:
            return None
        return float(pair.costmin)

    def calculate(self, confidence: float, balance: float, price: float, asset: str = "") -> float:
        """Returns position size in asset units using Kelly criterion."""
        # Pair-aware costmin: use quote currency's minimum (e.g. 0.5 USD, 0.00002 BTC).
        # The fallback "USD" applies only when an asset is passed without
        # "/" — in normal use every asset is a triangle pair like "SOL/USD".
        costmin = self.min_cost(asset)
        if costmin is None:
            return 0.0

        if confidence < self.min_confidence or balance < costmin or price <= 0:
            return 0.0

        # PR-D / D1: excess-over-threshold Kelly.
        # Old formula edge=(conf*2-1) treated conf=0.65 as a 30% edge (massive
        # oversize for an uncalibrated heuristic). Now conf at the execution
        # floor maps to a small edge (0.10) and only conf→1.0 reaches full
        # edge 1.0. Kelly multiplier (quarter/half) still scales on top.
        span = max(1e-9, 1.0 - self.min_confidence)
        t = max(0.0, min(1.0, (confidence - self.min_confidence) / span))
        edge = 0.10 + 0.90 * t  # 0.10 at min_conf → 1.0 at conf=1.0
        kelly = edge * self.kelly_multiplier

        position_value = kelly * balance

        # Enforce max position limit
        max_value = balance * self.max_position_pct
        position_value = min(position_value, max_value)

        # Enforce minimum cost (Kraken costmin per quote currency)
        if position_value < costmin:
            return 0.0

        size = position_value / price

        # Enforce Kraken minimum order sizes (ordermin per base asset)
        min_size = self.min_order_size(asset)
        if min_size is None or size < min_size:
            return 0.0

        return size


# ═══════════════════════════════════════════════════════════════
# ORDER BOOK ANALYZER
# ═══════════════════════════════════════════════════════════════


class OrderBookAnalyzer:
    """Analyzes order book depth to generate confidence modifiers.

    Parses Kraken depth data (bids/asks arrays), computes volume imbalance,
    spread, wall detection, and a signal-aware confidence modifier.
    """

    # Imbalance thresholds
    BULLISH_THRESHOLD = 1.5  # bid/ask ratio above this = bullish pressure
    BEARISH_THRESHOLD = 0.67  # bid/ask ratio below this = bearish pressure
    WALL_MULTIPLIER = 3.0  # single level > 3x average = wall detected
    MAX_BOOK_MODIFIER = 0.07  # max confidence adjustment from order book

    @staticmethod
    def analyze(depth_data: dict, signal_action: str = "HOLD") -> dict:
        """Analyze order book depth and return metrics with confidence modifier.

        Args:
            depth_data: Raw Kraken depth JSON with 'bids' and 'asks' arrays.
                        Each entry: [price_str, volume_str, timestamp].
            signal_action: Current signal ("BUY", "SELL", or "HOLD") to
                           determine directional modifier.

        Returns:
            dict with bid_volume, ask_volume, imbalance_ratio, spread_bps,
            bid_wall, ask_wall, confidence_modifier.
        """
        result = {
            "bid_volume": 0.0,
            "ask_volume": 0.0,
            "imbalance_ratio": 1.0,
            "spread_bps": 0.0,
            "bid_wall": False,
            "ask_wall": False,
            "confidence_modifier": 0.0,
        }

        # Extract bids and asks from Kraken depth format
        # Kraken returns: {"PAIR": {"bids": [...], "asks": [...]}}
        bids_raw = []
        asks_raw = []

        if isinstance(depth_data, dict):
            # Direct format: {"bids": [...], "asks": [...]}
            if "bids" in depth_data and "asks" in depth_data:
                bids_raw = depth_data["bids"]
                asks_raw = depth_data["asks"]
            else:
                # Nested format: {"BTCUSD": {"bids": [...], "asks": [...]}}
                for key, val in depth_data.items():
                    if isinstance(val, dict) and "bids" in val and "asks" in val:
                        bids_raw = val["bids"]
                        asks_raw = val["asks"]
                        break

        if not bids_raw or not asks_raw:
            return result

        # Parse top 10 levels: [[price, volume, timestamp], ...]
        bid_levels = []
        for entry in bids_raw[:10]:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                bid_levels.append((float(entry[0]), float(entry[1])))

        ask_levels = []
        for entry in asks_raw[:10]:
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                ask_levels.append((float(entry[0]), float(entry[1])))

        if not bid_levels or not ask_levels:
            return result

        # Volume totals
        bid_volumes = [v for _, v in bid_levels]
        ask_volumes = [v for _, v in ask_levels]
        bid_volume = sum(bid_volumes)
        ask_volume = sum(ask_volumes)

        result["bid_volume"] = round(bid_volume, 6)
        result["ask_volume"] = round(ask_volume, 6)

        # Imbalance ratio
        if ask_volume > 0:
            result["imbalance_ratio"] = round(bid_volume / ask_volume, 4)

        # Spread in basis points
        best_bid = bid_levels[0][0]
        best_ask = ask_levels[0][0]
        mid = (best_bid + best_ask) / 2
        if mid > 0:
            result["spread_bps"] = round((best_ask - best_bid) / mid * 10000, 1)

        # Wall detection: any single level > 3x the average
        avg_bid = bid_volume / len(bid_volumes) if bid_volumes else 0
        avg_ask = ask_volume / len(ask_volumes) if ask_volumes else 0
        result["bid_wall"] = (
            any(v > avg_bid * OrderBookAnalyzer.WALL_MULTIPLIER for v in bid_volumes)
            if avg_bid > 0
            else False
        )
        result["ask_wall"] = (
            any(v > avg_ask * OrderBookAnalyzer.WALL_MULTIPLIER for v in ask_volumes)
            if avg_ask > 0
            else False
        )

        # Confidence modifier based on imbalance and signal direction
        # Scales linearly: half of MAX at threshold, full MAX at extreme (ratio 3.0+ / 0.33-)
        ratio = result["imbalance_ratio"]
        modifier = 0.0
        cap = OrderBookAnalyzer.MAX_BOOK_MODIFIER
        half = cap / 2.0
        bull_range = 3.0 - OrderBookAnalyzer.BULLISH_THRESHOLD  # 1.5
        bear_range = OrderBookAnalyzer.BEARISH_THRESHOLD - 0.33  # 0.34

        if signal_action == "BUY":
            if ratio > OrderBookAnalyzer.BULLISH_THRESHOLD:
                # Strong bid support confirms buy
                excess = min(ratio - OrderBookAnalyzer.BULLISH_THRESHOLD, bull_range)
                modifier = min(cap, half + excess / bull_range * half)
            elif ratio < OrderBookAnalyzer.BEARISH_THRESHOLD:
                # Weak bids contradict buy
                excess = min(OrderBookAnalyzer.BEARISH_THRESHOLD - ratio, bear_range)
                modifier = max(-cap, -(half + excess / bear_range * half))
        elif signal_action == "SELL":
            if ratio > OrderBookAnalyzer.BULLISH_THRESHOLD:
                # Strong bids — don't sell into strength (half modifier)
                modifier = -half
            elif ratio < OrderBookAnalyzer.BEARISH_THRESHOLD:
                # Weak bids confirm sell
                excess = min(OrderBookAnalyzer.BEARISH_THRESHOLD - ratio, bear_range)
                modifier = min(cap, half + excess / bear_range * half)
        # HOLD: no modifier

        result["confidence_modifier"] = round(modifier, 4)
        return result


# ═══════════════════════════════════════════════════════════════
# CROSS-PAIR REGIME COORDINATOR
# ═══════════════════════════════════════════════════════════════


class CrossPairCoordinator:
    """Detects cross-pair regime divergences and generates coordinated signals.

    Monitors regime states across the active trading triangle and produces
    override signals when cross-pair evidence contradicts a single pair's
    signal.

    Hydra's strategy is fundamentally a triangle of three roles:
      stable_sol  — the SOL pair quoted in the active stable currency
      stable_btc  — the BTC pair quoted in the active stable currency
      bridge      — the SOL/BTC cross (quote-independent)

    The literal pair names depend on the active stable quote (USD vs USDC
    vs USDT), so the coordinator addresses pairs by their TradingTriangle
    role rather than by name. The override keys returned to consumers
    remain pair-symbol strings (e.g. "SOL/USD") because downstream code
    correlates by pair symbol — the role indirection is internal.

    Construction accepts either:
      - a TradingTriangle (preferred; explicit role binding), or
      - a List[str] of pair symbols (legacy; the triangle is derived
        best-effort from the list. If the list doesn't contain a complete
        triangle, the coordinator becomes a no-op — every rule's role
        lookup returns None and the guards short-circuit to empty
        overrides, matching the pre-v2.19 behavior when only one pair
        was passed.)
    """

    HISTORY_SIZE = 10

    # Rule 4 confluence parameters. CO_MOVE_THRESHOLD gates the boost on a
    # minimum Pearson correlation of log-returns — below this the pairs are
    # behaving independently and their simultaneous signals are coincidence,
    # not confluence. CONFLUENCE_WINDOW is the number of aligned candles
    # used to compute ρ (the engine keeps up to 250). CONFLUENCE_MAX_BONUS
    # caps the confidence boost — shares the +0.15 total-modifier budget
    # documented in CLAUDE.md with the order-book and FOREX modifiers.
    CO_MOVE_THRESHOLD = 0.5
    CONFLUENCE_WINDOW = 60
    CONFLUENCE_MAX_BONUS = 0.10

    def __init__(self, triangle_or_pairs):
        # Lazy-import TradingTriangle to keep the engine importable even
        # if hydra_config is broken — the coordinator falls back to
        # pair-list mode in that case.
        try:
            from hydra_config import TradingTriangle
        except Exception:
            TradingTriangle = None  # type: ignore

        if TradingTriangle is not None and isinstance(triangle_or_pairs, TradingTriangle):
            self.triangle = triangle_or_pairs
            self.pairs: List[str] = [p.cli_format for p in triangle_or_pairs.as_tuple()]
        elif isinstance(triangle_or_pairs, (list, tuple)):
            self.pairs = list(triangle_or_pairs)
            self.triangle = self._derive_triangle(self.pairs)
        else:
            raise TypeError(
                "CrossPairCoordinator requires a TradingTriangle or a "
                f"list of pair symbols; got {type(triangle_or_pairs).__name__}"
            )
        self.regime_history: Dict[str, List[str]] = {p: [] for p in self.pairs}

    @staticmethod
    def _derive_triangle(pairs: List[str]):
        """Best-effort triangle derivation from a list of pair symbols.

        Scans the list for a SOL-stable pair, a BTC-stable pair (matching
        quote), and SOL/BTC. Returns a TradingTriangle if all three are
        present and quotes match, else None.
        """
        try:
            from hydra_config import TradingTriangle
            from hydra_pair_registry import default_registry
        except Exception:
            return None
        reg = default_registry()
        sol_stable = None
        btc_stable = None
        bridge = None
        for sym in pairs:
            p = reg.get(sym)
            if p is None:
                continue
            if p.base == "SOL" and p.is_stable_quoted:
                sol_stable = p
            elif p.base == "BTC" and p.is_stable_quoted:
                btc_stable = p
            elif p.base == "SOL" and p.quote == "BTC":
                bridge = p
        if (
            sol_stable is not None
            and btc_stable is not None
            and bridge is not None
            and sol_stable.quote == btc_stable.quote
        ):
            try:
                return TradingTriangle(
                    stable_sol=sol_stable,
                    stable_btc=btc_stable,
                    bridge=bridge,
                    quote=sol_stable.quote,
                )
            except Exception:
                return None
        return None

    def update(self, pair: str, regime: str):
        """Record regime state for a pair. Keeps last HISTORY_SIZE entries."""
        history = self.regime_history.setdefault(pair, [])
        history.append(regime)
        if len(history) > self.HISTORY_SIZE:
            self.regime_history[pair] = history[-self.HISTORY_SIZE :]

    def get_overrides(
        self,
        all_states: Dict[str, dict],
        price_series: Optional[Dict[str, List[float]]] = None,
    ) -> Dict[str, dict]:
        """Return signal overrides where cross-pair evidence contradicts single-pair signals.

        Rules (all defined in role terms; literal pair names depend on
        the active triangle's stable quote — e.g. SOL/USD when quote=USD,
        SOL/USDC when quote=USDC):

        1. BTC leads SOL down: If stable_btc is TREND_DOWN and stable_sol is
           still TREND_UP or RANGING → override stable_sol to DEFENSIVE.
        2. BTC recovery boost: If stable_btc is TREND_UP and stable_sol is
           TREND_DOWN → boost stable_sol confidence (recovery likely).
        3. Coordinated swap: If stable_sol is TREND_DOWN and bridge is
           TREND_UP → suggest selling stable_sol and buying bridge.
        4. Signal confluence: If bridge and stable_sol emit same-direction
           BUY or SELL AND their log-return correlation over the last
           CONFLUENCE_WINDOW candles exceeds CO_MOVE_THRESHOLD, boost the
           stable_sol confidence by a bounded covariance-weighted amount.
           Requires `price_series` to be supplied for both pairs — without
           it Rule 4 is a no-op (safe fallback).

        Args:
            all_states: per-pair state dicts from HydraEngine.tick(),
                keyed by pair cli_format ("SOL/USD", "BTC/USD", "SOL/BTC"
                — the registry canonicalizes upstream so legacy XBT/USDC
                forms are no longer expected here).
            price_series: optional per-pair close-price history. Only
                consumed by Rule 4. Keys match `all_states`.

        Returns:
            {pair: {"action": str, "signal": str, "confidence_adj": float,
                    "reason": str, "swap": optional dict,
                    "confluence_source": optional dict}}
        """
        overrides: Dict[str, dict] = {}

        if self.triangle is None:
            # Incomplete triangle — coordinator is a no-op. Pre-v2.19 the
            # equivalent was each lookup returning None and every rule
            # short-circuiting; we just exit early here for clarity.
            return overrides

        sol_key = self.triangle.stable_sol.cli_format
        btc_key = self.triangle.stable_btc.cli_format
        bridge_key = self.triangle.bridge.cli_format

        btc_state = all_states.get(btc_key)
        sol_state = all_states.get(sol_key)
        bridge_state = all_states.get(bridge_key)

        btc_regime = btc_state.get("regime") if btc_state else None
        sol_regime = sol_state.get("regime") if sol_state else None
        bridge_regime = bridge_state.get("regime") if bridge_state else None

        # Rule 1: BTC leads SOL down
        # stable_btc trending down while stable_sol hasn't reacted yet
        if btc_regime == "TREND_DOWN" and sol_regime in ("TREND_UP", "RANGING"):
            overrides[sol_key] = {
                "action": "OVERRIDE",
                "signal": "SELL",
                "confidence_adj": 0.8,
                "reason": "Cross-pair: BTC trending down — SOL likely to follow",
            }

        # Rule 2: BTC recovery boost
        # stable_btc trending up while stable_sol is still down — recovery likely
        rule2_recovery = btc_regime == "TREND_UP" and sol_regime == "TREND_DOWN"
        if rule2_recovery and sol_state and sol_state.get("signal"):
            # Confidence only. Forcing BUY overwrote a defensive sell and
            # could replace a protected exit's reason.
            sol_sig = sol_state["signal"]
            sol_action = str(sol_sig.get("action") or "HOLD")
            sol_conf = float(sol_sig.get("confidence") or 0.5)
            overrides[sol_key] = {
                "action": "ADJUST",
                "signal": sol_action,
                "confidence_adj": min(0.95, sol_conf + 0.15),
                "reason": "Cross-pair: BTC recovering — SOL recovery likely, boosting confidence",
            }

        # Rule 3: Coordinated swap
        # SOL weakening vs stable but strengthening vs BTC — rotate into BTC.
        # PR-E / E3–E4: do NOT overwrite Rule 2 recovery (prefer hold for bounce).
        # Also require bridge engine to be tradable when that flag is present
        # (info-only bridge cannot fund the buy leg).
        if sol_regime == "TREND_DOWN" and bridge_regime == "TREND_UP" and not rule2_recovery:
            sol_pos = 0.0
            if sol_state and sol_state.get("position"):
                sol_pos = sol_state["position"].get("size", 0.0)
            bridge_tradable = True
            if bridge_state is not None and "tradable" in bridge_state:
                bridge_tradable = bool(bridge_state.get("tradable"))
            # Only suggest swap if we actually hold SOL and bridge can trade
            if sol_pos > 0 and bridge_tradable:
                overrides[sol_key] = {
                    "action": "OVERRIDE",
                    "signal": "SELL",
                    "confidence_adj": 0.85,
                    "reason": (
                        f"Cross-pair swap: SOL weakening vs {self.triangle.quote} "
                        "but strong vs BTC — rotate to BTC"
                    ),
                    "swap": {
                        "sell_pair": sol_key,
                        "buy_pair": bridge_key,
                        "reason": (
                            f"{sol_key} TREND_DOWN + {bridge_key} TREND_UP — coordinated rotation"
                        ),
                    },
                }

        # Rule 4: bridge ↔ stable_sol signal confluence.
        # When both same-direction signals fire AND the two pairs are
        # behaving as co-movers (ρ > CO_MOVE_THRESHOLD over the last
        # CONFLUENCE_WINDOW candles of log-returns), boost stable_sol
        # confidence. This converts the bridge from "dead informational
        # signal for a stable-only portfolio" into a second-order
        # confidence source on stable_sol, without triggering any
        # independent bridge trade (which is blocked at the engine level
        # by tradable=False whenever we hold no BTC). Rule 4 does not
        # override an action — it only ADJUSTs an existing BUY/SELL
        # confidence upward.
        rule3_active = sol_key in overrides and overrides[sol_key].get("action") == "OVERRIDE"
        if not rule3_active and sol_state and bridge_state and price_series:
            sol_sig = sol_state.get("signal") or {}
            bridge_sig = bridge_state.get("signal") or {}
            sol_action = sol_sig.get("action")
            bridge_action = bridge_sig.get("action")
            if sol_action in ("BUY", "SELL") and sol_action == bridge_action:
                # Gate SELL confluence on actually holding SOL — same guard
                # as Rule 3 so we don't boost an exit signal we can't act on.
                sell_gate_ok = True
                if sol_action == "SELL":
                    pos = sol_state.get("position") or {}
                    sol_pos = pos.get("size", 0.0)
                    sell_gate_ok = sol_pos > 0
                if sell_gate_ok:
                    prices_stable = price_series.get(sol_key) or []
                    prices_bridge = price_series.get(bridge_key) or []
                    rho = CrossPairCoordinator.pair_correlation(
                        prices_stable,
                        prices_bridge,
                        window=self.CONFLUENCE_WINDOW,
                    )
                    if rho > self.CO_MOVE_THRESHOLD:
                        bridge_conf = float(bridge_sig.get("confidence") or 0.0)
                        sol_conf = float(sol_sig.get("confidence") or 0.0)
                        bonus = CrossPairCoordinator.confluence_bonus(
                            rho,
                            bridge_conf,
                            max_bonus=self.CONFLUENCE_MAX_BONUS,
                        )
                        if bonus > 0.0:
                            boosted = min(0.95, sol_conf + bonus)
                            overrides[sol_key] = {
                                "action": "ADJUST",
                                "signal": sol_action,
                                "confidence_adj": boosted,
                                "reason": (
                                    f"Rule 4 confluence: {bridge_key} {sol_action} "
                                    f"(conf {bridge_conf:.2f}) co-moves with {sol_key} "
                                    f"(ρ={rho:.2f}) — +{bonus:.3f} boost"
                                ),
                                "confluence_source": {
                                    "source_pair": bridge_key,
                                    "rho": round(rho, 4),
                                    "bonus": round(bonus, 4),
                                    "other_conf": round(bridge_conf, 4),
                                    "window": self.CONFLUENCE_WINDOW,
                                },
                            }

        return overrides

    # ─── Confluence helpers (pure-Python, stdlib only) ─────────────────
    # Respects the "no numpy/pandas" engine invariant. All three methods
    # are static so they can be called before the coordinator has state.

    @staticmethod
    def _log_returns(prices: List[float]) -> List[float]:
        """Log-return series from a price list. Returns [] when input has
        fewer than 2 points or any non-positive price (log undefined)."""
        if len(prices) < 2:
            return []
        out: List[float] = []
        for i in range(1, len(prices)):
            prev = prices[i - 1]
            curr = prices[i]
            if prev <= 0.0 or curr <= 0.0:
                return []
            out.append(math.log(curr / prev))
        return out

    @staticmethod
    def pair_correlation(prices_a: List[float], prices_b: List[float], window: int = 60) -> float:
        """Pearson correlation of log-returns over the last `window`
        aligned observations. Returns 0.0 when either series has fewer
        than `window + 1` points (insufficient data) or when either
        return series has zero variance (undefined correlation — treat
        as "no co-movement signal" rather than raising)."""
        ra = CrossPairCoordinator._log_returns(prices_a)
        rb = CrossPairCoordinator._log_returns(prices_b)
        if len(ra) < window or len(rb) < window:
            return 0.0
        ra = ra[-window:]
        rb = rb[-window:]
        n = len(ra)
        mean_a = sum(ra) / n
        mean_b = sum(rb) / n
        cov = 0.0
        var_a = 0.0
        var_b = 0.0
        for i in range(n):
            da = ra[i] - mean_a
            db = rb[i] - mean_b
            cov += da * db
            var_a += da * da
            var_b += db * db
        if var_a <= 0.0 or var_b <= 0.0:
            return 0.0
        return cov / math.sqrt(var_a * var_b)

    @staticmethod
    def confluence_bonus(rho: float, other_conf: float, max_bonus: float = 0.10) -> float:
        """Deterministic confidence bonus from a confluence signal.

        Scales linearly with ρ (how strongly the pairs co-move) and with
        the other pair's confidence above 0.5 (the Kelly-edge threshold,
        below which the sizer already returns 0). Caps at `max_bonus`.
        Returns 0.0 when either input is non-positive — no bonus from a
        weak or negative confidence, no bonus from anti- or un-correlated
        pairs.
        """
        if rho <= 0.0 or other_conf <= 0.5:
            return 0.0
        raw = rho * (other_conf - 0.5) * 0.3
        if raw <= 0.0:
            return 0.0
        return min(raw, max_bonus)


# ═══════════════════════════════════════════════════════════════
# HYDRA ENGINE (Main orchestrator)
# ═══════════════════════════════════════════════════════════════


class HydraEngine:
    """
    Main engine. Ingest candles, get back regime/strategy/signal/trade decisions.

    Usage:
        engine = HydraEngine(initial_balance=10000, asset="BTC/USD")
        engine.ingest_candle({"open": 95000, "high": 95500, "low": 94500, "close": 95200, "volume": 150})
        state = engine.tick()
    """

    MAX_CANDLES = 250
    # Kraken Pro tier 1 maker since 2026-07-09 (0.40%). The agent replaces it
    # with the account's own tier when `kraken volume` answers.
    MAKER_FEE_BPS = 40.0
    SPREAD_BUFFER_BPS = 10.0  # both sides together
    FRICTION_HURDLE_MULT = 2.0

    # Hourly rails, used only while the daily series is warming up.
    HOLD_THROUGH_BUY_MIN_CONF = 0.65
    HOLD_THROUGH_FLATTEN_CONF = 0.65  # display only: a flatten always sells

    # Daily trend. Values were fixed before the held-out test in
    # research/EVIDENCE.md; change one only with a new held-out result.
    TREND_SMA_DAYS = 200
    TREND_EMA_FAST_DAYS = 20
    TREND_EMA_SLOW_DAYS = 100
    TREND_DON_ENTRY_DAYS = 55
    TREND_DON_EXIT_DAYS = 20
    TREND_SCORE_LONG = 0.6
    TREND_VOL_LOOKBACK_DAYS = 21
    TREND_RESIZE_DAYS = 30  # entry-only sizing let a rally double the drawdown
    TREND_RESIZE_TOL = 0.10  # no trade when within 10% of the target
    MAX_DAILY_CLOSES = 720  # all Kraken sends; 420 left EMA100 off the tested rule

    def __init__(
        self,
        initial_balance: float = 10000.0,
        asset: str = "BTC/USD",
        sizing: Optional[Dict[str, float]] = None,
        candle_interval: int = 60,
        volatile_atr_mult: float = 1.8,
        volatile_bb_mult: float = 1.8,
        trend_ema_ratio: float = 1.005,
        momentum_rsi_lower: float = 30.0,
        momentum_rsi_upper: float = 70.0,
        mean_reversion_rsi_buy: float = 35.0,
        mean_reversion_rsi_sell: float = 65.0,
        tradable: bool = True,
        hold_through: Optional[bool] = None,
    ):
        self.asset = asset
        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.friction_skips = 0  # BUYs skipped by the friction expectancy gate
        self._last_friction_skip: Optional[Dict[str, Any]] = None
        # `tradable` gates the execution path. When False, _maybe_execute and
        # execute_signal short-circuit without producing a Trade. Signal generation in
        # tick() continues so the engine can still contribute as a confluence
        # source for other pairs (see CrossPairCoordinator Rule 4). The agent
        # flips this flag per-tick based on real exchange holdings of the
        # quote currency — pairs whose quote we don't hold cannot transact.
        self.tradable = tradable
        # `exit_only` refuses new BUY entries while leaving every SELL path
        # (trend exit, hold-through force-flatten, QFE) fully live. The agent sets this
        # for pairs being drained out of the tradable universe (e.g. the
        # SOL/BTC bridge under its signal-only default) so existing inventory
        # exits normally but no new position can open. Session policy — not
        # persisted; the agent re-derives it every boot.
        self.exit_only = False
        if hold_through is None:
            self.hold_through = _env_default_on("HYDRA_HOLD_THROUGH")
        else:
            self.hold_through = bool(hold_through)

        # Daily trend: score = 0.4*(close > sma200) + 0.4*(ema20 > ema100)
        # + 0.2*donchian(55 in / 20 out), on completed UTC days only. Once
        # warm it is the only thing that opens or closes a position.
        # HYDRA_TREND_OVERLAY=0 falls back to the hourly engine (research).
        self.trend_overlay = _env_default_on("HYDRA_TREND_OVERLAY")
        self._daily_closes: List[Tuple[int, float]] = []  # (utc_day, close)
        self._don_state = 0  # 1 = long regime per Donchian channel state
        self.trend_target_vol = trend_target_vol_setting()
        self._trend_cache: Optional[Tuple[Any, Optional[float], Optional[float]]] = None
        # UTC day of the last sizing (entry, trim, top-up, or a check that
        # found the size within tolerance). None = never sized.
        self._trend_sized_day: Optional[int] = None
        # May an hourly signal open a position while the daily series warms
        # up? Those signals do not clear fees (research/EVIDENCE.md), so the
        # agent turns this off. A bare engine keeps it for tests and demos.
        self.intraday_entries = True
        self.maker_fee_bps = float(self.MAKER_FEE_BPS)

        self.position = Position(asset=asset)
        cfg = sizing or SIZING_CONSERVATIVE
        self.sizer = PositionSizer(**cfg)
        self.candle_interval = candle_interval
        self.volatile_atr_mult = volatile_atr_mult
        self.volatile_bb_mult = volatile_bb_mult
        self.trend_ema_ratio = trend_ema_ratio
        self.momentum_rsi_lower = momentum_rsi_lower
        self.momentum_rsi_upper = momentum_rsi_upper
        self.mean_reversion_rsi_buy = mean_reversion_rsi_buy
        self.mean_reversion_rsi_sell = mean_reversion_rsi_sell
        self.candles: List[Candle] = []
        self.prices: List[float] = []
        # v2.14: per-candle signed-volume proxy for CVD divergence detection.
        # Hydra does not subscribe to Kraken's trade-tape WebSocket, so we
        # cannot compute true CVD (buyer-initiated minus seller-initiated
        # volume from aggressor side). Instead we use the Chaikin Money
        # Flow multiplier: signed_volume = volume × ((close-low) - (high-close)) / (high-low).
        # This is the standard OHLC-based proxy — directionally correct and
        # adequate for divergence detection, though less precise than true CVD.
        self.signed_volumes: List[float] = []
        self.trades: List[Trade] = []
        self.equity_history: List[float] = []
        self.peak_equity = initial_balance
        self.max_drawdown = 0.0
        self.win_count = 0
        self.loss_count = 0
        self.total_trades = 0
        self.tick_count = 0
        self.gross_profit = 0.0
        self.gross_loss = 0.0

    def ingest_candle(self, raw: Dict[str, Any]) -> None:
        """Add a candle from kraken ohlc JSON output. Deduplicates by timestamp."""
        # Timestamp 0 is a real epoch, not a missing field. `or time.time()`
        # turned that first bar into "now", and every later historical bar
        # then looked older and was dropped.
        ts_raw = raw.get("timestamp") if isinstance(raw, dict) else None
        has_timestamp = ts_raw is not None and ts_raw != ""
        try:
            candle = Candle(
                open=float(raw.get("open") or 0),
                high=float(raw.get("high") or 0),
                low=float(raw.get("low") or 0),
                close=float(raw.get("close") or 0),
                volume=float(raw.get("volume") or 0),
                timestamp=float(ts_raw) if has_timestamp else time.time(),
            )
        except (TypeError, ValueError):
            return  # Malformed candle data — skip silently
        # A missing close arrives as 0 (`or 0`), and NaN is finite-false.
        # Either one is a real price to the SELL path, which would liquidate
        # the position for no cash and print a 100% drawdown.
        if not all(
            math.isfinite(v) and v > 0
            for v in (
                candle.open,
                candle.high,
                candle.low,
                candle.close,
            )
        ):
            return
        signed = _chaikin_signed_volume(candle)
        # A delayed frame must not become the mark. The daily series already
        # drops an older day; the hourly series used to append it, so one
        # late close could trade at the wrong price.
        if has_timestamp and self.candles and candle.timestamp < self.candles[-1].timestamp:
            return
        # Deduplicate: if Kraken timestamp matches last candle, update in place (incomplete candle refresh)
        if has_timestamp and self.candles and self.candles[-1].timestamp == candle.timestamp:
            self.candles[-1] = candle
            self.prices[-1] = candle.close
            if self.signed_volumes:
                self.signed_volumes[-1] = signed
            self._update_daily_close(candle.timestamp, candle.close)
            return
        self.candles.append(candle)
        self.prices.append(candle.close)
        self.signed_volumes.append(signed)
        self._update_daily_close(candle.timestamp, candle.close)
        # Keep memory bounded
        if len(self.candles) > self.MAX_CANDLES:
            self.candles = self.candles[-self.MAX_CANDLES :]
            self.prices = self.prices[-self.MAX_CANDLES :]
            self.signed_volumes = self.signed_volumes[-self.MAX_CANDLES :]

    def _update_daily_close(self, ts: float, close: float) -> None:
        """Maintain the daily-close series that feeds the trend overlay.

        Day boundary = UTC calendar day of the candle timestamp. Same-day
        candles refresh the day's close in place; a new day appends and
        advances the Donchian state machine on the just-completed day.
        Bounded to MAX_DAILY_CLOSES.
        """
        if close <= 0:
            return
        day = int(ts // 86400)
        dc = self._daily_closes
        if dc and dc[-1][0] == day:
            dc[-1] = (day, close)
            return
        if dc and day < dc[-1][0]:
            return  # out-of-order history (restore edge) — ignore
        if dc:
            self._advance_donchian(dc[-1][1])
        dc.append((day, close))
        if len(dc) > self.MAX_DAILY_CLOSES:
            del dc[: len(dc) - self.MAX_DAILY_CLOSES]

    def _advance_donchian(self, completed_close: float) -> None:
        """Donchian channel state on completed daily closes: long after a
        TREND_DON_ENTRY_DAYS-close breakout, flat after a
        TREND_DON_EXIT_DAYS-close breakdown. Close-based (the engine keeps
        daily closes, not daily highs/lows) — the conservative variant."""
        # Compare against the window BEFORE the completed close — including
        # it in its own breakout window makes `>` unsatisfiable.
        prior = [c for _, c in self._daily_closes[:-1]]
        if len(prior) < self.TREND_DON_ENTRY_DAYS:
            return
        if self._don_state == 0:
            if completed_close > max(prior[-self.TREND_DON_ENTRY_DAYS :]):
                self._don_state = 1
        else:
            if completed_close < min(prior[-self.TREND_DON_EXIT_DAYS :]):
                self._don_state = 0

    def seed_daily_closes(self, daily_candles: List[Dict[str, Any]]) -> None:
        """Seed the daily-close series from REST daily OHLC (or a resampled
        equivalent). Merges by day and REPLAYS the Donchian state machine
        from scratch so the state matches the seeded history. Idempotent.
        The agent calls this at boot (Kraken returns ~720 daily bars — the
        sma200 warms up immediately instead of after 200 live days)."""
        merged: Dict[int, float] = {d: c for d, c in self._daily_closes}
        for raw in daily_candles or []:
            try:
                ts = float(raw.get("timestamp") or 0)
                close = float(raw.get("close") or 0)
            except (TypeError, ValueError):
                continue
            if ts <= 0 or close <= 0:
                continue
            merged[int(ts // 86400)] = close
        series = sorted(merged.items())[-self.MAX_DAILY_CLOSES :]
        self._daily_closes = []
        self._don_state = 0
        self._trend_cache = None
        for day, close in series:
            if self._daily_closes:
                self._advance_donchian(self._daily_closes[-1][1])
            self._daily_closes.append((day, close))

    # ── daily trend ─────────────────────────────────────────────────────

    def _today(self) -> Optional[int]:
        return int(self.candles[-1].timestamp // 86400) if self.candles else None

    def daily_closes(self) -> List[float]:
        """Closes of finished UTC days. Scoring the forming day let an
        intraday dip that recovered by the close force an exit."""
        dc = self._daily_closes
        if not dc:
            return []
        today = self._today()
        # No bar says what day it is: the last seeded day may be forming.
        done = dc[:-1] if today is None or dc[-1][0] >= today else dc
        return [c for _, c in done]

    def _trend_reading(self) -> Tuple[Optional[float], Optional[float]]:
        """(score, annualized realized vol %) on completed days, cached.

        The inputs change once a day and the engine ticks many times a bar.
        """
        dc = self._daily_closes
        today = self._today()
        key = (today, len(dc), dc[0] if dc else None, dc[-2:-1], self._don_state)
        if dc and today is not None and dc[-1][0] < today:
            key += (dc[-1],)
        cached = self._trend_cache
        if cached is not None and cached[0] == key:
            return cached[1], cached[2]
        closes = self.daily_closes()
        score = vol = None
        if len(closes) >= self.TREND_SMA_DAYS + 10:
            sma = sum(closes[-self.TREND_SMA_DAYS :]) / float(self.TREND_SMA_DAYS)
            fast = Indicators.ema(closes, self.TREND_EMA_FAST_DAYS)
            slow = Indicators.ema(closes, self.TREND_EMA_SLOW_DAYS)
            score = round(
                (0.4 if closes[-1] > sma else 0.0)
                + (0.4 if fast > slow else 0.0)
                + (0.2 if self._don_state == 1 else 0.0),
                2,
            )
        if len(closes) >= self.TREND_VOL_LOOKBACK_DAYS + 1:
            window = closes[-(self.TREND_VOL_LOOKBACK_DAYS + 1) :]
            rets = [math.log(b / a) for a, b in zip(window, window[1:])]
            vol = statistics.pstdev(rets) * math.sqrt(365.0) * 100.0
        self._trend_cache = (key, score, vol)
        return score, vol

    def daily_trend_score(self) -> Optional[float]:
        """Ensemble score in [0, 1] on completed daily closes; None warming."""
        return self._trend_reading()[0]

    def daily_trend_long(self) -> Optional[bool]:
        """The daily decision. None while warming up or switched off."""
        score = self.daily_trend_score() if self.trend_overlay else None
        return None if score is None else score >= self.TREND_SCORE_LONG

    def daily_realized_vol_pct(self) -> Optional[float]:
        """Annualized stdev of completed daily log returns, percent."""
        return self._trend_reading()[1]

    def _trend_vol_multiplier(self) -> float:
        """target / realized annualized vol in [0.2, 1]. Spot cannot lever up."""
        vol = self.daily_realized_vol_pct()
        if vol is None or vol <= 0 or self.trend_target_vol <= 0:
            return 1.0
        return max(0.2, min(1.0, self.trend_target_vol / vol))

    def _trend_target_notional(self, price: float, mult: float = 1.0) -> float:
        equity = self.balance + self.position.size * price
        return max(0.0, equity * self.sizer.max_position_pct * self._trend_vol_multiplier() * mult)

    def _trend_resize_due(self) -> bool:
        today = self._today()
        if self.position.size <= 0 or today is None:
            return False
        if self.position.size < (self.sizer.min_order_size(self.asset) or 0.0):
            return True  # dust left by a partial fill is not a position
        sized = self._trend_sized_day
        return sized is None or today - sized >= self.TREND_RESIZE_DAYS

    def _trend_rebalance(self) -> Optional[Tuple[str, float]]:
        """('trim' | 'topup', units) when a due re-size is outside the
        tolerance and big enough for the exchange, else None."""
        price = self.prices[-1] if self.prices else 0.0
        if price <= 0 or not self._trend_resize_due():
            return None
        target = self._trend_target_notional(price)
        held = self.position.size * price
        if target <= 0 or abs(held / target - 1.0) <= self.TREND_RESIZE_TOL:
            return None
        units = abs(held - target) / price
        if not self._clears_minimums(units, price):
            return None
        return ("trim" if held > target else "topup"), units

    def _clears_minimums(self, units: float, price: float) -> bool:
        min_size = self.sizer.min_order_size(self.asset)
        costmin = self.sizer.min_cost(self.asset)
        return (
            min_size is not None
            and costmin is not None
            and units >= min_size
            and units * price >= costmin
        )

    def _trend_signal(self, indicators: Dict[str, float]) -> Signal:
        """Enter, exit, re-size or ride on the daily score alone."""
        score = self.daily_trend_score() or 0.0
        want = score >= self.TREND_SCORE_LONG
        held = self.position.size > 0
        action, what = SignalAction.HOLD, "ride" if held else "flat"
        if want and not held:
            price = self.prices[-1] if self.prices else 0.0
            if price > 0 and self._clears_minimums(
                self._trend_target_notional(price) / price, price
            ):
                action, what = SignalAction.BUY, "enter"
            else:
                what = "too_small"  # the target is under the exchange minimum
        elif held and not want:
            action, what = SignalAction.SELL, "exit"
        elif held and self._trend_resize_due():
            rebalance = self._trend_rebalance()
            if rebalance is None:
                # Within tolerance or under the exchange minimum: nothing to
                # do, and the next look is a full period away.
                self._trend_sized_day = self._today()
            else:
                what = rebalance[0]
                action = SignalAction.SELL if what == "trim" else SignalAction.BUY
        return Signal(
            action=action,
            confidence=0.5 if action == SignalAction.HOLD else 1.0,
            reason=f"TREND:{what}|daily score {score:.1f}, long at {self.TREND_SCORE_LONG:.1f}",
            strategy=Strategy.TREND,
            indicators=indicators,
        )

    def trend_plan(self) -> Optional[Dict[str, Any]]:
        """The next completed daily close that would change the position.

        Every ensemble term is monotone in that close, so each has one
        trigger price: close > SMA200, EMA20 > EMA100 and the Donchian
        channel. None while warming up.
        """
        score = self.daily_trend_score()
        if score is None:
            return None
        closes = self.daily_closes()
        n = self.TREND_SMA_DAYS - 1
        sma_level = sum(closes[-n:]) / float(n)
        kf = 2.0 / (self.TREND_EMA_FAST_DAYS + 1)
        ks = 2.0 / (self.TREND_EMA_SLOW_DAYS + 1)
        fast = Indicators.ema(closes, self.TREND_EMA_FAST_DAYS)
        slow = Indicators.ema(closes, self.TREND_EMA_SLOW_DAYS)
        ema_level = ((1.0 - ks) * slow - (1.0 - kf) * fast) / (kf - ks)
        don_long = self._don_state == 1
        don_level = (
            min(closes[-self.TREND_DON_EXIT_DAYS :])
            if don_long
            else max(closes[-self.TREND_DON_ENTRY_DAYS :])
        )
        trigger, total = None, 0.0
        for level, weight in sorted([(sma_level, 0.4), (ema_level, 0.4), (don_level, 0.2)]):
            total = round(total + weight, 2)
            if total >= self.TREND_SCORE_LONG:
                trigger = max(0.0, level)
                break
        held = self.position.size > 0
        today = self._today()
        return {
            "enter_above": None if held else trigger,
            "exit_below": trigger if held else None,
            "decides_at_utc": None if today is None else (today + 1) * 86400,
            "next_resize_day": (
                self._trend_sized_day + self.TREND_RESIZE_DAYS
                if held and self._trend_sized_day is not None
                else None
            ),
        }

    def round_trip_friction_pct(self) -> float:
        """Both maker fees plus the spread buffer, in percent."""
        return (2.0 * self.maker_fee_bps + self.SPREAD_BUFFER_BPS) / 100.0

    def cvd_divergence_sigma(self) -> Optional[float]:
        """v2.14 Quant signal: z-score of (cvd_slope − price_slope) measured
        over the most recent 1h window (4 candles at 15-min) against its
        standard deviation over the last 24h (96 candles). Positive means
        CVD is outpacing price to the upside (accumulation); negative
        means CVD is leading price to the downside (distribution).
        Divergence > 2σ opposing the engine's signal is a material warning
        that smart money is leaning the other way.

        Returns None if there is insufficient history to compute (<~6h
        of candles at the current candle_interval). The Quant's R10 rule
        treats None as a staleness input, not a veto.
        """
        samples_1h = max(2, int(60 / max(1, self.candle_interval)))
        if len(self.signed_volumes) < samples_1h * 8:  # ~8 windows to estimate variance
            return None

        # The CVD slope used to be divided by |mean cumulative CVD| — a level
        # whose zero is wherever the 250-bar buffer happens to start. Changing
        # one candle 250 bars back flipped sigma from +0.07 to -3.97, so R7
        # and the QFE squeeze veto fired at random. The slope of cumulative
        # CVD is net signed volume per bar; dividing by the window's mean
        # volume makes it the net-buy share, independent of the start point.
        # History is the last 24h of windows, as documented, not the buffer.
        lookback = max(8, int(24 * 60 / max(1, self.candle_interval)))
        n = min(len(self.signed_volumes), len(self.prices), len(self.candles))
        start = max(0, n - (lookback + samples_1h))
        signed = self.signed_volumes[start:n]
        prices = self.prices[start:n]
        volumes = [c.volume for c in self.candles[start:n]]
        cvd_series: List[float] = []
        running = 0.0
        for sv in signed:
            running += sv
            cvd_series.append(running)
        window = samples_1h
        diffs: List[float] = []
        for end in range(window, len(cvd_series) + 1):
            cvd_seg = cvd_series[end - window : end]
            px_seg = prices[end - window : end]
            cvd_slope = _linear_slope(cvd_seg)
            px_slope = _linear_slope(px_seg)
            if cvd_slope is None or px_slope is None:
                continue
            vol_seg = volumes[end - window : end]
            vol_norm = (sum(vol_seg) / len(vol_seg)) if vol_seg else 0.0
            vol_norm = vol_norm if vol_norm > 0 else 1.0
            px_norm = abs(sum(px_seg) / len(px_seg)) or 1.0
            diffs.append((cvd_slope / vol_norm) - (px_slope / px_norm))

        # v2.14.1: require at least 8 diff windows (so history has >=7
        # samples for pstdev). Below that the z-score is unstable and
        # can swing to extreme values from a single volatile candle.
        if len(diffs) < 8:
            return None

        recent = diffs[-1]
        history = diffs[:-1]
        try:
            mu = statistics.mean(history)
            sd = statistics.pstdev(history)
        except statistics.StatisticsError:
            return None
        if sd <= 0:
            return 0.0
        return round((recent - mu) / sd, 3)

    def tick(self, generate_only: bool = False) -> Dict[str, Any]:
        """Run one decision cycle. Returns full state as dict.

        Args:
            generate_only: If True, generate signal but do NOT execute trades.
                           Use execute_signal() afterward to execute selectively.
                           This allows an external layer (e.g. AI brain) to review
                           the signal before committing to a trade.
        """
        self.tick_count += 1

        # Detect regime
        regime = RegimeDetector.detect(
            self.candles,
            self.prices,
            self.volatile_atr_mult,
            self.volatile_bb_mult,
            self.trend_ema_ratio,
        )
        strategy = REGIME_STRATEGY_MAP[regime]

        # Hourly signal: context for the dashboard, a decision only in warm-up
        signal = SignalGenerator.generate(
            strategy,
            self.prices,
            self.candles,
            momentum_rsi_lower=self.momentum_rsi_lower,
            momentum_rsi_upper=self.momentum_rsi_upper,
            mean_reversion_rsi_buy=self.mean_reversion_rsi_buy,
            mean_reversion_rsi_sell=self.mean_reversion_rsi_sell,
        )
        if self.daily_trend_long() is not None:
            strategy = Strategy.TREND
            signal = self._trend_signal(signal.indicators)
        else:
            signal = self._apply_hold_through(regime, signal)
            if (
                signal.action == SignalAction.BUY
                and self.trend_overlay
                and not self.intraday_entries
            ):
                signal.action = SignalAction.HOLD
                signal.reason = (
                    f"TREND:warming (needs {self.TREND_SMA_DAYS + 10} daily closes)|{signal.reason}"
                )

        trade = None if generate_only else self._maybe_execute(signal)

        # Update portfolio metrics
        current_price = self.prices[-1] if self.prices else 0
        self.position.update_pnl(current_price)
        equity = self.balance + (self.position.size * current_price)
        # One equity point per candle. Live ticks ~12x per 60m bar, and
        # _calc_sharpe annualises by candle spacing, so appending every tick
        # understated live Sharpe by sqrt(12) (dashboard, brain prompt,
        # competition export). An intra-candle tick updates the bar's point.
        candle_ts = self.candles[-1].timestamp if self.candles else None
        if (
            candle_ts is not None
            and self.equity_history
            and getattr(self, "_equity_candle_ts", None) == candle_ts
        ):
            self.equity_history[-1] = equity
        else:
            self.equity_history.append(equity)
        self._equity_candle_ts = candle_ts

        # Track drawdown
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = (
            ((self.peak_equity - equity) / self.peak_equity * 100) if self.peak_equity > 0 else 0
        )
        if drawdown > self.max_drawdown:
            self.max_drawdown = drawdown

        return self._build_state(regime, strategy, signal, trade)

    def _detected_regime(self) -> Regime:
        if not self.candles or not self.prices:
            return Regime.RANGING
        return RegimeDetector.detect(
            self.candles,
            self.prices,
            self.volatile_atr_mult,
            self.volatile_bb_mult,
            self.trend_ema_ratio,
        )

    def current_drawdown_pct(self) -> float:
        price = self.prices[-1] if self.prices else 0.0
        if price <= 0 or self.peak_equity <= 0:
            return 0.0
        equity = self.balance + self.position.size * price
        return (self.peak_equity - equity) / self.peak_equity * 100.0

    def set_base_remainder(self, gross_base: Optional[float], sold_amount: float) -> None:
        """Keep only coins still owned after an optimistic sell of `sold_amount`.

        `gross_base` is the exchange gross holding before this sell.
        Unknown or non-finite gross leaves the book unchanged.
        """
        if gross_base is None:
            return
        try:
            gross = float(gross_base)
        except (TypeError, ValueError):
            return
        if not math.isfinite(gross) or gross < 0:
            return
        remaining = max(0.0, gross - float(sold_amount))
        # Never adopt coins this engine was not tracking. Only drop a
        # remainder the exchange does not have.
        if remaining >= self.position.size - 1e-12:
            return
        if remaining <= 0:
            # Book the accumulated close P&L like any full close. Zeroing the
            # size alone left realized_pnl on a flat book, and the next round
            # trip inherited it (a real -5 trip was booked as a +4 win).
            self._book_write_off(self.position.size)
            return
        self.position.size = remaining

    @staticmethod
    def _apply_size_multiplier(raw: float) -> float:
        """Pass-through size factor, capped at 1.5.

        Non-finite or negative sends nothing. Values above 1 used to be
        expanded with ``4 ** (raw - 1)`` so 1.5 became 2.0 and undid the
        volatility haircut. 1.5 means 1.5.
        """
        try:
            n = float(raw)
        except (TypeError, ValueError):
            return 0.0
        if n != n or n == float("inf") or n == float("-inf") or n < 0.0:
            return 0.0
        return min(1.5, n)

    def _apply_hold_through(self, regime: Regime, signal: Signal) -> Signal:
        """Hourly rails for the warm-up path: TREND_UP BUY >= 0.65, flatten
        TREND_DOWN, ride mid-UP. The daily trend never passes through here:
        the hourly flatten turned its +8.8%/yr into -1.5%/yr on BTC."""
        if not self.hold_through:
            return signal
        # A rules veto is already HOLD. Do not sell it from this rail.
        if is_rules_force_hold_reason(signal.reason):
            return signal
        # A dump is usually labelled VOLATILE (ATR/BB spike checked first), so
        # the downtrend underneath it has to be tested directly.
        downtrend = regime == Regime.TREND_DOWN or (
            regime == Regime.VOLATILE
            and RegimeDetector.trend_down(self.prices, self.trend_ema_ratio)
        )
        if self.position.size > 0 and downtrend:
            return Signal(
                action=SignalAction.SELL,
                confidence=max(float(signal.confidence), self.HOLD_THROUGH_FLATTEN_CONF),
                reason=f"HOLD_THROUGH:force_flatten|{signal.reason}",
                strategy=Strategy.DEFENSIVE,
                indicators=dict(signal.indicators or {}),
            )
        if signal.action == SignalAction.BUY:
            if regime != Regime.TREND_UP:
                return Signal(
                    action=SignalAction.HOLD,
                    confidence=signal.confidence,
                    reason=(f"HOLD_THROUGH:skip_buy_{regime.value}|{signal.reason}"),
                    strategy=signal.strategy,
                    indicators=dict(signal.indicators or {}),
                )
            if float(signal.confidence) < self.HOLD_THROUGH_BUY_MIN_CONF:
                return Signal(
                    action=SignalAction.HOLD,
                    confidence=signal.confidence,
                    reason=f"HOLD_THROUGH:low_conf|{signal.reason}",
                    strategy=signal.strategy,
                    indicators=dict(signal.indicators or {}),
                )
        _reason_l = (signal.reason or "").lower()
        _midtrend_exit_ok = (
            "extreme overbought" in _reason_l
            or "[qfe profit exit]" in _reason_l
            or "[cross-pair]" in _reason_l
        )
        if (
            signal.action == SignalAction.SELL
            and self.position.size > 0
            and regime == Regime.TREND_UP
            and not _midtrend_exit_ok
        ):
            return Signal(
                action=SignalAction.HOLD,
                confidence=signal.confidence,
                reason=f"HOLD_THROUGH:ride_trend|{signal.reason}",
                strategy=signal.strategy,
                indicators=dict(signal.indicators or {}),
            )
        return signal

    @staticmethod
    def ai_cost_size_factor(expected_profit_usd, decision_cost_usd) -> float:
        """Scale a BUY by whether its expected dollars cover this decision.

        1.0 when the decision was free or the expected profit is unknown
        (same fail-open as the friction gate). 0.0 when the profit does not
        cover the cost. Otherwise the fraction of profit left after the cost.
        """
        try:
            cost = float(decision_cost_usd or 0.0)
        except (TypeError, ValueError):
            return 1.0
        if cost <= 0.0 or not math.isfinite(cost):
            return 1.0
        if expected_profit_usd is None:
            return 1.0
        try:
            profit = float(expected_profit_usd)
        except (TypeError, ValueError):
            return 1.0
        if not math.isfinite(profit) or profit <= cost:
            return 0.0
        return (profit - cost) / profit

    def _expected_move_pct(self, signal: Signal, current_price: float) -> Optional[float]:
        """Strategy-implied expected gross move for a BUY, in percent.

        TREND holds for weeks: one sigma of realized vol over the re-size
        period, never a 1h ATR. Mean-reversion family (MEAN_REVERSION, GRID) targets the Bollinger
        middle band; trend family (MOMENTUM, DEFENSIVE) uses 2x ATR%% as the
        continuation proxy. Returns None when indicators are insufficient —
        the friction gate fails OPEN on missing data (a data gap must not
        silently suppress trading; staleness is R10's job, not this gate's).
        """
        if signal.strategy == Strategy.TREND:
            vol = self.daily_realized_vol_pct()
            return None if vol is None else vol * math.sqrt(self.TREND_RESIZE_DAYS / 365.0)
        ind = signal.indicators or {}
        price = ind.get("price") or current_price
        if not price or price <= 0:
            return None
        if signal.strategy in (Strategy.MEAN_REVERSION, Strategy.GRID):
            mid = ind.get("bb_middle")
            if (not mid or mid <= 0) and len(self.prices) >= 20:
                # execute_signal() builds Signals without indicators (the
                # brain/coordinator path) — recompute from engine history so
                # the gate is live on EVERY execution path, not just tick().
                mid = Indicators.bollinger_bands(list(self.prices))["middle"]
            if mid and mid > 0:
                return abs(mid - price) / price * 100.0
            # MR/GRID targets the BB middle — do not fall through to ATR
            # (wrong proxy). Fail open when mid is unavailable.
            return None
        atr_pct = ind.get("atr_pct")
        if (not atr_pct or atr_pct <= 0) and len(self.candles) >= 15:
            atr = Indicators.atr(list(self.candles))
            atr_pct = (atr / price * 100.0) if atr > 0 else None
        if atr_pct and atr_pct > 0:
            return 2.0 * atr_pct
        return None

    def _maybe_execute(
        self, signal: Signal, size_multiplier: float = 1.0, decision_cost_usd: float = 0.0
    ) -> Optional[Trade]:
        """Execute trade if signal is actionable.

        Entries require ``min_confidence``; exits do **not**. Nothing here can
        trap inventory: a SELL runs whenever a position is above ordermin.

        Informational-only engines (tradable=False) never open a position
        — the agent-level guard (real quote-currency balance) flipped the
        flag because we don't hold the currency needed to fund this pair's
        orders. The signal still exists in state for confluence consumers.
        They CAN still close one: ``tradable`` is derived from the *quote*
        balance, which a SELL does not spend, so gating exits on it stranded
        inventory permanently (the bridge in exit_only drain mode, or a
        satellite whose quote pool emptied while holding the base).
        """
        if not self.prices:
            return None

        # Exit guarantee: a non-tradable engine may still flatten inventory.
        # Entries are refused because we cannot fund them; SELLs spend the
        # base we already hold, so blocking them traps the position.
        if not self.tradable and not (
            signal.action == SignalAction.SELL and self.position.size > 0
        ):
            return None

        # Drain mode: no new entries; exits flow normally (SKIP semantics).
        if self.exit_only and signal.action == SignalAction.BUY:
            return None

        current_price = self.prices[-1]
        if not math.isfinite(current_price) or current_price <= 0:
            return None
        effective_mult = self._apply_size_multiplier(size_multiplier)
        trend = signal.strategy == Strategy.TREND
        # A top-up re-sizes a held position; it is not a new round trip.
        trend_topup = trend and signal.action == SignalAction.BUY and self.position.size > 0

        # Friction expectancy gate (v2.27, entries only): a BUY whose
        # strategy-implied expected move cannot clear a multiple of the
        # round-trip friction (fees + spread) has negative expectancy even
        # when the signal is "right". SKIP semantics — exits are never
        # gated (friction on an open position is sunk; blocking the SELL
        # would trap it). Kill switch: HYDRA_FRICTION_GATE_DISABLED=1.
        if (
            signal.action == SignalAction.BUY
            and not trend_topup
            and os.environ.get("HYDRA_FRICTION_GATE_DISABLED") != "1"
        ):
            expected = self._expected_move_pct(signal, current_price)
            hurdle = self.FRICTION_HURDLE_MULT * self.round_trip_friction_pct()
            if expected is not None and expected < hurdle:
                self.friction_skips += 1
                # Observability: stamp last skip for state/dashboard (SKIP ≠ BLOCK).
                self._last_friction_skip = {
                    "expected_move_pct": expected,
                    "hurdle_pct": hurdle,
                    "reason": signal.reason,
                }
                return None

        if signal.action == SignalAction.BUY and signal.confidence >= self.sizer.min_confidence:
            if trend:
                # Buy up to the vol-targeted share of the position cap.
                # Every de-risking multiplier scales the target itself.
                target = self._trend_target_notional(current_price, effective_mult)
                size = max(0.0, target - self.position.size * current_price) / current_price
            else:
                size = effective_mult * self.sizer.calculate(
                    signal.confidence, self.balance, current_price, self.asset
                )
            # PR-B: hard risk caps AFTER size_multiplier (B1) and against
            # gross inventory (B2). Advertised max_position_pct is the
            # ceiling on total position notional / equity — not a pre-mult
            # Kelly-only clamp that mult could defeat up to ~80% cash.
            if current_price > 0:
                equity = self.balance + self.position.size * current_price
                max_notional = equity * self.sizer.max_position_pct
                current_notional = self.position.size * current_price
                room_units = max(0.0, max_notional - current_notional) / current_price
                max_cash_units = self.balance / current_price
                size = min(size, room_units, max_cash_units)
                # Re-assert the exchange floors: the caps above can shrink a
                # valid size to dust that Kraken rejects on every tick.
                if not self._clears_minimums(size, current_price):
                    size = 0.0
            if size > 0 and decision_cost_usd:
                expected = self._expected_move_pct(signal, current_price)
                notional = size * current_price
                profit = None if expected is None else notional * (expected / 100.0)
                factor = self.ai_cost_size_factor(profit, decision_cost_usd)
                if factor < 1.0:
                    self._last_ai_cost_scale = {
                        "expected_profit_usd": profit,
                        "decision_cost_usd": float(decision_cost_usd),
                        "factor": factor,
                    }
                if factor <= 0.0:
                    size = 0.0
                elif factor < 1.0:
                    size *= factor
                    if not self._clears_minimums(size, current_price):
                        size = 0.0
            if size > 0:
                cost = size * current_price
                # Update position (average in)
                if self.position.size > 0:
                    total_size = self.position.size + size
                    self.position.avg_entry = (
                        self.position.avg_entry * self.position.size + current_price * size
                    ) / total_size
                    self.position.size = total_size
                    # Update params to latest on average-in
                    self.position.params_at_entry = self.snapshot_params()
                else:
                    self.position.size = size
                    self.position.avg_entry = current_price
                    self.position.params_at_entry = self.snapshot_params()

                self.balance -= cost
                if trend:
                    self._trend_sized_day = self._today()

                trade = Trade(
                    action="BUY",
                    asset=self.asset,
                    price=current_price,
                    amount=size,
                    value=cost,
                    reason=signal.reason,
                    confidence=signal.confidence,
                    strategy=signal.strategy.value,
                )
                self.trades.append(trade)
                return trade

        elif signal.action == SignalAction.SELL and self.position.size > 0:
            # 0 means do not send. A partial penalty still full-closes.
            # Protected flattens are exempt: the rules
            # stack can zero the multiplier on an exit the rail already chose.
            if effective_mult <= 0 and not is_protected_flatten_reason(signal.reason):
                return None
            # PR-A / A2: exits ignore min_confidence. Kelly sizes entries only.
            # Soft DEFENSIVE/GRID SELL signals (conf 0.50–0.64) must still
            # flatten inventory — reusing the entry floor trapped longs in
            # TREND_DOWN (audit: 200+ dead SELLs / SOL-year).
            # Full-close only (Fix 6): spot-only half-exit does not reduce risk
            # proportionally; it delays the exit to a worse price.
            min_size = self.sizer.min_order_size(self.asset)
            if min_size is None:
                min_size = 0.0
            if min_size > 0 and self.position.size < min_size:
                # PR-C / C4: write off unsellable dust instead of leaving a
                # permanent [0, ordermin) bag that blocks state forever.
                written = self.write_off_dust(reason="unsellable_below_ordermin")
                if written > 0:
                    return None  # dust cleared; no exchange sell
                return None
            sell_amount = self.position.size  # Full close
            if trend and is_trend_trim_reason(signal.reason):
                # The one partial sell: back to the vol-targeted size.
                rebalance = self._trend_rebalance()
                if rebalance is None or rebalance[0] != "trim":
                    return None
                sell_amount = min(self.position.size, rebalance[1])
                if self.position.size - sell_amount < min_size:
                    sell_amount = self.position.size  # never leave dust
            revenue = sell_amount * current_price
            profit = (current_price - self.position.avg_entry) * sell_amount
            # Capture params before position state is cleared
            entry_params = self.position.params_at_entry

            self.balance += revenue
            self.position.size -= sell_amount
            if trend and self.position.size > 0:
                self._trend_sized_day = self._today()
            self.position.realized_pnl += profit
            total_profit = profit  # default: single-leg profit
            position_closed = False
            dust_threshold = min_size * 0.1 if min_size > 0 else 0.00001
            if self.position.size < dust_threshold:
                self.position.size = 0.0
                self.position.avg_entry = 0.0
                position_closed = True
                # Only count as a completed trade when position is fully closed.
                # Use accumulated realized PnL so partial sells at different
                # confidence levels are tallied correctly (previously only the
                # final leg's profit was used to decide win vs loss).
                total_profit = self.position.realized_pnl
                self.total_trades += 1
                if total_profit > 0:
                    self.win_count += 1
                    self.gross_profit += total_profit
                else:
                    # Break-even (== 0) counts as loss per industry standard:
                    # zero gain after fees and opportunity cost is not a win.
                    self.loss_count += 1
                    self.gross_loss += abs(total_profit)
                self.position.params_at_entry = None
                self.position.realized_pnl = 0.0

            trade = Trade(
                action="SELL",
                asset=self.asset,
                price=current_price,
                amount=sell_amount,
                value=revenue,
                reason=signal.reason,
                confidence=signal.confidence,
                strategy=signal.strategy.value,
                # On full close, report total accumulated P&L; on partial, just this leg
                profit=total_profit if position_closed else profit,
                # Preserve entry params for tuner — cleared from position on close
                params_at_entry=entry_params if position_closed else None,
            )
            self.trades.append(trade)
            return trade

        return None

    def execute_signal(
        self,
        action: str,
        confidence: float,
        reason: str = "",
        strategy: str = "MOMENTUM",
        size_multiplier: float = 1.0,
        decision_cost_usd: float = 0.0,
    ) -> Optional[Trade]:
        """Execute a trade based on an externally-provided signal.

        Use after tick(generate_only=True) to execute with a (possibly modified)
        signal from an AI brain or cross-pair coordinator.

        Args:
            action: "BUY", "SELL", or "HOLD"
            confidence: Signal confidence 0-1
            reason: Human-readable reason string
            strategy: Strategy name for logging
            size_multiplier: Brain-derived sizing multiplier (default 1.0).
                Pass-through, capped at 1.5. Non-finite or negative sends nothing.

        Returns:
            Trade if executed, None otherwise
        """
        try:
            sig_action = SignalAction(action)
        except ValueError:
            return None
        try:
            sig_strategy = Strategy(strategy)
        except ValueError:
            sig_strategy = Strategy.MOMENTUM

        signal = Signal(
            action=sig_action,
            confidence=confidence,
            reason=reason,
            strategy=sig_strategy,
        )
        # Re-apply rails on external execute (brain/coordinator cannot bypass).
        want = self.daily_trend_long()
        if want is not None:
            # The daily trend is its own rail. Nothing external (LLM, cached
            # verdict, coordinator) may enter against it, add outside a due
            # re-size, or sell a position it wants to hold.
            rebalance = self._trend_rebalance()
            side = rebalance[0] if rebalance else None
            if signal.action == SignalAction.BUY:
                if not want or (self.position.size > 0 and side != "topup"):
                    return None
            elif signal.action == SignalAction.SELL and want:
                if not (is_trend_trim_reason(signal.reason) and side == "trim"):
                    return None
            signal.strategy = Strategy.TREND
        elif signal.action == SignalAction.BUY and self.trend_overlay and not self.intraday_entries:
            return None
        elif self.hold_through:
            if self.candles and self.prices:
                regime = RegimeDetector.detect(
                    self.candles,
                    self.prices,
                    self.volatile_atr_mult,
                    self.volatile_bb_mult,
                    self.trend_ema_ratio,
                )
                signal = self._apply_hold_through(regime, signal)
                if signal.action == SignalAction.HOLD:
                    return None
            elif signal.action == SignalAction.BUY:
                # v2.27.6: fail-closed on BUY when history insufficient for rails.
                # SELL with open inventory still proceeds via _maybe_execute.
                return None
        return self._maybe_execute(
            signal,
            size_multiplier=size_multiplier,
            decision_cost_usd=decision_cost_usd,
        )

    def snapshot_params(self) -> Dict[str, float]:
        """Return a snapshot of the current tunable parameters."""
        return {
            "volatile_atr_mult": self.volatile_atr_mult,
            "volatile_bb_mult": self.volatile_bb_mult,
            "trend_ema_ratio": self.trend_ema_ratio,
            "momentum_rsi_lower": self.momentum_rsi_lower,
            "momentum_rsi_upper": self.momentum_rsi_upper,
            "mean_reversion_rsi_buy": self.mean_reversion_rsi_buy,
            "mean_reversion_rsi_sell": self.mean_reversion_rsi_sell,
            "min_confidence_threshold": self.sizer.min_confidence,
        }

    def apply_tuned_params(self, params: Dict[str, float]):
        """Apply saved or overridden settings (hydra_tuner.load_params).

        Defense-in-depth: every value is clamped to ``PARAM_BOUNDS`` before
        it touches engine state. The tuner already clamps on its side, but
        this method is also fed by the per-pair ``hydra_params_<pair>.json``
        file at startup (``hydra_agent`` load path) and by backtest/shadow
        overrides — any of which could carry an out-of-range or corrupted
        value. Unknown keys are ignored (a contract relied on by
        ``hydra_backtest_server``). A degenerate RSI band (lower >= upper)
        would silently suppress all momentum/mean-reversion signals, so the
        coupling is enforced after clamping and rejected (left unchanged)
        rather than applied.
        """
        # Deferred import: tuner does not import engine, so this is safe and
        # keeps the engine free of a module-level dependency on the tuner.
        from hydra_tuner import PARAM_BOUNDS

        def _clamp(key: str) -> Optional[float]:
            if key not in params:
                return None
            try:
                val = float(params[key])
            except (TypeError, ValueError):
                return None
            lo, hi = PARAM_BOUNDS[key]
            return max(lo, min(hi, val))

        atr_mult = _clamp("volatile_atr_mult")
        if atr_mult is not None:
            self.volatile_atr_mult = atr_mult
        bb_mult = _clamp("volatile_bb_mult")
        if bb_mult is not None:
            self.volatile_bb_mult = bb_mult
        ema_ratio = _clamp("trend_ema_ratio")
        if ema_ratio is not None:
            self.trend_ema_ratio = ema_ratio

        # Momentum RSI band — apply only if the (clamped) pair is coherent.
        mom_lo = _clamp("momentum_rsi_lower")
        mom_hi = _clamp("momentum_rsi_upper")
        eff_lo = mom_lo if mom_lo is not None else self.momentum_rsi_lower
        eff_hi = mom_hi if mom_hi is not None else self.momentum_rsi_upper
        if eff_lo < eff_hi:
            if mom_lo is not None:
                self.momentum_rsi_lower = mom_lo
            if mom_hi is not None:
                self.momentum_rsi_upper = mom_hi
        elif mom_lo is not None or mom_hi is not None:
            print(
                f"  [TUNE] rejected momentum RSI band lower={eff_lo} >= "
                f"upper={eff_hi} — keeping existing "
                f"({self.momentum_rsi_lower}/{self.momentum_rsi_upper})"
            )

        # Mean-reversion RSI band — same coherence guard.
        mr_buy = _clamp("mean_reversion_rsi_buy")
        mr_sell = _clamp("mean_reversion_rsi_sell")
        eff_buy = mr_buy if mr_buy is not None else self.mean_reversion_rsi_buy
        eff_sell = mr_sell if mr_sell is not None else self.mean_reversion_rsi_sell
        if eff_buy < eff_sell:
            if mr_buy is not None:
                self.mean_reversion_rsi_buy = mr_buy
            if mr_sell is not None:
                self.mean_reversion_rsi_sell = mr_sell
        elif mr_buy is not None or mr_sell is not None:
            print(
                f"  [TUNE] rejected mean-reversion RSI band buy={eff_buy} >= "
                f"sell={eff_sell} — keeping existing "
                f"({self.mean_reversion_rsi_buy}/{self.mean_reversion_rsi_sell})"
            )

        min_conf = _clamp("min_confidence_threshold")
        if min_conf is not None:
            self.sizer.min_confidence = min_conf

    def snapshot_position(self) -> Dict[str, Any]:
        """Snapshot position/balance state for rollback on failed exchange orders."""
        return {
            "balance": self.balance,
            "position_size": self.position.size,
            "position_avg_entry": self.position.avg_entry,
            "position_realized_pnl": self.position.realized_pnl,
            "position_params_at_entry": self.position.params_at_entry,
            "total_trades": self.total_trades,
            "win_count": self.win_count,
            "loss_count": self.loss_count,
            "trades_len": len(self.trades),
            # tick() updates these before we know if the exchange accepted the order.
            # Capture them so the non-brain path can restore on failed orders.
            "equity_history_len": len(self.equity_history),
            "peak_equity": self.peak_equity,
            "max_drawdown": self.max_drawdown,
            # _maybe_execute updates these on position-closing SELLs before
            # the exchange confirms — must rollback on rejection.
            "gross_profit": self.gross_profit,
            "gross_loss": self.gross_loss,
            # tradable flag — informational-only engines cannot place orders.
            # Persisted so --resume doesn't silently re-enable a pair whose
            # quote currency the user no longer holds.
            "tradable": self.tradable,
            # A cancelled re-size must not count as done.
            "trend_sized_day": self._trend_sized_day,
        }

    def restore_position(self, snap: Dict[str, Any]) -> None:
        """Restore position/balance state from snapshot (rollback failed trade)."""
        self.balance = snap["balance"]
        self.position.size = snap["position_size"]
        self.position.avg_entry = snap["position_avg_entry"]
        self.position.realized_pnl = snap["position_realized_pnl"]
        self.position.params_at_entry = snap["position_params_at_entry"]
        self.total_trades = snap["total_trades"]
        self.win_count = snap["win_count"]
        self.loss_count = snap["loss_count"]
        self.trades = self.trades[: snap["trades_len"]]
        # Restore analytics state that tick() may have updated before rollback
        self.equity_history = self.equity_history[: snap["equity_history_len"]]
        self.peak_equity = snap["peak_equity"]
        self.max_drawdown = snap["max_drawdown"]
        self._trend_sized_day = snap.get("trend_sized_day", self._trend_sized_day)
        self.gross_profit = snap["gross_profit"]
        self.gross_loss = snap["gross_loss"]
        # Backward-compat: snapshots written before v2.11.0 have no
        # "tradable" field; default to True so resumed sessions behave
        # identically to pre-flag behavior until the agent refreshes.
        self.tradable = snap.get("tradable", True)

    def true_up_fill(
        self,
        side: str,
        amount: float,
        fill_price: float,
        pre_trade_snapshot: Optional[Dict[str, Any]] = None,
        reason: str = "fill_true_up",
        strategy: Optional[str] = None,
        confidence: float = 0.0,
    ) -> bool:
        """PR-C / C1: rewrite engine books to exchange fill price/amount.

        Restores ``pre_trade_snapshot`` then applies the fill at
        ``fill_price``. Used for both full FILLED and partial events so
        avg_entry / balance match Kraken truth (not candle close).
        Returns True if true-up applied, False if skipped (no snapshot).
        An unknown side returns False before any restore.
        """
        side_u = (side or "").strip().upper()
        if side_u not in ("BUY", "SELL"):
            return False
        if amount <= 0 or fill_price <= 0:
            return False
        if pre_trade_snapshot is None:
            return False
        self.restore_position(pre_trade_snapshot)
        try:
            sig_strategy = Strategy(strategy)
        except ValueError:
            sig_strategy = Strategy.MOMENTUM
        if side_u == "BUY":
            self._apply_buy_fill(amount, fill_price, reason, sig_strategy, confidence)
        else:
            self._apply_sell_fill(amount, fill_price, reason, sig_strategy, confidence)
        return True

    def write_off_dust(self, reason: str = "dust_write_off") -> float:
        """PR-C / C4: zero position residue in [0, ordermin) that cannot sell.

        Returns the written-off size (0 if nothing done).
        """
        min_size = self.sizer.min_order_size(self.asset)
        size = self.position.size
        if size <= 0:
            return 0.0
        if min_size is None or size >= min_size:
            return 0.0
        # Anything below ordermin is unsellable on Kraken — clear books.
        return self._book_write_off(size)

    def _book_write_off(self, size: float) -> float:
        leftover = float(self.position.realized_pnl or 0.0)
        self.position.size = 0.0
        self.position.avg_entry = 0.0
        self.position.params_at_entry = None
        self.position.unrealized_pnl = 0.0
        # Book accumulated close P&L the same as a full SELL, then clear.
        # Dropping it here discarded the closed-leg stats on the next
        # write-off after a partial that left residue in [0.1×ordermin, ordermin).
        if leftover != 0.0:
            self.total_trades += 1
            if leftover > 0:
                self.win_count += 1
                self.gross_profit += leftover
            else:
                self.loss_count += 1
                self.gross_loss += abs(leftover)
        self.position.realized_pnl = 0.0
        return size

    def write_off_position(self, reason: str = "exchange_balance_below_ordermin") -> float:
        """Zero the whole book when the exchange gross base is unsellable.

        `write_off_dust` only clears a size below ordermin. This clears a
        larger engine book after the caller has checked gross and staked.
        """
        del reason
        size = self.position.size
        if size <= 0:
            return 0.0
        return self._book_write_off(size)

    def reconcile_partial_fill(
        self,
        side: str,
        placed_amount: float,
        vol_exec: float,
        limit_price: float,
        pre_trade_snapshot: Optional[Dict[str, Any]] = None,
        reason: str = "partial_fill_reconcile",
        strategy: str = "MOMENTUM",
        confidence: float = 0.0,
    ) -> None:
        """Correct engine state after a PARTIALLY_FILLED (or full true-up) event.

        At execute_signal time, the engine optimistically committed the full
        `placed_amount` to position/balance. The exchange actually filled only
        `vol_exec` (or full at a different price). Preferred path: restore
        snapshot + replay filled amount at fill price (PR-C true-up).

        When `pre_trade_snapshot` is None (resume-path: previous session's
        snapshot wasn't persisted), we fall back to arithmetic reversal and
        accept avg_entry drift.

        Args:
            side: "BUY" or "SELL"
            placed_amount: What execute_signal was told to commit
            vol_exec: What actually filled on the exchange
            limit_price: The fill / limit price to book
            pre_trade_snapshot: Snapshot from snapshot_position() taken before
                execute_signal was called. Preferred path.
            reason / strategy / confidence: carried into the replayed Trade
                for audit trail.
        """
        if placed_amount <= 0:
            return
        if vol_exec < 0:
            vol_exec = 0.0

        # PR-C: always prefer restore+replay when snapshot exists — even on
        # full fills — so avg_entry tracks exchange fill price not candle close.
        if pre_trade_snapshot is not None:
            if vol_exec <= 0:
                self.restore_position(pre_trade_snapshot)
                return
            self.true_up_fill(
                side=side,
                amount=float(vol_exec),
                fill_price=float(limit_price),
                pre_trade_snapshot=pre_trade_snapshot,
                reason=reason,
                strategy=strategy,
                confidence=confidence,
            )
            if vol_exec < placed_amount * 0.999999:
                # Partly filled: the rest of the re-size is still owed.
                self._trend_sized_day = pre_trade_snapshot.get("trend_sized_day")
            return

        # Full fill without snapshot — nothing arithmetic to reverse
        if vol_exec >= placed_amount * 0.999999:  # float-safe
            return

        # Fallback: no snapshot available (resume-path). Arithmetic reversal
        # of the unfilled delta. Cannot recover exact avg_entry weighting if
        # the original trade was an average-in — we accept that drift and log.
        unfilled = placed_amount - vol_exec
        if side.upper() == "BUY":
            # BUY over-committed: refund unfilled quote, remove unfilled base
            self.balance += unfilled * limit_price
            self.position.size = max(0.0, self.position.size - unfilled)
            if self.position.size == 0.0:
                self.position.avg_entry = 0.0
        elif side.upper() == "SELL":
            # SELL over-committed: remove unfilled quote we optimistically
            # took in, add unfilled base back to position
            self.balance -= unfilled * limit_price
            self.position.size += unfilled

    def _apply_buy_fill(
        self,
        amount: float,
        price: float,
        reason: str,
        strategy: Strategy,
        confidence: float,
    ) -> None:
        """Mirror of the BUY state-mutation in _maybe_execute, but with an
        exogenous `amount` (no sizer). Used only by reconcile_partial_fill
        after restore_position. Mutates position / balance / trades."""
        cost = amount * price
        if self.position.size > 0:
            total_size = self.position.size + amount
            self.position.avg_entry = (
                self.position.avg_entry * self.position.size + price * amount
            ) / total_size
            self.position.size = total_size
            self.position.params_at_entry = self.snapshot_params()
        else:
            self.position.size = amount
            self.position.avg_entry = price
            self.position.params_at_entry = self.snapshot_params()
        self.balance -= cost
        if strategy == Strategy.TREND:
            self._trend_sized_day = self._today()
        self.trades.append(
            Trade(
                action="BUY",
                asset=self.asset,
                price=price,
                amount=amount,
                value=cost,
                reason=reason,
                confidence=confidence,
                strategy=strategy.value,
            )
        )

    def _apply_sell_fill(
        self,
        amount: float,
        price: float,
        reason: str,
        strategy: Strategy,
        confidence: float,
    ) -> None:
        """Mirror of the SELL state-mutation in _maybe_execute, but with an
        exogenous `amount`. Bypasses ordermin / dust checks (the exchange
        already accepted and filled this amount)."""
        if amount <= 0 or self.position.size <= 0:
            return
        amount = min(amount, self.position.size)  # never oversell
        revenue = amount * price
        profit = (price - self.position.avg_entry) * amount
        entry_params = self.position.params_at_entry
        min_size = self.sizer.min_order_size(self.asset)
        if min_size is None:
            min_size = 0.0
        self.balance += revenue
        self.position.size -= amount
        if strategy == Strategy.TREND and self.position.size > 0:
            self._trend_sized_day = self._today()
        self.position.realized_pnl += profit
        total_profit = profit
        position_closed = False
        dust_threshold = min_size * 0.1 if min_size > 0 else 0.00001
        if self.position.size < dust_threshold:
            self.position.size = 0.0
            self.position.avg_entry = 0.0
            position_closed = True
            total_profit = self.position.realized_pnl
            self.total_trades += 1
            if total_profit > 0:
                self.win_count += 1
                self.gross_profit += total_profit
            else:
                self.loss_count += 1
                self.gross_loss += abs(total_profit)
            self.position.params_at_entry = None
            self.position.realized_pnl = 0.0
        self.trades.append(
            Trade(
                action="SELL",
                asset=self.asset,
                price=price,
                amount=amount,
                value=revenue,
                reason=reason,
                confidence=confidence,
                strategy=strategy.value,
                profit=total_profit if position_closed else profit,
                params_at_entry=entry_params if position_closed else None,
            )
        )

    def snapshot_runtime(self) -> Dict[str, Any]:
        """Serialize full engine runtime state for session persistence.

        HF-004 fix: trades list is now included. Prior versions omitted it,
        causing trades_list_len=0 while total_trades>0 on every --resume,
        breaking per-pair P&L and tuner analytics that iterate over trades.
        """
        return {
            "asset": self.asset,
            "initial_balance": self.initial_balance,
            "balance": self.balance,
            "position": {
                "asset": self.position.asset,
                "size": self.position.size,
                "avg_entry": self.position.avg_entry,
                "unrealized_pnl": self.position.unrealized_pnl,
                "params_at_entry": self.position.params_at_entry,
                "realized_pnl": self.position.realized_pnl,
            },
            "peak_equity": self.peak_equity,
            "max_drawdown": self.max_drawdown,
            "win_count": self.win_count,
            "loss_count": self.loss_count,
            "total_trades": self.total_trades,
            "tick_count": self.tick_count,
            "gross_profit": self.gross_profit,
            "gross_loss": self.gross_loss,
            "equity_history": self.equity_history[-500:],
            "trades": [
                {
                    "action": t.action,
                    "asset": t.asset,
                    "price": t.price,
                    "amount": t.amount,
                    "value": t.value,
                    "reason": t.reason,
                    "confidence": t.confidence,
                    "strategy": t.strategy,
                    "timestamp": t.timestamp,
                    "profit": t.profit,
                    "params_at_entry": t.params_at_entry,
                }
                for t in self.trades[-500:]  # Bounded to prevent unbounded snapshot growth
            ],
            "candles": [
                {
                    "open": c.open,
                    "high": c.high,
                    "low": c.low,
                    "close": c.close,
                    "volume": c.volume,
                    "timestamp": c.timestamp,
                }
                for c in self.candles[-self.MAX_CANDLES :]
            ],
            # v2.28 trend overlay: daily closes span far more history than
            # the candle window — they must survive --resume or the sma200
            # would need 200 live days to re-warm.
            "daily_closes": [[d, c] for d, c in self._daily_closes],
            "don_state": self._don_state,
            "trend_sized_day": self._trend_sized_day,
        }

    def restore_runtime(self, snapshot: Dict[str, Any]):
        """Restore engine runtime state from a snapshot produced by snapshot_runtime."""
        if not snapshot:
            return
        # v2.28 trend overlay state. Restored FIRST so the candle replay
        # below extends (never regresses) the daily series; malformed rows
        # are dropped rather than poisoning the ensemble.
        restored_dc: List[Tuple[int, float]] = []
        for row in snapshot.get("daily_closes") or []:
            try:
                day, close = int(row[0]), float(row[1])
            except (TypeError, ValueError, IndexError):
                continue
            if close > 0 and (not restored_dc or day > restored_dc[-1][0]):
                restored_dc.append((day, close))
        self._daily_closes = restored_dc[-self.MAX_DAILY_CLOSES :]
        self._trend_cache = None
        try:
            self._don_state = 1 if int(snapshot.get("don_state") or 0) == 1 else 0
        except (TypeError, ValueError):
            self._don_state = 0
        sized = snapshot.get("trend_sized_day")
        self._trend_sized_day = sized if type(sized) is int else None
        self.initial_balance = float(snapshot.get("initial_balance", self.initial_balance))
        self.balance = float(snapshot.get("balance", self.balance))
        p = snapshot.get("position", {})
        self.position = Position(
            asset=p.get("asset", self.asset),
            size=float(p.get("size", 0.0)),
            avg_entry=float(p.get("avg_entry", 0.0)),
            unrealized_pnl=float(p.get("unrealized_pnl", 0.0)),
            params_at_entry=p.get("params_at_entry"),
            realized_pnl=float(p.get("realized_pnl", 0.0)),
        )
        self.peak_equity = float(snapshot.get("peak_equity", self.initial_balance))
        self.max_drawdown = float(snapshot.get("max_drawdown", 0.0))
        self.win_count = int(snapshot.get("win_count", 0))
        self.loss_count = int(snapshot.get("loss_count", 0))
        self.total_trades = int(snapshot.get("total_trades", 0))
        self.tick_count = int(snapshot.get("tick_count", 0))
        self.gross_profit = float(snapshot.get("gross_profit", 0.0))
        self.gross_loss = float(snapshot.get("gross_loss", 0.0))
        self.equity_history = list(snapshot.get("equity_history", []))
        # HF-004 fix: restore trades list. Defensive: tolerate legacy snapshots
        # (no trades key), malformed rows, and missing optional fields.
        self.trades = []
        dropped_trades = 0
        for raw in snapshot.get("trades", []):
            if not isinstance(raw, dict):
                dropped_trades += 1
                continue
            try:
                self.trades.append(
                    Trade(
                        action=str(raw.get("action", "")),
                        asset=str(raw.get("asset", self.asset)),
                        price=float(raw.get("price", 0.0)),
                        amount=float(raw.get("amount", 0.0)),
                        value=float(raw.get("value", 0.0)),
                        reason=str(raw.get("reason", "")),
                        confidence=float(raw.get("confidence", 0.0)),
                        strategy=str(raw.get("strategy", "MOMENTUM")),
                        timestamp=float(raw.get("timestamp", time.time())),
                        profit=raw.get("profit"),
                        params_at_entry=raw.get("params_at_entry"),
                    )
                )
            except (TypeError, ValueError, KeyError):
                dropped_trades += 1
                continue  # drop malformed rows; don't crash tick loop
        if dropped_trades:
            print(
                f"  [restore_runtime] {self.asset}: dropped "
                f"{dropped_trades} malformed trade row(s) from snapshot",
                file=sys.stderr,
            )
        self.candles = []
        self.prices = []
        self.signed_volumes = []
        dropped_candles = 0
        for raw in snapshot.get("candles", []):
            if not isinstance(raw, dict):
                dropped_candles += 1
                continue
            # Skip candles without a timestamp rather than fabricating
            # time.time() — injecting "now" on restore corrupts the time
            # ordering the Sharpe calculation and ATR-series rely on.
            ts_raw = raw.get("timestamp")
            if ts_raw is None:
                dropped_candles += 1
                continue
            try:
                c = Candle(
                    open=float(raw.get("open", 0)),
                    high=float(raw.get("high", 0)),
                    low=float(raw.get("low", 0)),
                    close=float(raw.get("close", 0)),
                    volume=float(raw.get("volume", 0.0)),
                    timestamp=float(ts_raw),
                )
                self.candles.append(c)
                self.prices.append(c.close)
                # v2.14: rebuild signed-volume series on restore so CVD
                # divergence is available immediately after --resume,
                # not after another candle_interval × 8 of warmup.
                self.signed_volumes.append(_chaikin_signed_volume(c))
            except (TypeError, ValueError, KeyError):
                dropped_candles += 1
                continue  # drop malformed candle rows
        if dropped_candles:
            print(
                f"  [restore_runtime] {self.asset}: dropped "
                f"{dropped_candles} malformed candle row(s) from snapshot",
                file=sys.stderr,
            )

    def _candle_status(self) -> str:
        """Check if the latest candle is still forming or closed."""
        if not self.candles:
            return "unknown"
        age = time.time() - self.candles[-1].timestamp
        if age < self.candle_interval * 60:
            return "forming"
        return "closed"

    def _build_state(
        self,
        regime: Regime,
        strategy: Strategy,
        signal: Signal,
        trade: Optional[Trade] = None,
    ) -> Dict[str, Any]:
        """Build complete state dictionary for reporting."""
        current_price = self.prices[-1] if self.prices else 0
        equity = self.balance + (self.position.size * current_price)
        # Stable-quoted pairs (USD, USDC, USDT) report dollar values to 2 decimals;
        # crypto-quoted pairs need full 8.
        quote = self.asset.split("/")[1].upper() if "/" in self.asset else ""
        is_usd_pair = quote in STABLE_QUOTES
        value_decimals = 2 if is_usd_pair else 8
        pnl_pct = (
            ((equity - self.initial_balance) / self.initial_balance * 100)
            if self.initial_balance > 0
            else 0
        )
        win_rate = (
            (self.win_count / (self.win_count + self.loss_count) * 100)
            if (self.win_count + self.loss_count) > 0
            else 0
        )

        # Sharpe estimate from equity curve
        sharpe = self._calc_sharpe()

        # Trend & volatility (same indicators RegimeDetector uses, surfaced for AI agents)
        atr_val = Indicators.atr(self.candles) if len(self.candles) > 14 else 0.0
        ema20 = Indicators.ema(self.prices, 20) if len(self.prices) >= 20 else current_price
        ema50 = Indicators.ema(self.prices, 50) if len(self.prices) >= 50 else current_price
        atr_pct = (atr_val / current_price * 100) if current_price > 0 else 0.0

        # Volume stats
        vol_current = self.candles[-1].volume if self.candles else 0.0
        vol_window = self.candles[-20:] if self.candles else []
        vol_avg = (sum(c.volume for c in vol_window) / len(vol_window)) if vol_window else 0.0
        daily_score = self.daily_trend_score()

        state = {
            "tick": self.tick_count,
            "timestamp": time.time(),
            "asset": self.asset,
            "price": round(current_price, 8),
            "regime": regime.value,
            "strategy": strategy.value,
            "signal": {
                "action": signal.action.value,
                "confidence": round(signal.confidence, 4),
                "reason": signal.reason,
            },
            "friction_skips": self.friction_skips,
            "friction_skip": self._last_friction_skip,
            "position": {
                "size": round(self.position.size, 8),
                "avg_entry": round(self.position.avg_entry, 8),
                "unrealized_pnl": round(self.position.unrealized_pnl, value_decimals),
            },
            "portfolio": {
                "balance": round(self.balance, value_decimals),
                "equity": round(equity, value_decimals),
                "pnl_pct": round(pnl_pct, 4),
                "max_drawdown_pct": round(self.max_drawdown, 4),
                # Drawdown NOW (equity vs peak). Every risk mandate keys off
                # this; max_drawdown_pct is a monotone record nothing lowers.
                "current_drawdown_pct": round(self.current_drawdown_pct(), 4),
                "peak_equity": round(self.peak_equity, value_decimals),
            },
            "performance": {
                "total_trades": self.total_trades,
                "win_count": self.win_count,
                "loss_count": self.loss_count,
                "win_rate_pct": round(win_rate, 2),
                "sharpe_estimate": round(sharpe, 4),
            },
            "trend": {
                "ema20": round(ema20, 8),
                "ema50": round(ema50, 8),
            },
            "trend_overlay": {
                "enabled": bool(self.trend_overlay),
                "score": round(daily_score, 2) if daily_score is not None else None,
                "long": self.daily_trend_long(),
                "vol_mult": round(self._trend_vol_multiplier(), 2),
                "exposure": (
                    round(self.position.size * current_price / equity, 4) if equity > 0 else 0.0
                ),
                "target_exposure": (
                    round(self.sizer.max_position_pct * self._trend_vol_multiplier(), 4)
                    if self.daily_trend_long()
                    else 0.0
                ),
                "plan": self.trend_plan() if self.trend_overlay else None,
            },
            "volatility": {
                "atr": round(atr_val, 8),
                "atr_pct": round(atr_pct, 4),
            },
            "volume": {
                "current": round(vol_current, 4),
                "avg_20": round(vol_avg, 4),
            },
            "candle_interval": self.candle_interval,
            "candle_status": self._candle_status(),
            # Exposed so CrossPairCoordinator Rule 3 can refuse swaps into an
            # informational-only (unfunded) bridge before the agent dashboard
            # layer stamps tradable again later in the tick.
            "tradable": bool(self.tradable),
            "indicators": signal.indicators if signal.indicators else {},
            "candles": [
                {"o": c.open, "h": c.high, "l": c.low, "c": c.close, "t": c.timestamp}
                for c in self.candles[-100:]
            ],
        }

        if trade:
            # Prices and amounts always use full precision (8 decimals) — critical
            # for BTC-denominated pairs like SOL/BTC where price ≈ 0.0015.
            # Dollar values (value, profit) use 2 decimals for stable-quoted pairs,
            # 8 for crypto-denominated pairs.
            quote = self.asset.split("/")[1].upper() if "/" in self.asset else ""
            is_usd_pair = quote in STABLE_QUOTES
            value_decimals = 2 if is_usd_pair else 8
            state["last_trade"] = {
                "action": trade.action,
                "price": round(trade.price, 8),
                "amount": round(trade.amount, 8),
                "value": round(trade.value, value_decimals),
                "reason": trade.reason,
                "confidence": round(trade.confidence, 4),
                "profit": round(trade.profit, value_decimals) if trade.profit is not None else None,
                "params_at_entry": trade.params_at_entry,
            }

        return state

    def _calc_sharpe(self) -> float:
        """Estimate Sharpe ratio from equity history.

        Annualisation is derived from observed candle timestamp deltas (median),
        not the nominal candle_interval, so mismatches between configuration
        and exchange cadence do not skew the result.
        """
        if len(self.equity_history) < 30:
            return 0.0
        recent = self.equity_history[-60:]
        returns = [
            (recent[i] - recent[i - 1]) / recent[i - 1]
            for i in range(1, len(recent))
            if recent[i - 1] > 0
        ]
        if len(returns) < 2:
            return 0.0
        avg = sum(returns) / len(returns)
        var = sum((r - avg) ** 2 for r in returns) / (len(returns) - 1)
        if var <= 0:
            return 0.0
        std = math.sqrt(var)
        # Observed period length — median of candle timestamp deltas.
        # Falls back to nominal candle_interval when observed cadence is
        # synthetic (sub-second) or unavailable (no candles).
        period_seconds = 0.0
        if len(self.candles) >= 3:
            deltas = sorted(
                self.candles[i].timestamp - self.candles[i - 1].timestamp
                for i in range(1, len(self.candles))
                if self.candles[i].timestamp > self.candles[i - 1].timestamp
            )
            if deltas:
                period_seconds = deltas[len(deltas) // 2]
        if period_seconds < 1.0:
            period_seconds = float(self.candle_interval) * 60.0
        periods_per_year = (365.25 * 24.0 * 3600.0) / period_seconds
        return (avg / std) * math.sqrt(periods_per_year)

    def get_performance_report(self) -> str:
        """Generate a formatted performance report."""
        if not self.prices:
            return "No data yet."

        current_price = self.prices[-1]
        equity = self.balance + self.position.size * current_price
        pnl = equity - self.initial_balance
        # Guarded like the identical expression in _build_state. The agent
        # sets initial_balance = 0.0 for signal-only / informational engines
        # (bridge with no position, non-stable quote with no holding), and
        # _print_final_report loops every pair OUTSIDE the tick try/except —
        # one zero-balance engine aborted the entire shutdown report.
        pnl_pct = (pnl / self.initial_balance * 100) if self.initial_balance > 0 else 0.0
        win_rate = (
            (self.win_count / (self.win_count + self.loss_count) * 100)
            if (self.win_count + self.loss_count) > 0
            else 0
        )

        profit_factor = self.gross_profit / self.gross_loss if self.gross_loss > 0 else float("inf")

        w = 60  # inner width between ║ chars

        def row(label, value):
            content = f"  {label:<18}{value}"
            return f"  {content:<{w}}"

        def sep():
            return "  " + "-" * w

        base = self.asset.split("/")[0]
        quote = self.asset.split("/")[1] if "/" in self.asset else "USD"
        is_usd = quote in STABLE_QUOTES
        cur = "$" if is_usd else ""
        vd = 2 if is_usd else 8  # value decimals

        lines = [
            "",
            "  " + "=" * w,
            f"  {'HYDRA PERFORMANCE REPORT':^{w}}",
            "  " + "=" * w,
            row("Asset", self.asset),
            row("Duration", f"{self.tick_count} ticks"),
            row(
                "Initial Balance",
                f"{cur}{self.initial_balance:,.{vd}f}" + ("" if is_usd else f" {quote}"),
            ),
            row("Final Balance", f"{cur}{equity:,.{vd}f}" + ("" if is_usd else f" {quote}")),
            sep(),
            row("Net P&L", f"{cur}{pnl:+,.{vd}f}  ({pnl_pct:+.2f}%)"),
            row("Max Drawdown", f"{self.max_drawdown:.2f}%"),
            row("Sharpe Ratio", f"{self._calc_sharpe():.4f}"),
            row("Profit Factor", f"{profit_factor:.2f}"),
            sep(),
            row("Total Trades", str(self.total_trades)),
            row("Wins", str(self.win_count)),
            row("Losses", str(self.loss_count)),
            row("Win Rate", f"{win_rate:.1f}%"),
            sep(),
            row("Open Position", f"{self.position.size:.6f} {base}"),
            row("Avg Entry", f"{cur}" + _fmt_price(self.position.avg_entry)),
            row("Unrealized P&L", f"{cur}{self.position.unrealized_pnl:+,.{vd}f}"),
            row("Cash Balance", f"{cur}{self.balance:,.{vd}f}"),
            "  " + "=" * w,
            "",
        ]
        return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════
# CLI ENTRY POINT
# ═══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    # Demo: run with synthetic data
    import random

    engine = HydraEngine(initial_balance=10000, asset="BTC/USD")
    price = 95000.0

    print("HYDRA Engine — Synthetic Demo")
    print("=" * 60)

    for i in range(300):
        # Random walk with slight upward drift
        price *= 1 + random.gauss(0.0001, 0.003)
        candle = {
            "open": price * (1 - random.random() * 0.002),
            "high": price * (1 + random.random() * 0.005),
            "low": price * (1 - random.random() * 0.005),
            "close": price,
            "volume": 50 + random.random() * 200,
        }
        engine.ingest_candle(candle)
        state = engine.tick()

        if i % 30 == 0 and i > 0:
            print(
                f"Tick {state['tick']:>4} | "
                f"${state['price']:>9,.2f} | "
                f"{state['regime']:<10} | "
                f"{state['strategy']:<15} | "
                f"{state['signal']['action']:<4} {state['signal']['confidence']:.2f} | "
                f"Equity: ${state['portfolio']['equity']:>10,.2f} | "
                f"P&L: {state['portfolio']['pnl_pct']:>+.2f}%"
            )

        if state.get("last_trade"):
            t = state["last_trade"]
            print(
                f"  >>> TRADE: {t['action']} {t['amount']:.6f} @ ${t['price']:,.2f} — {t['reason'][:60]}"
            )

    print()
    print(engine.get_performance_report())
