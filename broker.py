"""
Broker abstraction — Kite for live, no-op for paper.
Paper mode requires ZERO Kite setup — bot auto-starts without any token.
"""

import os
import logging
import webbrowser

logger = logging.getLogger(__name__)

_BASE      = os.path.dirname(os.path.abspath(__file__))
TOKEN_FILE = os.path.join(_BASE, "data", "access_token.txt")
CREDS_FILE = os.path.join(_BASE, "data", "credentials.txt")


def _load_creds() -> tuple[str, str]:
    if os.path.exists(CREDS_FILE):
        with open(CREDS_FILE) as f:
            lines = f.read().strip().splitlines()
        creds = {l.split("=", 1)[0]: l.split("=", 1)[1] for l in lines if "=" in l}
        return creds.get("api_key", ""), creds.get("api_secret", "")
    return "", ""


class Broker:
    def __init__(self, paper: bool = False):
        """
        paper=True  → No Kite connection. Bot runs fully autonomously.
        paper=False → Kite login required for live order placement.
        """
        self.paper = paper
        self.kite  = None

        if paper:
            logger.info("Broker: PAPER MODE — Kite not required, no login needed.")
            return

        # Live mode — need Kite
        try:
            from kiteconnect import KiteConnect
            file_key, file_secret = _load_creds()
            self.api_key    = os.getenv("KITE_API_KEY")    or file_key
            self.api_secret = os.getenv("KITE_API_SECRET") or file_secret

            if not self.api_key:
                raise ValueError("No Kite API key found. Run: python3 login.py")

            self.kite = KiteConnect(api_key=self.api_key)
            saved     = self._load_token()
            if saved:
                try:
                    self.kite.set_access_token(saved)
                    self.kite.profile()
                    logger.info("Broker: reused saved access token.")
                    return
                except Exception:
                    logger.info("Saved token invalid — re-authenticating.")
            self._interactive_login()
        except ImportError:
            logger.warning("kiteconnect not installed — Kite unavailable.")

    def _interactive_login(self):
        from kiteconnect import KiteConnect
        login_url = self.kite.login_url()
        print(f"\n{'='*60}")
        print("ZERODHA LOGIN REQUIRED")
        print(f"URL: {login_url}")
        print("Paste the 'request_token' from the redirect URL below.")
        print("="*60)
        try:
            webbrowser.open(login_url)
        except Exception:
            pass
        request_token = input("request_token: ").strip()
        session       = self.kite.generate_session(request_token, self.api_secret)
        token         = session["access_token"]
        self.kite.set_access_token(token)
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        with open(TOKEN_FILE, "w") as f:
            f.write(token)
        logger.info("Broker: new session — token saved.")

    def _load_token(self) -> str:
        return open(TOKEN_FILE).read().strip() if os.path.exists(TOKEN_FILE) else ""

    # ─── Account Info ─────────────────────────────────────────────────────────

    def get_available_capital(self) -> float:
        """Returns live capital, or 0 in paper mode (bot uses PAPER_CAPITAL)."""
        if self.paper or not self.kite:
            return 0.0
        try:
            margins = self.kite.margins(segment="equity")
            return float(margins.get("net", 0))
        except Exception as e:
            logger.error(f"Margin fetch error: {e}")
            return 0.0

    def get_positions(self) -> list:
        if self.paper or not self.kite:
            return []
        try:
            return self.kite.positions().get("net", [])
        except Exception as e:
            logger.error(f"Positions error: {e}")
            return []

    # ─── Order Placement (no-op in paper mode) ────────────────────────────────

    def buy_option(self, tradingsymbol, exchange, qty, tag="BOT_BUY") -> str:
        if self.paper:
            return "PAPER_ORDER"
        from kiteconnect import KiteConnect
        from kiteconnect.exceptions import KiteException
        try:
            order_id = self.kite.place_order(
                variety=KiteConnect.VARIETY_REGULAR,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                transaction_type=KiteConnect.TRANSACTION_TYPE_BUY,
                quantity=qty,
                product=KiteConnect.PRODUCT_NRML,
                order_type=KiteConnect.ORDER_TYPE_MARKET,
                validity=KiteConnect.VALIDITY_DAY,
                tag=tag[:20],
            )
            logger.info(f"BUY option: {tradingsymbol} qty={qty} → order {order_id}")
            return str(order_id)
        except KiteException as e:
            logger.error(f"Buy option failed: {tradingsymbol} — {e}")
            raise

    def sell_option(self, tradingsymbol, exchange, qty, tag="BOT_EXIT") -> str:
        if self.paper:
            return "PAPER_ORDER"
        from kiteconnect import KiteConnect
        from kiteconnect.exceptions import KiteException
        try:
            order_id = self.kite.place_order(
                variety=KiteConnect.VARIETY_REGULAR,
                exchange=exchange,
                tradingsymbol=tradingsymbol,
                transaction_type=KiteConnect.TRANSACTION_TYPE_SELL,
                quantity=qty,
                product=KiteConnect.PRODUCT_NRML,
                order_type=KiteConnect.ORDER_TYPE_MARKET,
                validity=KiteConnect.VALIDITY_DAY,
                tag=tag[:20],
            )
            logger.info(f"SELL option: {tradingsymbol} qty={qty} → order {order_id}")
            return str(order_id)
        except KiteException as e:
            logger.error(f"Sell option failed: {tradingsymbol} — {e}")
            raise

    def square_off_all_options(self, exchange="NFO"):
        if self.paper:
            return
        positions = self.get_positions()
        for pos in positions:
            qty = pos.get("quantity", 0)
            if qty == 0 or pos.get("exchange") != exchange:
                continue
            try:
                self.sell_option(pos["tradingsymbol"], pos["exchange"], abs(qty), "EOD_SQ")
            except Exception as e:
                logger.error(f"EOD square-off failed: {pos['tradingsymbol']} — {e}")
