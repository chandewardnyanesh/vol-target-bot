"""
Layer 4: Risk Layer — Volatility Targeting Position Sizing
===========================================================
Tool stack: NumPy · Pandas

Core formula (Dalio / Bridgewater Vol Targeting):
  Target daily portfolio vol = TARGET_DAILY_VOL_PCT (0.8%)
  Realized daily vol (σ)     = realized_vol(df, short_window)
  Position value             = (TARGET_DAILY_VOL_PCT × capital) / σ
  Lots                       = floor(position_value / (lot_size × premium))

Dynamically scales position size:
  High vol day  → small position (less risk)
  Low vol day   → larger position (more risk, captures more moves)
  VIX adjusted  → further scaling via size_multiplier from filter_layer

RR = 1:2  (SL -40%, Target +80% of premium)
Partial exit at 1R (+40%), breakeven SL → remainder runs to 2R.
"""

import logging
import math
from datetime import date, timedelta

from config import (
    PAPER_CAPITAL, INITIAL_CAPITAL, BROKERAGE,
    TARGET_DAILY_VOL_PCT, MAX_POSITION_PCT, MIN_POSITION_PCT,
    MAX_OPEN_POSITIONS, MAX_DAILY_LOSS_PCT,
    SL_MULT, TARGET_MULT, TRAIL_START, TRAIL_LOCK,
    PARTIAL_EXIT_AT, PARTIAL_FRACTION, BREAKEVEN_BUFF,
    ATR_STOP_MULT, STRIKE_OTM_STRONG, STRIKE_OTM_WEAK,
    SKIP_EXPIRY_BEFORE, MAX_PREMIUM_PER_LOT, BS_RISK_FREE,
    UNDERLYINGS,
)
from data_layer import get_bs_premium

logger = logging.getLogger("risk_layer")

UNDERLYING_MAP = {u["name"]: u for u in UNDERLYINGS}


class RiskLayer:
    def __init__(self, start_capital: float = None):
        cap = start_capital or PAPER_CAPITAL
        self.current_capital   = cap
        self.peak_capital      = cap
        self.daily_pnl         = 0.0
        self.open_positions    = {}
        self.trade_count_today = 0

    # ── Capital management ────────────────────────────────────────────────────

    def update_capital(self, cap: float):
        self.current_capital = cap
        self.peak_capital    = max(self.peak_capital, cap)

    def record_pnl(self, pnl: float):
        self.daily_pnl       += pnl
        self.current_capital += pnl
        self.peak_capital     = max(self.peak_capital, self.current_capital)

    def reset_daily(self):
        self.daily_pnl         = 0.0
        self.trade_count_today = 0

    # ── Guards ────────────────────────────────────────────────────────────────

    def daily_loss_breached(self) -> bool:
        limit = -self.current_capital * MAX_DAILY_LOSS_PCT / 100
        hit   = self.daily_pnl <= limit
        if hit:
            logger.warning(f"Daily loss limit hit: ₹{self.daily_pnl:.0f}")
        return hit

    def can_trade(self) -> tuple[bool, str]:
        if self.daily_loss_breached():
            return False, "daily_loss_limit"
        if len(self.open_positions) >= MAX_OPEN_POSITIONS:
            return False, f"max_{MAX_OPEN_POSITIONS}_positions_open"
        return True, "ok"

    # ── Core: Volatility Targeting Position Size ──────────────────────────────

    def vol_target_position(self,
                            underlying_name: str,
                            signal_direction: str,
                            signal_score: float,
                            realized_vol: float,
                            size_multiplier: float = 1.0,
                            spot: float = 0) -> dict | None:
        """
        Calculate option position using vol-targeting formula.

        realized_vol: annualized daily vol (from signal_layer.realized_vol)
        size_multiplier: VIX adjustment from filter_layer.get_size_multiplier()
        """
        cfg     = UNDERLYING_MAP.get(underlying_name)
        if not cfg:
            return None

        lot_size    = cfg["lot_size"]
        strike_step = cfg["strike_step"]
        exchange    = cfg["exchange"]
        iv          = cfg["bs_iv"]
        option_type = "CE" if signal_direction == "BUY" else "PE"

        if spot <= 0:
            logger.warning(f"{underlying_name}: spot=0, cannot size position")
            return None

        # ── Vol targeting formula ────────────────────────────────────────────
        rv_safe  = max(realized_vol, 0.001)   # avoid divide-by-zero
        raw_pct  = (TARGET_DAILY_VOL_PCT / rv_safe) * 100   # % of capital
        adj_pct  = raw_pct * size_multiplier

        # Clamp within [MIN, MAX]
        pos_pct  = min(max(adj_pct, MIN_POSITION_PCT), MAX_POSITION_PCT)

        logger.info(
            f"[VOL-TARGET] {underlying_name} σ={rv_safe:.4f} "
            f"raw={raw_pct:.1f}% → adj={adj_pct:.1f}% → clamped={pos_pct:.1f}%"
        )

        # ── Strike selection ──────────────────────────────────────────────────
        offset = STRIKE_OTM_STRONG if signal_score >= 0.72 else STRIKE_OTM_WEAK
        atm    = round(spot / strike_step) * strike_step
        if option_type == "CE":
            strike = int(atm + offset * strike_step)
        else:
            strike = int(atm - offset * strike_step)

        # ── Expiry ────────────────────────────────────────────────────────────
        expiry, dte = self._next_expiry()

        # ── Premium (Black-Scholes) ───────────────────────────────────────────
        premium  = get_bs_premium(underlying_name, spot, strike, option_type, dte, iv)
        if premium > MAX_PREMIUM_PER_LOT:
            logger.warning(f"Premium ₹{premium:.0f} > max ₹{MAX_PREMIUM_PER_LOT} — skip")
            return None

        # ── Lots ──────────────────────────────────────────────────────────────
        budget   = self.current_capital * pos_pct / 100
        lot_cost = premium * lot_size
        lots     = max(1, math.floor(budget / lot_cost))
        total    = lots * lot_cost

        # ── Exit levels (RR = 1:2) ────────────────────────────────────────────
        sl_prem     = round(premium * (1 - SL_MULT),     2)
        tgt_prem    = round(premium * (1 + TARGET_MULT),  2)
        trail_trig  = round(premium * (1 + TRAIL_START),  2)
        trail_lock_ = round(premium * (1 + TRAIL_LOCK),   2)

        # ── Symbol ────────────────────────────────────────────────────────────
        symbol = self._make_symbol(underlying_name, expiry, strike, option_type)

        return {
            "tradingsymbol":    symbol,
            "exchange":         exchange,
            "underlying":       underlying_name,
            "option_type":      option_type,
            "strike":           strike,
            "expiry":           expiry,
            "dte":              dte,
            "lot_size":         lot_size,
            "lots":             lots,
            "remaining_lots":   lots,
            "qty":              lots * lot_size,
            "entry_premium":    premium,
            "sl_premium":       sl_prem,
            "target_premium":   tgt_prem,
            "trail_trigger":    trail_trig,
            "trail_lock":       trail_lock_,
            "trailing_sl":      None,
            "total_cost":       round(total, 2),
            "charges":          BROKERAGE * 2,
            "max_loss":         round(total * SL_MULT + BROKERAGE * 2, 2),
            "signal_action":    signal_direction,
            "spot_at_entry":    spot,
            "position_pct":     round(pos_pct, 1),
            "realized_vol":     round(rv_safe, 6),
            "size_multiplier":  round(size_multiplier, 2),
            "partial_done":     False,
        }

    # ── Exit logic ────────────────────────────────────────────────────────────

    def update_trail(self, pos: dict, prem: float) -> dict:
        if prem >= pos["trail_trigger"]:
            new_sl = max(pos["trail_lock"], prem * (1 - TRAIL_LOCK))
            if pos["trailing_sl"] is None:
                pos["trailing_sl"] = new_sl
                logger.info(f"Trail activated {pos['tradingsymbol']} @ ₹{prem:.2f}")
            else:
                pos["trailing_sl"] = max(pos["trailing_sl"], new_sl)
        return pos

    def check_partial(self, pos: dict, prem: float) -> tuple[bool, int]:
        """Returns (should_partial, lots_to_sell)."""
        if pos.get("partial_done"):
            return False, 0
        remaining = pos.get("remaining_lots", pos["lots"])
        if remaining <= 1:
            return False, 0
        trigger = pos["entry_premium"] * (1 + PARTIAL_EXIT_AT)
        if prem >= trigger:
            pos["partial_done"] = True
            lots_sell = max(1, math.floor(remaining * PARTIAL_FRACTION))
            # Move SL to breakeven+
            be_sl = round(pos["entry_premium"] * (1 + BREAKEVEN_BUFF), 2)
            if be_sl > pos["sl_premium"]:
                pos["sl_premium"] = be_sl
                logger.info(f"Breakeven SL → ₹{be_sl:.2f}")
            return True, lots_sell
        return False, 0

    def should_exit(self, pos: dict, prem: float) -> tuple[bool, str]:
        if prem <= pos["sl_premium"]:
            return True, "stop_loss"
        if pos["trailing_sl"] and prem <= pos["trailing_sl"]:
            return True, "trailing_stop"
        if prem >= pos["target_premium"]:
            return True, "target"
        return False, ""

    # ── Registry ─────────────────────────────────────────────────────────────

    def add_position(self, pos: dict):
        self.open_positions[pos["tradingsymbol"]] = pos
        self.trade_count_today += 1

    def remove_position(self, symbol: str):
        self.open_positions.pop(symbol, None)

    def drawdown_pct(self) -> float:
        if self.peak_capital <= 0:
            return 0.0
        return (self.peak_capital - self.current_capital) / self.peak_capital * 100

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _next_expiry():
        today  = date.today()
        cutoff = today + timedelta(days=SKIP_EXPIRY_BEFORE)
        d      = cutoff
        while d.weekday() != 3:   # Thursday
            d += timedelta(days=1)
        dte = max((d - today).days, 1)
        return d, dte

    @staticmethod
    def _make_symbol(underlying: str, expiry: date,
                     strike: int, opt: str) -> str:
        M = {1:"JAN",2:"FEB",3:"MAR",4:"APR",5:"MAY",6:"JUN",
             7:"JUL",8:"AUG",9:"SEP",10:"OCT",11:"NOV",12:"DEC"}
        return f"{underlying}{str(expiry.year)[2:]}{M[expiry.month]}{strike}{opt}"
