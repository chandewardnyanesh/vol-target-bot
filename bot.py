"""
VolTarget Bot — Main Orchestrator
===================================
Strategy  : Volatility Targeting
Tool Stack : YFinance · Pandas · NumPy · Statsmodels(GARCH) · VectorBT · Pyfolio
Target    : WR 55-65% | RR 1:2 | Expectancy +0.65

Architecture:
  L1 DataLayer    → YFinance OHLCV (5m + 15m) + VIX
  L2 SignalLayer  → Vol Regime + Vol-Adjusted Momentum + GARCH + HTF
  L3 FilterLayer  → VIX regime · vol percentile · ADX · session · time
  L4 RiskLayer    → Volatility Targeting position sizing (target σ=0.8%/day)
  L5 Execution    → Paper (BS pricing) or Live (Kite)
  L6 Monitoring   → Pyfolio Sharpe/Sortino/Calmar + rolling expectancy

Run: python bot.py --paper
"""

import os
import sys
import time
import signal
import logging
import argparse
from datetime import datetime, date

from config import (
    BOT_NAME, PAPER_CAPITAL, INITIAL_CAPITAL,
    UNDERLYINGS, SCAN_INTERVAL_SECS,
    MARKET_OPEN, MARKET_CLOSE, SQUARE_OFF_TIME,
    LOG_PATH, LOG_LEVEL, BROKERAGE,
    STATUS_FILE, DB_PATH,
)
from data_layer   import DataLayer
from signal_layer import compute_signals
from filter_layer import check_all as filter_check, set_vix, get_size_multiplier
from risk_layer   import RiskLayer
from monitoring   import PerformanceMonitor
from dashboard_server import write_status
import trade_logger as tl

os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
logging.basicConfig(
    level   = getattr(logging, LOG_LEVEL),
    format  = "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("voltarget")

UNDERLYING_MAP = {u["name"]: u for u in UNDERLYINGS}


def now_hhmm() -> str:
    return datetime.now().strftime("%H:%M")

def is_market_open() -> bool:
    return MARKET_OPEN <= now_hhmm() <= MARKET_CLOSE

def squareoff_due() -> bool:
    return now_hhmm() >= SQUARE_OFF_TIME


class VolTargetBot:
    def __init__(self, paper: bool = True):
        self.paper = paper
        cap        = PAPER_CAPITAL if paper else INITIAL_CAPITAL

        logger.info("=" * 70)
        logger.info(f"  {BOT_NAME}  |  Volatility Targeting  |  {'📄 PAPER' if paper else '🔴 LIVE'}")
        logger.info(f"  {date.today()}  Capital: ₹{cap:,.0f} → Target: ₹10,00,000")
        logger.info(f"  Strategy: Vol Regime + GARCH + HTF | Target σ=0.8%/day")
        logger.info("=" * 70)
        logger.info("  L1:YFinance  L2:VolSignal+GARCH  L3:VIX+ADX+Session")
        logger.info("  L4:VolTarget-Sizing  L5:BS-Paper  L6:Pyfolio")
        logger.info("=" * 70)

        tl.init_db()

        self.data      = DataLayer()
        self.risk      = RiskLayer(start_capital=cap)
        self.monitor   = PerformanceMonitor()
        self.active: dict[str, dict] = {}
        self._garch_cache: dict[str, dict] = {}   # per-underlying GARCH state
        self._signal_log: list = []
        self._last_signals: dict = {}
        self._last_filter: dict = {}
        self.squaredoff  = False
        self.running     = True
        self._cap_start  = cap

        signal.signal(signal.SIGINT,  self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)

    def _shutdown(self, *_):
        logger.info("Shutdown signal — stopping.")
        self.running = False

    # ── Startup ───────────────────────────────────────────────────────────────

    def startup(self):
        logger.info("Warming up data layer...")
        self.data.warmup()
        logger.info(f"Ready. Capital ₹{self.risk.current_capital:,.0f} | Paper={self.paper}")

    # ── Per-underlying scan (6-layer pipeline) ────────────────────────────────

    def scan_underlying(self, cfg: dict):
        name    = cfg["name"]
        yf_sym  = cfg["yf_symbol"]

        # ── L1: Data ──────────────────────────────────────────────────────────
        try:
            df     = self.data.refresh(yf_sym, "5m")
            df_15m = self.data.refresh(yf_sym, "15m")
        except Exception as e:
            logger.warning(f"{name}: data error — {e}")
            return
        if len(df) < 60:
            return

        spot = self.data.get_spot(yf_sym)

        # ── L2: Signal ────────────────────────────────────────────────────────
        cache = self._garch_cache.setdefault(name, {})
        sig   = compute_signals(df, df_15m, cache)
        self._last_signals[name] = sig

        # Monitor open positions regardless of new signals
        for sym in list(self.active.keys()):
            if self.active[sym]["pos"]["underlying"] == name:
                self._monitor_position(sym, spot, df)

        if sig["direction"] == "HOLD":
            logger.debug(f"{name}: HOLD — {sig['votes']} votes score={sig['score']:.2f}")
            return

        logger.info(
            f"[SIGNAL] {name} {sig['direction']} | votes={sig['votes']} "
            f"score={sig['score']:.2f} vol_ratio={sig['vol_ratio']:.2f}"
        )

        # ── L3: Filter ────────────────────────────────────────────────────────
        flt = filter_check(df)
        self._last_filter[name] = flt
        if not flt["allowed"]:
            logger.info(f"[L3 BLOCK] {name}: {flt['reason']}")
            return

        # Already have position in this underlying?
        if any(v["pos"]["underlying"] == name for v in self.active.values()):
            return

        can, reason = self.risk.can_trade()
        if not can:
            logger.info(f"{name}: skipping — {reason}")
            return

        # ── L4: Risk — Vol Targeting Size ─────────────────────────────────────
        rv   = sig["realized_vol"]
        mult = get_size_multiplier()
        pos  = self.risk.vol_target_position(
            underlying_name  = name,
            signal_direction = sig["direction"],
            signal_score     = sig["score"],
            realized_vol     = rv,
            size_multiplier  = mult,
            spot             = spot,
        )
        if not pos:
            return

        # ── L5: Execute ───────────────────────────────────────────────────────
        self._enter(pos, sig)

    # ── Enter ─────────────────────────────────────────────────────────────────

    def _enter(self, pos: dict, sig: dict):
        symbol = pos["tradingsymbol"]

        if self.paper:
            logger.info(
                f"[PAPER] BUY {symbol} lots={pos['lots']} "
                f"prem=₹{pos['entry_premium']:.2f} cost=₹{pos['total_cost']:.0f} "
                f"SL=₹{pos['sl_premium']:.2f} TGT=₹{pos['target_premium']:.2f} "
                f"σ={pos['realized_vol']:.4f} size={pos['position_pct']:.1f}%"
            )
        # Live: place Kite order here (broker.buy_option)

        pos["entry_time"]   = datetime.now().isoformat()
        pos["signal_score"] = sig["score"]
        pos["vol_ratio"]    = sig["vol_ratio"]

        trade_id = tl.log_entry({
            "symbol":       symbol,
            "action":       "BUY",
            "qty":          pos["qty"],
            "entry_price":  pos["entry_premium"],
            "sl_price":     pos["sl_premium"],
            "target_price": pos["target_premium"],
            "entry_time":   pos["entry_time"],
            "realized_vol": pos["realized_vol"],
            "position_pct": pos["position_pct"],
            "vol_ratio":    sig["vol_ratio"],
            "signal_score": sig["score"],
        })

        self.active[symbol] = {"pos": pos, "db_id": trade_id}
        self.risk.add_position(pos)

        self._signal_log.append({
            "time":   now_hhmm(),
            "action": sig["direction"],
            "symbol": symbol,
            "reason": f"vol_ratio={sig['vol_ratio']:.2f} σ={pos['realized_vol']:.4f} "
                      f"size={pos['position_pct']:.1f}% score={sig['score']:.2f}",
        })
        if len(self._signal_log) > 50:
            self._signal_log = self._signal_log[-50:]

        logger.info(
            f"ENTERED {symbol} lots={pos['lots']} prem=₹{pos['entry_premium']:.2f} "
            f"vol_target_size={pos['position_pct']:.1f}% (σ={pos['realized_vol']:.4f})"
        )

    # ── Monitor ───────────────────────────────────────────────────────────────

    def _monitor_position(self, symbol: str, spot: float, df):
        entry = self.active.get(symbol)
        if not entry:
            return
        pos = entry["pos"]

        # Paper: re-price via BS
        from data_layer import get_bs_premium
        from datetime import date as d_
        underlying = pos["underlying"]
        cfg        = UNDERLYING_MAP[underlying]
        cur_prem   = get_bs_premium(
            underlying, spot, pos["strike"],
            pos["option_type"], pos["dte"], cfg["bs_iv"]
        )
        if cur_prem <= 0:
            return

        # Partial exit check (1R)
        should_partial, lots_sell = self.risk.check_partial(pos, cur_prem)
        if should_partial:
            qty_sell = lots_sell * pos["lot_size"]
            partial_pnl = (cur_prem - pos["entry_premium"]) * qty_sell
            self.risk.record_pnl(partial_pnl)
            pos["remaining_lots"] -= lots_sell
            pos["qty"]            = pos["remaining_lots"] * pos["lot_size"]
            logger.info(
                f"PARTIAL {symbol} {lots_sell}lots @ ₹{cur_prem:.2f} "
                f"pnl=₹{partial_pnl:+.0f} remaining={pos['remaining_lots']}"
            )

        pos  = self.risk.update_trail(pos, cur_prem)
        exit_, reason = self.risk.should_exit(pos, cur_prem)
        pnl_pct = (cur_prem / pos["entry_premium"] - 1) * 100
        logger.debug(f"  {symbol} prem=₹{cur_prem:.2f} ({pnl_pct:+.1f}%)")

        if exit_:
            self._exit(symbol, cur_prem, reason)

    # ── Exit ──────────────────────────────────────────────────────────────────

    def _exit(self, symbol: str, exit_prem: float, reason: str):
        entry = self.active.get(symbol)
        if not entry:
            return
        pos    = entry["pos"]
        db_id  = entry["db_id"]
        charges = BROKERAGE * 2

        if self.paper:
            pnl = (exit_prem - pos["entry_premium"]) * pos["qty"]
            logger.info(
                f"[PAPER] SELL {symbol} @ ₹{exit_prem:.2f} — {reason} — "
                f"pnl=₹{pnl:+.0f}"
            )

        result = tl.log_exit(db_id, exit_prem, reason, charges)
        if result:
            self.risk.record_pnl(result["net_pnl"])
            self.monitor.record_trade(
                net_pnl      = result["net_pnl"],
                entry_premium= pos["entry_premium"],
                qty          = pos["qty"],
                exit_reason  = reason,
                signal_score = pos.get("signal_score", 0),
                realized_vol = pos.get("realized_vol", 0),
                position_pct = pos.get("position_pct", 0),
            )

        self.risk.remove_position(symbol)
        self.active.pop(symbol, None)
        pnl_str = f"₹{result['net_pnl']:+.0f}" if result else "?"
        logger.info(f"EXITED  {symbol} @ ₹{exit_prem:.2f} | {reason} | pnl={pnl_str}")

    # ── EOD ───────────────────────────────────────────────────────────────────

    def eod_squareoff(self):
        logger.info("─── EOD SQUARE-OFF ───")
        for symbol in list(self.active.keys()):
            pos = self.active[symbol]["pos"]
            cfg = UNDERLYING_MAP[pos["underlying"]]
            spot = self.data.get_spot(cfg["yf_symbol"])
            ltp  = max(pos["entry_premium"] * 0.5, 1.0)
            if spot > 0:
                from data_layer import get_bs_premium
                ltp = get_bs_premium(pos["underlying"], spot, pos["strike"],
                                     pos["option_type"], pos["dte"], cfg["bs_iv"])
            self._exit(symbol, ltp, "eod")

        perf = tl.get_performance_summary()
        tl.save_daily_summary(self._cap_start, self.risk.current_capital, perf)
        self.monitor.record_daily_return(self.risk.daily_pnl, self._cap_start)
        self.monitor.log_eod(self.risk.current_capital, self.risk.daily_pnl)
        self.squaredoff = True

    # ── Dashboard ─────────────────────────────────────────────────────────────

    def _write_dashboard(self):
        perf = tl.get_performance_summary()
        mon  = self.monitor.summary()
        open_pos = [
            {"symbol": sym, "entry": e["pos"]["entry_premium"],
             "sl": e["pos"]["sl_premium"], "qty": e["pos"]["qty"],
             "vol_size": e["pos"].get("position_pct",0)}
            for sym, e in self.active.items()
        ]
        write_status({
            "capital":       round(self.risk.current_capital, 2),
            "day_pnl":       round(self.risk.daily_pnl, 2),
            "open_trades":   len(self.active),
            "open_positions": open_pos,
            "win_rate":      perf.get("win_rate", 0),
            "total_trades":  perf.get("total", 0),
            "wins":          perf.get("wins", 0),
            "losses":        perf.get("losses", 0),
            "expectancy":    perf.get("expectancy", 0),
            "sharpe":        mon.get("sharpe", 0),
            "sortino":       mon.get("sortino", 0),
            "max_dd":        mon.get("max_drawdown_pct", 0),
            "signal_log":    self._signal_log[-20:],
            "last_signals":  {k: v["signals"] for k,v in self._last_signals.items()},
            "last_filter":   self._last_filter,
            "scan_time":     now_hhmm(),
            "strategy":      "Volatility Targeting",
            "target_vol":    "0.8%/day",
        })

    # ── Main loop ─────────────────────────────────────────────────────────────

    def run(self):
        self.startup()
        while self.running:
            if not is_market_open():
                logger.debug("Market closed — waiting...")
                self.squaredoff = False
                self.risk.reset_daily()
                time.sleep(60)
                continue

            if squareoff_due() and not self.squaredoff:
                self.eod_squareoff()
                time.sleep(60)
                continue

            if self.squaredoff:
                time.sleep(60)
                continue

            if self.risk.daily_loss_breached():
                logger.warning("Daily loss limit — sitting out.")
                time.sleep(300)
                continue

            # Fetch VIX every scan
            try:
                vix = self.data.get_vix()
                if vix > 0:
                    set_vix(vix)
            except Exception:
                pass

            for cfg in UNDERLYINGS:
                if not self.running:
                    break
                self.scan_underlying(cfg)

            logger.info(
                f"[SCAN {now_hhmm()}] "
                f"cap=₹{self.risk.current_capital:,.0f} "
                f"pnl={self.risk.daily_pnl:+.0f} "
                f"open={list(self.active.keys()) or 'none'} "
                f"dd={self.risk.drawdown_pct():.1f}%"
            )
            try:
                self._write_dashboard()
            except Exception:
                pass

            time.sleep(SCAN_INTERVAL_SECS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="VolTarget Bot — Volatility Targeting Strategy")
    parser.add_argument("--paper", action="store_true", default=True)
    parser.add_argument("--live",  action="store_true")
    args = parser.parse_args()

    bot = VolTargetBot(paper=not args.live)
    bot.run()
