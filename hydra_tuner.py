#!/usr/bin/env python3
"""Per-pair settings of the hourly engine: defaults, hard bounds, saved file.

Nothing here learns. An earlier version nudged each value toward its mean over
winning trades, but every trade carried the same value, so it never moved.
New ideas are judged in tools/strategy_lab.py instead.
"""

import json
import math
import os
import time
from typing import Dict

DEFAULT_PARAMS = {
    "volatile_atr_mult": 1.8,
    "volatile_bb_mult": 1.8,
    "trend_ema_ratio": 1.005,
    "momentum_rsi_lower": 30.0,
    "momentum_rsi_upper": 70.0,
    "mean_reversion_rsi_buy": 35.0,
    "mean_reversion_rsi_sell": 65.0,
    "min_confidence_threshold": 0.65,
}

# Hard bounds — parameters are clamped to these ranges to prevent
# degenerate configurations. No RSI threshold below 10 or above 90, etc.
PARAM_BOUNDS = {
    "volatile_atr_mult": (1.2, 3.0),
    "volatile_bb_mult": (1.2, 3.0),
    "trend_ema_ratio": (1.001, 1.02),
    "momentum_rsi_lower": (10.0, 45.0),
    "momentum_rsi_upper": (55.0, 90.0),
    "mean_reversion_rsi_buy": (10.0, 45.0),
    "mean_reversion_rsi_sell": (55.0, 90.0),
    # 0.65 matches the sizer presets and hold-through entry floor. A tuned
    # file must not reinstall the old 0.55 research floor.
    "min_confidence_threshold": (0.65, 0.80),
}


def params_path(pair: str, directory: str = "") -> str:
    base = directory or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, f"hydra_params_{pair.replace('/', '_')}.json")


def load_params(pair: str, directory: str = "") -> Dict[str, float]:
    """Saved values clamped to PARAM_BOUNDS, defaults for the rest.

    An unreadable file is moved to `<file>.rejected.<time>` and ignored.
    """
    path, params = params_path(pair, directory), dict(DEFAULT_PARAMS)
    if not os.path.exists(path):
        return params
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)["params"]
        items = [(k, saved[k]) for k in DEFAULT_PARAMS if k in saved]
    except (OSError, ValueError, KeyError, TypeError) as e:
        bad = f"{path}.rejected.{int(time.time())}"
        print(f"  [PARAMS] {pair}: unreadable settings moved to {bad} ({type(e).__name__}: {e})")
        try:
            os.replace(path, bad)
        except OSError:
            pass
        return params
    for key, raw in items:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            lo, hi = PARAM_BOUNDS[key]
            params[key] = max(lo, min(hi, value))
    print(f"  [PARAMS] {pair}: {len(items)} saved settings loaded from {path}")
    return params


def reset_params(pair: str, directory: str = "") -> None:
    """Delete the saved file, so the defaults apply."""
    try:
        os.remove(params_path(pair, directory))
    except FileNotFoundError:
        pass
