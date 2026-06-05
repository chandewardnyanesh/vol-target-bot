"""
VolTarget Bot — Configuration
==============================
Strategy  : Volatility Targeting (Dalio / Bridgewater core technique)
Tool Stack : YFinance → Pandas/NumPy/Statsmodels → VectorBT → Pyfolio
Target    : WR 55-65% | RR 1:2 | Expectancy +0.65
Capital   : ₹1,00,000 paper → ₹10,00,000

Ports / paths are fully isolated from bot1 (5001) and PureAlpha (5002).
"""

# ─── Identity ─────────────────────────────────────────────────────────────────
BOT_NAME    = "VolTarget Bot"
BOT_VERSION = "1.0"

# ─── Capital ──────────────────────────────────────────────────────────────────
PAPER_CAPITAL     = 1_00_000    # ₹1L paper journey → ₹10L
INITIAL_CAPITAL   = 39_430      # Live Zerodha balance (unused in paper)
BROKERAGE         = 20          # flat ₹20 per order

# ─── Underlyings ──────────────────────────────────────────────────────────────
UNDERLYINGS = [
    {
        "name":        "NIFTY",
        "yf_symbol":   "^NSEI",
        "index_feed":  "NSE:NIFTY 50",
        "exchange":    "NFO",
        "lot_size":    75,
        "strike_step": 50,
        "bs_iv":       0.14,
    },
    {
        "name":        "BANKNIFTY",
        "yf_symbol":   "^NSEBANK",
        "index_feed":  "NSE:NIFTY BANK",
        "exchange":    "NFO",
        "lot_size":    30,
        "strike_step": 100,
        "bs_iv":       0.18,
    },
]

# ─── Layer 1: Data ────────────────────────────────────────────────────────────
YF_INTERVAL_5M   = "5m"
YF_INTERVAL_15M  = "15m"
YF_INTERVAL_1D   = "1d"
YF_HISTORY_DAYS  = 59     # max yfinance intraday history
VIX_SYMBOL       = "^INDIAVIX"

# ─── Layer 2: Signal — Volatility Targeting ───────────────────────────────────
# Core insight: enter only when vol is EXPANDING from a low base.
# Too-low vol = no momentum. Too-high vol = gap risk, wide spreads.

VOL_LOOKBACK_SHORT  = 5     # bars for short-term realized vol
VOL_LOOKBACK_LONG   = 20    # bars for long-term realized vol (baseline)
VOL_LOOKBACK_HIST   = 60    # bars for vol percentile ranking

# Vol regime thresholds (as ratio of short/long vol)
VOL_EXPANDING_THRESH  = 1.20   # short_vol / long_vol > 1.20 → expanding (entry zone)
VOL_EXTREME_THRESH    = 2.50   # short_vol / long_vol > 2.50 → too hot, block entry
VOL_CONTRACTING_BELOW = 0.80   # short_vol / long_vol < 0.80 → dead market, skip

# GARCH-forecast minimum confidence (statsmodels GARCH vol forecast)
GARCH_MIN_CONF        = 0.55   # forecast must agree with signal direction

# Momentum confirmation (vol-adjusted momentum)
MOM_LOOKBACK          = 10     # bars for price momentum
MOM_MIN_ZSCORE        = 0.5    # vol-adjusted momentum z-score minimum

# Signal score minimum to proceed to consensus
SIGNAL_MIN_SCORE      = 0.45

# ─── Layer 3: Filter — Regime Detection ──────────────────────────────────────
VIX_MAX_ENTRY         = 28.0   # block entries if VIX > 28
VIX_HIGH_THRESHOLD    = 20.0   # reduce size if VIX > 20
VIX_LOW_THRESHOLD     = 12.0   # reduce size if VIX < 12 (low premium env)
VIX_HIGH_SIZE_MULT    = 0.70
VIX_LOW_SIZE_MULT     = 0.80

ADX_MIN               = 20     # ADX below this = choppy, skip
VOL_PERCENTILE_MIN    = 30     # vol must be above 30th percentile (not dead market)
VOL_PERCENTILE_MAX    = 90     # vol must be below 90th percentile (not panic)

SESSION_DEADZONE_START = "11:30"
SESSION_DEADZONE_END   = "13:00"
NO_ENTRY_BEFORE       = "09:25"
NO_ENTRY_AFTER        = "14:30"

# ─── Layer 4: Risk — Volatility Targeting Position Sizing ─────────────────────
# Key formula:
#   Target daily portfolio vol = TARGET_DAILY_VOL_PCT
#   Realized daily vol (σ_daily) = ATR_20 / spot × sqrt(252 / 75)
#   Position value = (TARGET_DAILY_VOL_PCT × capital) / σ_daily
#   Lots = floor(Position value / (lot_size × premium))
#
TARGET_DAILY_VOL_PCT = 0.008   # 0.8% of portfolio per day target
MAX_POSITION_PCT     = 35.0    # hard cap: never more than 35% in one trade
MIN_POSITION_PCT     = 8.0     # minimum 8% (otherwise not worth the brokerage)
MAX_OPEN_POSITIONS   = 1
MAX_DAILY_LOSS_PCT   = 5.0

# Options exit levels (RR = 1:2)
SL_MULT             = 0.40     # stop at -40% of premium (1R)
TARGET_MULT         = 0.80     # target at +80% of premium (2R)
TRAIL_START         = 0.45     # activate trail at +45%
TRAIL_LOCK          = 0.20     # lock in +20% once trailing
PARTIAL_EXIT_AT     = 0.40     # take 50% off at +40% (1R)
PARTIAL_FRACTION    = 0.50
BREAKEVEN_BUFF      = 0.05     # move SL to breakeven+5% after partial

ATR_STOP_MULT       = 1.5      # underlying ATR stop multiplier
STRIKE_OTM_STRONG   = 2        # strikes OTM on high conviction
STRIKE_OTM_WEAK     = 3        # strikes OTM on normal signal
SKIP_EXPIRY_BEFORE  = 2        # days before expiry to skip
MAX_PREMIUM_PER_LOT = 700

BS_RISK_FREE        = 0.065    # RBI repo rate

# ─── Layer 5: Execution ───────────────────────────────────────────────────────
SCAN_INTERVAL_SECS  = 60
MARKET_OPEN         = "09:15"
MARKET_CLOSE        = "15:30"
SQUARE_OFF_TIME     = "15:10"
BOT_START_TIME      = "09:15"
BOT_KILL_TIME       = "15:45"

# ─── Layer 6: Monitoring — Pyfolio metrics ────────────────────────────────────
RISK_FREE_ANNUAL    = 0.065    # for Sharpe calculation
TARGET_WIN_RATE     = 0.60
TARGET_RR           = 2.0
TARGET_EXPECTANCY   = 0.65

# ─── Infrastructure (fully isolated from other bots) ─────────────────────────
DASHBOARD_PORT = 5003
DASHBOARD_HOST = "127.0.0.1"
STATUS_FILE    = "data/voltarget_status.json"
DB_PATH        = "data/voltarget_trades.db"
LOG_PATH       = "logs/voltarget.log"
LOG_LEVEL      = "INFO"
MODEL_PATH     = "models/voltarget_garch.pkl"
