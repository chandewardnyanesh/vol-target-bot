"""
Layer 1: Data Layer
====================
Tool stack: YFinance (OpenBB-compatible) → Pandas → NumPy

Fetches:
  • 5-min OHLCV for signal generation
  • 15-min OHLCV for HTF confirmation
  • Daily OHLCV for long-term vol baseline
  • India VIX (^INDIAVIX) for regime filter

All index volume is zero from YF — replaced with volatility proxy.
"""

import logging
import math
import numpy as np
import pandas as pd
from datetime import datetime, date, timedelta

from config import (
    UNDERLYINGS, YF_INTERVAL_5M, YF_INTERVAL_15M,
    YF_HISTORY_DAYS, VIX_SYMBOL, BS_RISK_FREE,
)

logger = logging.getLogger("data_layer")

YF_INTERVAL_MAP = {
    "5m": "5m", "15m": "15m", "1d": "1d",
    "5minute": "5m", "15minute": "15m",
}


# ─── Black-Scholes (paper option pricing) ─────────────────────────────────────

def _norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))

def bs_price(S, K, T, r, sigma, opt="CE") -> float:
    if T <= 0:
        return max(S - K, 0.0) if opt == "CE" else max(K - S, 0.0)
    try:
        d1 = (math.log(S / K) + (r + 0.5 * sigma**2) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        if opt == "CE":
            return S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
        return K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)
    except Exception:
        return max(S - K, 0.0) if opt == "CE" else max(K - S, 0.0)

def get_bs_premium(underlying: str, spot: float, strike: float,
                   opt_type: str, dte: int, iv: float) -> float:
    T     = max(dte, 0.5) / 365.0
    price = bs_price(spot, strike, T, BS_RISK_FREE, iv, opt_type)
    return max(round(price, 2), 5.0)


# ─── DataLayer ────────────────────────────────────────────────────────────────

class DataLayer:
    """
    Single source of truth for all market data.
    YFinance primary — graceful fallback on failure.
    """

    def __init__(self):
        self._cache: dict[str, pd.DataFrame] = {}   # "symbol|interval" → df

    # ── Clean raw yfinance output → standard schema ───────────────────────────

    @staticmethod
    def _clean(raw: pd.DataFrame) -> pd.DataFrame:
        if raw is None or raw.empty:
            return pd.DataFrame()
        df = raw.copy()
        if hasattr(df.index, "tz") and df.index.tz is not None:
            df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [c[0].lower() for c in df.columns]
        else:
            df.columns = [c.lower() for c in df.columns]
        keep = [c for c in ["open","high","low","close","volume"] if c in df.columns]
        df   = df[keep].astype(float)
        df.index.name = "timestamp"
        try:
            df = df.between_time("09:15", "15:30")
        except Exception:
            pass
        return DataLayer._vol_proxy(df)

    @staticmethod
    def _vol_proxy(df: pd.DataFrame) -> pd.DataFrame:
        """Replace zero volume with price-change proxy."""
        if df.empty or "volume" not in df.columns:
            return df
        if df["volume"].sum() == 0 or (df["volume"] == 0).mean() > 0.5:
            proxy = df["close"].pct_change().abs().fillna(0) * 1_000_000
            med   = proxy[proxy > 0].median() if (proxy > 0).any() else 1.0
            df    = df.copy()
            df["volume"] = proxy.replace(0, med)
        return df

    # ── Fetch ─────────────────────────────────────────────────────────────────

    def fetch(self, yf_sym: str, interval: str = "5m",
              days: int = YF_HISTORY_DAYS) -> pd.DataFrame:
        import yfinance as yf
        period = f"{min(days, 59)}d" if interval in ("5m","15m","30m") else f"{days}d"
        raw    = yf.Ticker(yf_sym).history(period=period, interval=interval,
                                            auto_adjust=True)
        df     = self._clean(raw)
        key    = f"{yf_sym}|{interval}"
        self._cache[key] = df
        logger.info(f"Fetched {yf_sym} ({interval}) → {len(df)} bars")
        return df

    def refresh(self, yf_sym: str, interval: str = "5m") -> pd.DataFrame:
        import yfinance as yf
        key    = f"{yf_sym}|{interval}"
        raw    = yf.Ticker(yf_sym).history(period="2d", interval=interval,
                                            auto_adjust=True)
        today  = self._clean(raw)
        cached = self._cache.get(key)
        if cached is None or cached.empty:
            full = self.fetch(yf_sym, interval)
        else:
            full = pd.concat([cached, today])
        full = self._vol_proxy(full)
        full = full[~full.index.duplicated(keep="last")].sort_index()
        self._cache[key] = full
        return full

    # ── Spot ──────────────────────────────────────────────────────────────────

    def get_spot(self, yf_sym: str) -> float:
        try:
            import yfinance as yf
            df = yf.Ticker(yf_sym).history(period="1d", interval="1m",
                                            auto_adjust=True)
            if not df.empty:
                col = "Close" if "Close" in df.columns else "close"
                return float(df[col].iloc[-1])
        except Exception as e:
            logger.warning(f"Spot {yf_sym}: {e}")
        for iv in ("5m", "15m"):
            c = self._cache.get(f"{yf_sym}|{iv}")
            if c is not None and not c.empty:
                return float(c["close"].iloc[-1])
        return 0.0

    # ── VIX ───────────────────────────────────────────────────────────────────

    def get_vix(self) -> float:
        try:
            import yfinance as yf
            df = yf.Ticker(VIX_SYMBOL).history(period="1d", interval="1m",
                                                 auto_adjust=True)
            if not df.empty:
                col = "Close" if "Close" in df.columns else "close"
                return float(df[col].iloc[-1])
        except Exception as e:
            logger.debug(f"VIX fetch: {e}")
        return 0.0

    # ── Warmup ────────────────────────────────────────────────────────────────

    def warmup(self):
        for u in UNDERLYINGS:
            try:
                self.fetch(u["yf_symbol"], "5m")
                self.fetch(u["yf_symbol"], "15m")
                logger.info(f"Warmup: {u['name']} ✅")
            except Exception as e:
                logger.warning(f"Warmup failed {u['name']}: {e}")
