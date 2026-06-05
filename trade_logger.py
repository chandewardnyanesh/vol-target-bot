"""
Trade Logger — SQLite (adapted from original bot)
Adds vol-targeting specific columns: realized_vol, position_pct, vol_ratio
"""

import sqlite3, logging, json, os
from datetime import date, datetime
from contextlib import contextmanager
from config import DB_PATH

logger = logging.getLogger("trade_logger")

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS trades (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol        TEXT,
    action        TEXT,
    qty           INTEGER,
    entry_price   REAL,
    exit_price    REAL,
    sl_price      REAL,
    target_price  REAL,
    entry_time    TEXT,
    exit_time     TEXT,
    exit_reason   TEXT,
    pnl           REAL,
    charges       REAL DEFAULT 0,
    net_pnl       REAL,
    profitable    INTEGER,
    realized_vol  REAL,
    position_pct  REAL,
    vol_ratio     REAL,
    signal_score  REAL,
    trade_date    TEXT
);
CREATE TABLE IF NOT EXISTS daily_summary (
    trade_date   TEXT PRIMARY KEY,
    capital_start REAL, capital_end REAL,
    trades INTEGER, wins INTEGER, losses INTEGER,
    net_pnl REAL, win_rate REAL, expectancy REAL
);
"""

@contextmanager
def _conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()

def init_db():
    with _conn() as c:
        c.executescript(CREATE_SQL)
    logger.info(f"DB ready: {DB_PATH}")

def log_entry(t: dict) -> int:
    with _conn() as c:
        cur = c.execute("""
            INSERT INTO trades (symbol,action,qty,entry_price,sl_price,target_price,
              entry_time,realized_vol,position_pct,vol_ratio,signal_score,trade_date)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """, (t["symbol"], t["action"], t["qty"], t["entry_price"],
              t.get("sl_price"), t.get("target_price"),
              t.get("entry_time", datetime.now().isoformat()),
              t.get("realized_vol", 0), t.get("position_pct", 0),
              t.get("vol_ratio", 1), t.get("signal_score", 0),
              str(date.today())))
        return cur.lastrowid

def log_exit(trade_id: int, exit_price: float, reason: str, charges: float = 40.0):
    with _conn() as c:
        row = c.execute("SELECT * FROM trades WHERE id=?", (trade_id,)).fetchone()
        if not row:
            return None
        pnl    = (exit_price - row["entry_price"]) * row["qty"]
        net    = pnl - charges
        profit = int(net > 0)
        c.execute("""UPDATE trades SET exit_price=?,exit_time=?,exit_reason=?,
                     pnl=?,charges=?,net_pnl=?,profitable=? WHERE id=?""",
                  (exit_price, datetime.now().isoformat(), reason,
                   round(pnl,2), round(charges,2), round(net,2), profit, trade_id))
        return {"pnl": pnl, "net_pnl": net, "profitable": bool(profit)}

def get_all_closed() -> list:
    with _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM trades WHERE exit_price IS NOT NULL ORDER BY id"
        ).fetchall()]

def get_performance_summary() -> dict:
    trades = get_all_closed()
    if not trades:
        return {"total": 0}
    pnls  = [t["net_pnl"] for t in trades if t["net_pnl"] is not None]
    wins  = [p for p in pnls if p > 0]
    loss  = [p for p in pnls if p <= 0]
    wr    = len(wins)/len(pnls) if pnls else 0
    avg_w = sum(wins)/len(wins) if wins else 0
    avg_l = sum(loss)/len(loss) if loss else 0
    exp   = wr * avg_w + (1-wr) * avg_l
    return {"total": len(trades), "wins": len(wins), "losses": len(loss),
            "win_rate": round(wr,4), "expectancy": round(exp,2),
            "avg_win": round(avg_w,2), "avg_loss": round(avg_l,2),
            "gross_pnl": round(sum(pnls),2)}

def save_daily_summary(cap_start, cap_end, perf):
    today = str(date.today())
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO daily_summary VALUES (?,?,?,?,?,?,?,?,?)",
                  (today, cap_start, cap_end,
                   perf.get("total",0), perf.get("wins",0), perf.get("losses",0),
                   perf.get("gross_pnl",0), perf.get("win_rate",0), perf.get("expectancy",0)))
