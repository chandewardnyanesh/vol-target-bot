"""
Layer 2: Signal Layer — Volatility Targeting Strategy
======================================================
Tool stack: Pandas · NumPy · Statsmodels (GARCH)

Core insight (Dalio / Bridgewater):
  Size positions inversely proportional to realized volatility.
  Enter when volatility is EXPANDING from a low base — momentum is
  building but not yet chaotic. Exit or reduce when vol turns extreme.

Three independent signal sources:
  1. Vol Regime Signal    — short/long ATR ratio detects expansion
  2. Vol-Adjusted Momentum — z-score of price momentum / realized vol
  3. GARCH Forecast       — Statsmodels GARCH(1,1) 1-step vol forecast

Each returns BUY / SELL / ABSTAIN + confidence.
Combined score determines final direction and conviction level.
"""

import logging
import numpy as np
import pandas as pd
from scipy import stats

from config import (
    VOL_LOOKBACK_SHORT, VOL_LOOKBACK_LONG, VOL_LOOKBACK_HIST,
    VOL_EXPANDING_THRESH, VOL_EXTREME_THRESH, VOL_CONTRACTING_BELOW,
    MOM_LOOKBACK, MOM_MIN_ZSCORE, GARCH_MIN_CONF, SIGNAL_MIN_SCORE,
)

logger = logging.getLogger("signal_layer")

BUY     = "BUY"
SELL    = "SELL"
ABSTAIN = "ABSTAIN"


def _sig(action, conf, reason):
    return {"action": action, "confidence": round(conf, 3), "reason": reason}


# ─── Helper: Realized Volatility ─────────────────────────────────────────────

def realized_vol(df: pd.DataFrame, window: int) -> pd.Series:
    """
    Realized vol as rolling std of log returns, annualized to daily.
    (252 trading days × 75 five-min bars per day = 18900 bars/year)
    """
    log_ret = np.log(df["close"] / df["close"].shift(1))
    annual_factor = np.sqrt(252 * 75)
    return log_ret.rolling(window, min_periods=max(2, window // 2)).std() * annual_factor


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    hl  = df["high"] - df["low"]
    hc  = (df["high"] - df["close"].shift()).abs()
    lc  = (df["low"]  - df["close"].shift()).abs()
    tr  = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.ewm(com=period - 1, adjust=False).mean()


# ─── Signal 1: Vol Regime ─────────────────────────────────────────────────────

def vol_regime_signal(df: pd.DataFrame) -> dict:
    """
    Detects whether volatility is expanding (entry zone) or contracting/extreme.

    Expanding vol (1.2×–2.5×) → momentum forming → enter in trend direction
    Contracting vol (<0.8×)    → dead market → ABSTAIN
    Extreme vol (>2.5×)        → gap risk → ABSTAIN

    Trend direction from EMA-9 vs EMA-21 + MACD histogram.
    """
    if len(df) < VOL_LOOKBACK_LONG + 5:
        return _sig(ABSTAIN, 0.0, "VolRegime: insufficient data")

    vol_s  = realized_vol(df, VOL_LOOKBACK_SHORT)
    vol_l  = realized_vol(df, VOL_LOOKBACK_LONG)
    ratio  = (vol_s / vol_l.replace(0, np.nan)).iloc[-1]

    if pd.isna(ratio) or ratio <= 0:
        return _sig(ABSTAIN, 0.0, "VolRegime: vol ratio unavailable")

    # Vol percentile rank over history
    hist_vol  = vol_l.dropna().iloc[-VOL_LOOKBACK_HIST:]
    cur_vol   = vol_l.iloc[-1]
    pct_rank  = float((hist_vol < cur_vol).mean()) if len(hist_vol) > 5 else 0.5

    # Not in entry zone
    if ratio < VOL_CONTRACTING_BELOW:
        return _sig(ABSTAIN, 0.0,
                    f"VolRegime: contracting (ratio={ratio:.2f}) — dead market")
    if ratio > VOL_EXTREME_THRESH:
        return _sig(ABSTAIN, 0.0,
                    f"VolRegime: extreme (ratio={ratio:.2f}) — gap risk")

    # In entry zone — determine trend direction
    ema9  = df["close"].ewm(span=9,  adjust=False).mean()
    ema21 = df["close"].ewm(span=21, adjust=False).mean()
    macd_h = (df["close"].ewm(span=12, adjust=False).mean()
              - df["close"].ewm(span=26, adjust=False).mean()
              - (df["close"].ewm(span=12, adjust=False).mean()
                 - df["close"].ewm(span=26, adjust=False).mean()
                ).ewm(span=9, adjust=False).mean())

    bull = (ema9.iloc[-1] > ema21.iloc[-1]) and (macd_h.iloc[-1] > 0)
    bear = (ema9.iloc[-1] < ema21.iloc[-1]) and (macd_h.iloc[-1] < 0)

    # Confidence scales with how close ratio is to sweet spot (1.2–2.0)
    sweet_mid  = (VOL_EXPANDING_THRESH + VOL_EXTREME_THRESH) / 2
    conf_raw   = 1.0 - abs(ratio - sweet_mid) / sweet_mid
    conf       = min(max(conf_raw, 0.45), 0.90)

    note = f"ratio={ratio:.2f} pct={pct_rank:.0%}"
    if bull and ratio >= VOL_EXPANDING_THRESH:
        return _sig(BUY,     conf, f"VolRegime BUY  [{note}]")
    if bear and ratio >= VOL_EXPANDING_THRESH:
        return _sig(SELL,    conf, f"VolRegime SELL [{note}]")

    return _sig(ABSTAIN, 0.0, f"VolRegime: expanding but trend unclear [{note}]")


# ─── Signal 2: Vol-Adjusted Momentum ─────────────────────────────────────────

def vol_adjusted_momentum(df: pd.DataFrame) -> dict:
    """
    Vol-adjusted momentum z-score.
    momentum = (price_now - price_N_bars_ago) / price_N_bars_ago
    z = momentum / realized_vol_short
    Strong z > MOM_MIN_ZSCORE → directional signal.

    This mimics Bridgewater's "trend following" layer scaled by vol.
    """
    if len(df) < MOM_LOOKBACK + VOL_LOOKBACK_SHORT + 2:
        return _sig(ABSTAIN, 0.0, "Momentum: insufficient data")

    price   = df["close"]
    ret_n   = (price.iloc[-1] - price.iloc[-MOM_LOOKBACK - 1]) / price.iloc[-MOM_LOOKBACK - 1]
    vol_s   = realized_vol(df, VOL_LOOKBACK_SHORT).iloc[-1]

    if pd.isna(vol_s) or vol_s == 0:
        return _sig(ABSTAIN, 0.0, "Momentum: zero vol")

    z = ret_n / (vol_s + 1e-9)

    # Volume surge confirmation
    vol_ratio = float(df["vol_ratio"].iloc[-1]) if "vol_ratio" in df.columns else 1.0

    conf = min(abs(z) / 3.0 * (1 + (vol_ratio - 1) * 0.2), 0.90)
    conf = max(conf, 0.0)

    note = f"z={z:.2f} ret={ret_n:.2%} σ={vol_s:.4f}"
    if z > MOM_MIN_ZSCORE:
        return _sig(BUY,  conf, f"VolMom BUY  [{note}]")
    if z < -MOM_MIN_ZSCORE:
        return _sig(SELL, conf, f"VolMom SELL [{note}]")
    return _sig(ABSTAIN, 0.0, f"VolMom: weak z={z:.2f}")


# ─── Signal 3: GARCH Forecast (Statsmodels) ───────────────────────────────────

def garch_forecast_signal(df: pd.DataFrame, cache: dict) -> dict:
    """
    Fits a GARCH(1,1) model on daily log-returns and forecasts next-bar
    conditional volatility. If forecast vol > current realized vol → expansion
    expected → confirm direction from other signals. Otherwise ABSTAIN.

    Cache avoids refitting every bar (refit every 20 bars).
    """
    try:
        from statsmodels.tsa.statespace.sarimax import SARIMAX
        import statsmodels.api as sm

        if len(df) < 60:
            return _sig(ABSTAIN, 0.5, "GARCH: insufficient data")

        log_ret = (np.log(df["close"] / df["close"].shift(1))
                   .dropna().iloc[-120:]) * 100   # scale to %

        bar_count = cache.get("garch_bar", 0)
        model_res = cache.get("garch_model")

        # Refit every 20 bars or on first run
        if model_res is None or bar_count % 20 == 0:
            try:
                from arch import arch_model
                am = arch_model(log_ret, vol="Garch", p=1, q=1,
                                mean="Zero", dist="normal")
                model_res             = am.fit(disp="off", show_warning=False)
                cache["garch_model"]  = model_res
                cache["garch_bar"]    = bar_count + 1
            except Exception:
                # arch not installed — use rolling std as proxy
                cache["garch_model"]  = None
                cache["garch_bar"]    = bar_count + 1
                rv_now = float(log_ret.std())
                rv_prev = float(log_ret.iloc[:-5].std())
                expanding = rv_now > rv_prev * 1.05
                conf = min(abs(rv_now - rv_prev) / max(rv_prev, 1e-9), 0.80)
                note = f"rolling σ_now={rv_now:.3f} σ_prev={rv_prev:.3f}"
                return _sig(BUY if expanding else SELL, conf,
                            f"GARCH(proxy) {'expanding' if expanding else 'contracting'} [{note}]")
        else:
            cache["garch_bar"] = bar_count + 1

        if model_res is None:
            return _sig(ABSTAIN, 0.5, "GARCH: no model")

        # 1-step ahead forecast
        fc       = model_res.forecast(horizon=1)
        fc_var   = float(fc.variance.iloc[-1, 0])
        fc_vol   = np.sqrt(fc_var)
        cur_vol  = float(abs(log_ret.iloc[-1]))
        rv_20    = float(log_ret.std())

        expanding = fc_vol > rv_20 * 1.05
        conf = min(fc_vol / max(rv_20, 1e-9) - 1.0, 0.80) if expanding else 0.5
        conf = max(abs(conf), 0.50)

        note = f"fc_σ={fc_vol:.3f} rv20={rv_20:.3f}"
        if expanding:
            return _sig(BUY, conf, f"GARCH expanding → momentum [{note}]")
        return _sig(ABSTAIN, 0.5, f"GARCH: vol contracting [{note}]")

    except ImportError:
        # Fall back to simple vol comparison
        if len(df) < 30:
            return _sig(ABSTAIN, 0.5, "GARCH: no arch lib + insufficient data")
        log_ret = np.log(df["close"] / df["close"].shift(1)).dropna() * 100
        rv_now  = float(log_ret.iloc[-5:].std())
        rv_base = float(log_ret.iloc[-25:-5].std())
        exp     = rv_now > rv_base * 1.10
        conf    = min(rv_now / max(rv_base, 0.001) - 1.0, 0.80)
        return _sig(BUY if exp else ABSTAIN,
                    max(conf, 0.50),
                    f"GARCH(simple) {'expanding' if exp else 'stable'}")
    except Exception as e:
        logger.debug(f"GARCH error: {e}")
        return _sig(ABSTAIN, 0.5, f"GARCH error: {e}")


# ─── HTF Confirmation ─────────────────────────────────────────────────────────

def htf_confirmation(df_15m: pd.DataFrame | None) -> dict:
    """15-minute trend as a 4th independent check."""
    if df_15m is None or len(df_15m) < 25:
        return _sig(ABSTAIN, 0.5, "HTF: no 15m data")
    try:
        ema_f = df_15m["close"].ewm(span=9,  adjust=False).mean()
        ema_s = df_15m["close"].ewm(span=21, adjust=False).mean()
        macd  = (df_15m["close"].ewm(span=12, adjust=False).mean()
                 - df_15m["close"].ewm(span=26, adjust=False).mean())
        bull  = ema_f.iloc[-1] > ema_s.iloc[-1] and macd.iloc[-1] > 0
        bear  = ema_f.iloc[-1] < ema_s.iloc[-1] and macd.iloc[-1] < 0
        if bull:
            return _sig(BUY,  0.70, "HTF BUY  [15m ema↑ macd↑]")
        if bear:
            return _sig(SELL, 0.70, "HTF SELL [15m ema↓ macd↓]")
        return _sig(ABSTAIN, 0.5, "HTF: mixed")
    except Exception as e:
        return _sig(ABSTAIN, 0.5, f"HTF error: {e}")


# ─── Master signal combiner ───────────────────────────────────────────────────

def compute_signals(df: pd.DataFrame, df_15m: pd.DataFrame | None,
                    garch_cache: dict) -> dict:
    """
    Run all 4 signals and combine into a final direction + conviction score.

    Returns:
      direction   : BUY / SELL / HOLD
      score       : 0.0–1.0
      signals     : list of individual signal dicts
      vol_ratio   : current vol expansion ratio (for position sizing)
      realized_vol: current short-term realized vol (for vol targeting)
    """
    # Add vol_ratio column for momentum signal
    if "vol_ma" not in df.columns:
        df = df.copy()
        df["vol_ma"]    = df["volume"].rolling(20, min_periods=5).mean()
        df["vol_ratio"] = df["volume"] / df["vol_ma"].replace(0, np.nan)

    s1 = vol_regime_signal(df)
    s2 = vol_adjusted_momentum(df)
    s3 = garch_forecast_signal(df, garch_cache)
    s4 = htf_confirmation(df_15m)

    signals = [
        {"name": "VolRegime",  **s1},
        {"name": "VolMomentum", **s2},
        {"name": "GARCH",      **s3},
        {"name": "HTF",        **s4},
    ]

    # Count directional votes (GARCH only confirms expansion, doesn't give direction alone)
    buy_sigs  = [s for s in [s1, s2, s4] if s["action"] == BUY]
    sell_sigs = [s for s in [s1, s2, s4] if s["action"] == SELL]

    # Need at least 2/3 directional signals to agree
    if len(buy_sigs) >= 2:
        direction = BUY
        agreeing  = buy_sigs
    elif len(sell_sigs) >= 2:
        direction = SELL
        agreeing  = sell_sigs
    else:
        return {
            "direction":    "HOLD",
            "score":        0.0,
            "signals":      signals,
            "votes":        f"{max(len(buy_sigs), len(sell_sigs))}/3",
            "vol_ratio":    _safe_vol_ratio(df),
            "realized_vol": _safe_realized_vol(df),
        }

    avg_conf = sum(s["confidence"] for s in agreeing) / len(agreeing)

    # GARCH boosts confidence if vol is expanding
    if s3["action"] == BUY:   # GARCH confirms expansion
        avg_conf = min(avg_conf + 0.08, 0.95)
        garch_boost = "+GARCH"
    else:
        garch_boost = ""

    score = avg_conf if avg_conf >= SIGNAL_MIN_SCORE else 0.0

    return {
        "direction":    direction if score > 0 else "HOLD",
        "score":        round(score, 3),
        "signals":      signals,
        "votes":        f"{len(agreeing)}/3{garch_boost}",
        "vol_ratio":    _safe_vol_ratio(df),
        "realized_vol": _safe_realized_vol(df),
    }


def _safe_vol_ratio(df: pd.DataFrame) -> float:
    try:
        vs = realized_vol(df, VOL_LOOKBACK_SHORT).iloc[-1]
        vl = realized_vol(df, VOL_LOOKBACK_LONG).iloc[-1]
        r  = vs / vl if vl > 0 else 1.0
        return round(float(r), 3) if not np.isnan(r) else 1.0
    except Exception:
        return 1.0

def _safe_realized_vol(df: pd.DataFrame) -> float:
    try:
        v = realized_vol(df, VOL_LOOKBACK_SHORT).iloc[-1]
        return round(float(v), 6) if not np.isnan(v) else 0.01
    except Exception:
        return 0.01
