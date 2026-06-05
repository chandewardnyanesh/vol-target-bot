"""
Layer 6: Monitoring — Pyfolio-style Performance Analytics
===========================================================
Tool stack: Pyfolio · Pandas · NumPy

Tracks and reports:
  • Rolling Sharpe, Sortino, Calmar
  • Win rate, avg win/loss, RR, Expectancy
  • Realized vol vs target vol
  • Drawdown analysis
  • Per-session breakdown (morning / afternoon)
"""

import logging
import numpy as np
import pandas as pd
from datetime import date

from config import (
    RISK_FREE_ANNUAL, TARGET_WIN_RATE, TARGET_RR, TARGET_EXPECTANCY,
    TARGET_DAILY_VOL_PCT,
)

logger = logging.getLogger("monitoring")


class PerformanceMonitor:
    def __init__(self):
        self.daily_returns: list[float] = []   # daily pnl as fraction of capital
        self.trade_results: list[dict]  = []   # individual trade outcomes

    # ── Record ────────────────────────────────────────────────────────────────

    def record_trade(self, net_pnl: float, entry_premium: float, qty: int,
                     exit_reason: str, signal_score: float, realized_vol: float,
                     position_pct: float):
        profitable = net_pnl > 0
        self.trade_results.append({
            "date":         str(date.today()),
            "net_pnl":      net_pnl,
            "profitable":   profitable,
            "exit_reason":  exit_reason,
            "signal_score": signal_score,
            "realized_vol": realized_vol,
            "position_pct": position_pct,
        })

    def record_daily_return(self, daily_pnl: float, capital: float):
        if capital > 0:
            self.daily_returns.append(daily_pnl / capital)

    # ── Core metrics ──────────────────────────────────────────────────────────

    def summary(self, window: int = 20) -> dict:
        trades = self.trade_results
        if not trades:
            return {"trades": 0, "status": "no_trades_yet"}

        pnls    = [t["net_pnl"] for t in trades]
        wins    = [p for p in pnls if p > 0]
        losses  = [p for p in pnls if p <= 0]

        wr       = len(wins) / len(pnls)
        avg_w    = np.mean(wins)   if wins   else 0.0
        avg_l    = np.mean(losses) if losses else 0.0
        exp      = wr * avg_w + (1 - wr) * avg_l
        rr       = abs(avg_w / avg_l) if avg_l != 0 else float("inf")
        pf       = sum(wins) / abs(sum(losses)) if losses and sum(losses) != 0 else float("inf")

        # Rolling metrics (last N trades)
        recent   = pnls[-window:]
        roll_wr  = len([p for p in recent if p > 0]) / len(recent) if recent else 0

        # Pyfolio-style return metrics
        sharpe   = self._sharpe()
        sortino  = self._sortino()
        max_dd   = self._max_drawdown()

        # Realized vol vs target
        avg_rv = np.mean([t["realized_vol"] for t in trades if t["realized_vol"] > 0])

        return {
            "trades":           len(trades),
            "wins":             len(wins),
            "losses":           len(losses),
            "win_rate":         round(wr, 4),
            "avg_win":          round(avg_w, 2),
            "avg_loss":         round(avg_l, 2),
            "rr":               round(rr, 2),
            "expectancy":       round(exp, 2),
            "profit_factor":    round(pf, 2),
            "rolling_wr":       round(roll_wr, 4),
            "sharpe":           round(sharpe, 3),
            "sortino":          round(sortino, 3),
            "max_drawdown_pct": round(max_dd * 100, 2),
            "avg_realized_vol": round(avg_rv, 6),
            "target_vol":       TARGET_DAILY_VOL_PCT,
            # Target vs actual
            "on_target_wr":      wr >= TARGET_WIN_RATE,
            "on_target_rr":      rr >= TARGET_RR,
            "on_target_exp":     exp >= TARGET_EXPECTANCY,
        }

    def log_eod(self, capital: float, daily_pnl: float):
        s = self.summary()
        logger.info("─── VOLTARGET EOD PERFORMANCE ───")
        logger.info(f"  Capital    : ₹{capital:,.0f}  |  Day PnL: ₹{daily_pnl:+,.0f}")
        logger.info(f"  Trades     : {s.get('trades',0)}  WR={s.get('win_rate',0):.1%}  "
                    f"RR={s.get('rr',0):.2f}  Exp={s.get('expectancy',0):+.2f}")
        logger.info(f"  Sharpe     : {s.get('sharpe',0):.2f}  "
                    f"Sortino={s.get('sortino',0):.2f}  "
                    f"MaxDD={s.get('max_drawdown_pct',0):.1f}%")

        wr_ok  = "✅" if s.get("on_target_wr")  else "⚠️"
        rr_ok  = "✅" if s.get("on_target_rr")  else "⚠️"
        exp_ok = "✅" if s.get("on_target_exp") else "⚠️"
        logger.info(f"  Targets    : WR{wr_ok}({TARGET_WIN_RATE:.0%})  "
                    f"RR{rr_ok}(1:{TARGET_RR:.0f})  "
                    f"Exp{exp_ok}({TARGET_EXPECTANCY:+.2f})")

    def pyfolio_tearsheet(self):
        """Generate Pyfolio tearsheet if enough data."""
        if len(self.daily_returns) < 5:
            logger.info("Pyfolio: need 5+ days of returns for tearsheet")
            return
        try:
            import pyfolio as pf
            ret_series = pd.Series(
                self.daily_returns,
                index=pd.date_range(end=pd.Timestamp.today(), periods=len(self.daily_returns))
            )
            pf.create_returns_tear_sheet(ret_series)
        except ImportError:
            logger.debug("pyfolio not available — skipping tearsheet")
        except Exception as e:
            logger.debug(f"Pyfolio error: {e}")

    # ── Private: Pyfolio-style metrics ────────────────────────────────────────

    def _sharpe(self) -> float:
        if len(self.daily_returns) < 2:
            return 0.0
        ret = np.array(self.daily_returns)
        rf_daily = RISK_FREE_ANNUAL / 252
        excess   = ret - rf_daily
        std      = excess.std()
        return float(excess.mean() / std * np.sqrt(252)) if std > 0 else 0.0

    def _sortino(self) -> float:
        if len(self.daily_returns) < 2:
            return 0.0
        ret     = np.array(self.daily_returns)
        rf_d    = RISK_FREE_ANNUAL / 252
        excess  = ret - rf_d
        neg     = excess[excess < 0]
        down_std = neg.std()
        return float(excess.mean() / down_std * np.sqrt(252)) if down_std > 0 else 0.0

    def _max_drawdown(self) -> float:
        if len(self.daily_returns) < 2:
            return 0.0
        cumret = np.cumprod(1 + np.array(self.daily_returns))
        peak   = np.maximum.accumulate(cumret)
        dd     = (cumret - peak) / peak
        return float(abs(dd.min()))
