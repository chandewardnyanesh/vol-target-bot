"""
Layer 3: Filter Layer — Regime Detection
==========================================
Blocks entries when market conditions are unfavourable:
  • VIX extreme (>28) — gap risk, wide spreads
  • Vol percentile out of range — too quiet or too panicky
  • ADX below threshold — choppy/ranging market
  • Session dead zone (11:30–13:00)
  • Time windows (before 09:25, after 14:30)
"""

import logging
from datetime import datetime
import numpy as np
import pandas as pd

from config import (
    VIX_MAX_ENTRY, VIX_HIGH_THRESHOLD, VIX_LOW_THRESHOLD,
    VIX_HIGH_SIZE_MULT, VIX_LOW_SIZE_MULT,
    ADX_MIN, VOL_PERCENTILE_MIN, VOL_PERCENTILE_MAX,
    SESSION_DEADZONE_START, SESSION_DEADZONE_END,
    NO_ENTRY_BEFORE, NO_ENTRY_AFTER,
    VOL_LOOKBACK_HIST,
)
from signal_layer import realized_vol

logger = logging.getLogger("filter_layer")

_current_vix = 0.0


def set_vix(v: float):
    global _current_vix
    _current_vix = v


def get_vix() -> float:
    return _current_vix


def get_size_multiplier() -> float:
    if _current_vix <= 0:
        return 1.0
    if _current_vix > VIX_HIGH_THRESHOLD:
        return VIX_HIGH_SIZE_MULT
    if _current_vix < VIX_LOW_THRESHOLD:
        return VIX_LOW_SIZE_MULT
    return 1.0


def _now_hhmm() -> str:
    return datetime.now().strftime("%H:%M")


def _adx(df: pd.DataFrame, period: int = 14) -> float:
    try:
        high, low, close = df["high"], df["low"], df["close"]
        pdm = (high.diff()).clip(lower=0)
        ndm = (-low.diff()).clip(lower=0)
        pdm = pdm.where(pdm > ndm, 0.0)
        ndm = ndm.where(ndm > pdm, 0.0)
        hl  = high - low
        hc  = (high - close.shift()).abs()
        lc  = (low  - close.shift()).abs()
        tr  = pd.concat([hl, hc, lc], axis=1).max(axis=1)
        atr_s = tr.ewm(com=period-1, adjust=False).mean()
        pdi = 100 * pdm.ewm(com=period-1, adjust=False).mean() / atr_s.replace(0, np.nan)
        ndi = 100 * ndm.ewm(com=period-1, adjust=False).mean() / atr_s.replace(0, np.nan)
        dx  = 100 * (pdi - ndi).abs() / (pdi + ndi).replace(0, np.nan)
        return float(dx.ewm(com=period-1, adjust=False).mean().iloc[-1])
    except Exception:
        return 25.0  # default pass


def check_all(df: pd.DataFrame) -> dict:
    """
    Run all Layer 3 filters.
    Returns {"allowed": bool, "reason": str, "details": dict}
    """
    now  = _now_hhmm()
    details = {}

    # ── Time filters ──────────────────────────────────────────────────────────
    if now < NO_ENTRY_BEFORE:
        return _block(f"too_early ({now} < {NO_ENTRY_BEFORE})", details)
    if now > NO_ENTRY_AFTER:
        return _block(f"too_late ({now} > {NO_ENTRY_AFTER})", details)
    if SESSION_DEADZONE_START <= now <= SESSION_DEADZONE_END:
        return _block(f"dead_zone ({SESSION_DEADZONE_START}–{SESSION_DEADZONE_END})", details)

    # ── VIX filter ────────────────────────────────────────────────────────────
    details["vix"] = _current_vix
    if _current_vix > VIX_MAX_ENTRY:
        return _block(f"VIX={_current_vix:.1f}>{VIX_MAX_ENTRY} extreme_fear", details)

    # ── Vol percentile ────────────────────────────────────────────────────────
    if len(df) >= VOL_LOOKBACK_HIST:
        rv   = realized_vol(df, 20)
        hist = rv.dropna().iloc[-VOL_LOOKBACK_HIST:]
        cur  = rv.iloc[-1]
        if len(hist) > 5 and not np.isnan(cur):
            pct = float((hist < cur).mean()) * 100
            details["vol_pct"] = round(pct, 1)
            if pct < VOL_PERCENTILE_MIN:
                return _block(f"vol_too_low (pct={pct:.0f}% < {VOL_PERCENTILE_MIN}%)", details)
            if pct > VOL_PERCENTILE_MAX:
                return _block(f"vol_too_high (pct={pct:.0f}% > {VOL_PERCENTILE_MAX}%)", details)

    # ── ADX filter ────────────────────────────────────────────────────────────
    if len(df) >= 20:
        adx_val = _adx(df)
        details["adx"] = round(adx_val, 1)
        if adx_val < ADX_MIN:
            return _block(f"ADX={adx_val:.1f}<{ADX_MIN} (choppy)", details)

    vix_note = f" | VIX={_current_vix:.1f}" if _current_vix > 0 else ""
    return {"allowed": True, "reason": f"PASS{vix_note}", "details": details}


def _block(reason: str, details: dict) -> dict:
    logger.info(f"[FILTER] BLOCKED: {reason}")
    return {"allowed": False, "reason": f"BLOCKED: {reason}", "details": details}
