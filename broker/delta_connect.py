"""Delta Exchange India broker connector (BTC 24/7).

Mirrors the subset of the AngelBroker interface that Tiger's engine uses, so
it can be dropped in as an alternative data/broker source.

Public endpoints (products, tickers, candles) need no credentials. Private
endpoints (profile, wallet, orders) use HMAC-SHA256 signing:

    signature = hex(hmac_sha256(secret,
                    method + timestamp + path + query + body))

Signatures are only valid for 5 seconds, so each request re-signs.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

logger = logging.getLogger(__name__)

# Public market-data endpoints work without credentials. Private account,
# order, and WebSocket calls require credentials and a whitelisted caller IP.
DELTA_API_KEY = os.getenv("DELTA_API_KEY", "")
DELTA_API_SECRET = os.getenv("DELTA_API_SECRET", "")

DELTA_BASE_URL = "https://api.india.delta.exchange"

# Only the authenticated socket is used. The public socket
# (wss://public-socket.india.delta.exchange) is deliberately not wired up:
# live data must come from an authenticated connection.
DELTA_WS_PRIVATE = "wss://socket.india.delta.exchange"

IST = "Asia/Kolkata"

# Delta caps one candles response at 4000 bars; ranges wider than that
# silently return only the most recent 4000 bars, so paginate instead.
MAX_CANDLES_PER_REQUEST = 4000

RESOLUTION_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "6h": 21600,
    "1d": 86400, "1w": 604800,
}

OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]

# One Delta option contract is 0.001 BTC, and the premium is quoted in USD
# per BTC. So one contract costs `premium * 0.001`, not `premium`.
DELTA_OPTION_CONTRACT_VALUE = 0.001


class DeltaAPIError(Exception):
    """Raised when Delta returns a non-2xx response."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


def is_delta_india(base_url: str | None = None) -> bool:
    """True when the endpoint is Delta Exchange India.

    Hybrid option WRITING is gated on this: the short-side book (margin
    multiple, USD premium, 0.001 BTC contract value) is calibrated to this
    venue only, so any other endpoint keeps the pure buying behaviour.

    `None` means "the endpoint this repo is configured for" (India).
    """
    url = (base_url or DELTA_BASE_URL).rstrip("/").lower()
    return "india.delta.exchange" in url


def broker_is_delta_india(broker) -> bool:
    """True when a broker instance trades on Delta Exchange India.

    Unlike is_delta_india(), a missing/None broker or one that exposes no
    Delta endpoint is NOT treated as Delta India — writing must never be
    enabled by an unknown venue.
    """
    if broker is None:
        return False
    base_url = getattr(broker, "base_url", None)
    if not base_url:
        return False
    return is_delta_india(base_url)


class DeltaBroker:
    """Delta Exchange India REST client.

    Works in two modes:
      * authenticated — credentials valid and caller IP whitelisted
      * public-only   — market data only; private calls raise DeltaAPIError
    """

    def __init__(self, api_key: str | None = None, api_secret: str | None = None,
                 base_url: str | None = None):
        # `or` would treat an explicit "" as "fall back to env", which makes
        # it impossible to force public-only mode. Distinguish None from "".
        self.api_key = DELTA_API_KEY if api_key is None else api_key
        self.api_secret = DELTA_API_SECRET if api_secret is None else api_secret
        self.base_url = (base_url or DELTA_BASE_URL).rstrip("/")
        self.session = requests.Session()
        self._authenticated = False
        self._public_only = False
        self.client_ip: str | None = None
        self._product_ids: dict | None = None

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------
    def _sign(self, method: str, path: str, query: str = "", body: str = "") -> dict:
        if not self.api_key or not self.api_secret:
            raise DeltaAPIError("DELTA_API_KEY / DELTA_API_SECRET not set")
        timestamp = str(int(time.time()))
        prehash = method + timestamp + path + query + body
        signature = hmac.new(
            self.api_secret.encode(), prehash.encode(), hashlib.sha256
        ).hexdigest()
        return {
            "api-key": self.api_key,
            "timestamp": timestamp,
            "signature": signature,
            "Content-Type": "application/json",
            "User-Agent": "tiger-brain-v6",
        }

    def _request(self, method: str, path: str, query: str = "",
                 body: dict | None = None, signed: bool = True,
                 timeout: int = 30) -> dict:
        # Delta signs the exact query string that appears in the URL, so the
        # same value (leading "?" included) must be used for both. Passing a
        # bare "a=b" here signs "a=b" but sends "?a=b" -> 401 Signature Mismatch.
        url = self.base_url + path + (f"?{query}" if query else "")
        body_str = json.dumps(body) if body else ""
        headers = self._sign(method, path, f"?{query}" if query else "", body_str) if signed else {
            "Content-Type": "application/json", "User-Agent": "tiger-brain-v6",
        }
        try:
            resp = self.session.request(
                method, url, headers=headers,
                data=body_str if body_str else None, timeout=timeout,
            )
        except requests.RequestException as exc:
            raise DeltaAPIError(f"{method} {path} failed: {exc}") from exc

        try:
            payload = resp.json()
        except ValueError:
            raise DeltaAPIError(f"{method} {path} -> non-JSON ({resp.status_code})",
                                status=resp.status_code)

        if resp.status_code >= 400 or not payload.get("success", True):
            err = payload.get("error") or {}
            code = err.get("code")
            if code == "ip_not_whitelisted_for_api_key":
                self.client_ip = (err.get("context") or {}).get("client_ip")
            raise DeltaAPIError(
                f"{method} {path} -> HTTP {resp.status_code} {code or payload}",
                status=resp.status_code, code=code,
            )
        return payload

    def login(self, max_retries: int = 2) -> bool:
        """Verify credentials. Falls back to public-only mode on IP mismatch."""
        for attempt in range(max_retries):
            try:
                payload = self._request("GET", "/v2/profile")
                self._authenticated = bool(payload.get("success"))
                logger.info("Delta: authenticated as %s",
                            (payload.get("result") or {}).get("email", "?"))
                return True
            except DeltaAPIError as exc:
                if exc.code == "ip_not_whitelisted_for_api_key":
                    self._public_only = True
                    logger.warning(
                        "Delta: caller IP %s is not whitelisted for this API key. "
                        "Continuing in PUBLIC-DATA-ONLY mode (market data works, "
                        "orders/wallet do not).", self.client_ip)
                    return False
                if attempt == max_retries - 1:
                    logger.error("Delta login failed: %s", exc)
                    return False
                time.sleep(1.5 * (attempt + 1))
        return False

    def ensure_logged_in(self, force: bool = False) -> bool:
        if self._authenticated and not force:
            return True
        return self.login()

    def is_session_valid(self) -> bool:
        return self._authenticated

    @property
    def public_only(self) -> bool:
        return self._public_only

    @property
    def websocket(self):
        """Live bar feed, matching AngelBroker's `.websocket` attribute.

        Created lazily so importing/constructing the broker opens no socket.
        """
        if getattr(self, "_websocket", None) is None:
            from broker.delta_websocket import DeltaWebSocket

            self._websocket = DeltaWebSocket(self)
        return self._websocket

    def logout(self) -> None:
        if getattr(self, "_websocket", None) is not None:
            try:
                self._websocket.stop()
            except Exception:
                pass
        self._authenticated = False

    # ------------------------------------------------------------------
    # Market data (public)
    # ------------------------------------------------------------------
    def get_products(self, contract_types: str | None = None,
                     states: str | None = None) -> list[dict]:
        query = []
        if contract_types:
            query.append(f"contract_types={contract_types}")
        if states:
            query.append(f"states={states}")
        return self._request("GET", "/v2/products", "&".join(query),
                             signed=False).get("result", [])

    def get_tickers(self, contract_types: str | None = None) -> list[dict]:
        query = f"contract_types={contract_types}" if contract_types else ""
        return self._request("GET", "/v2/tickers", query,
                             signed=False).get("result", [])

    def get_candles(self, symbol: str, resolution: str,
                    start: int, end: int) -> pd.DataFrame:
        """One candles request. Returns OHLCV frame in IST, oldest first."""
        if resolution not in RESOLUTION_SECONDS:
            raise ValueError(f"unsupported resolution {resolution!r}")
        query = f"resolution={resolution}&symbol={symbol}&start={int(start)}&end={int(end)}"
        rows = self._request("GET", "/v2/history/candles", query,
                             signed=False).get("result", [])
        return self._rows_to_frame(rows)

    @staticmethod
    def _rows_to_frame(rows: list[dict]) -> pd.DataFrame:
        if not rows:
            return pd.DataFrame(columns=OHLCV_COLUMNS)
        df = pd.DataFrame(rows)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert(IST)
        df = df.set_index("time").sort_index()
        for col in OHLCV_COLUMNS:
            if col not in df.columns:
                df[col] = 0.0
        return df[OHLCV_COLUMNS].astype(float)

    def fetch_candles(self, symbol: str, resolution: str, days_back: int,
                      end: datetime | None = None) -> pd.DataFrame:
        """Paginated history, oldest first, deduplicated.

        Delta returns only the newest MAX_CANDLES_PER_REQUEST bars for a wide
        range, so walk backwards in windows sized to fit under that cap.
        """
        bar_seconds = RESOLUTION_SECONDS[resolution]
        window = int(MAX_CANDLES_PER_REQUEST * bar_seconds * 0.95)
        end_ts = int((end or datetime.now(timezone.utc)).timestamp())
        start_ts = end_ts - days_back * 86400

        frames: list[pd.DataFrame] = []
        cursor = end_ts
        while cursor > start_ts:
            win_start = max(cursor - window, start_ts)
            frame = self.get_candles(symbol, resolution, win_start, cursor)
            if not frame.empty:
                frames.append(frame)
            cursor = win_start
            time.sleep(0.12)  # be polite to the public endpoint

        if not frames:
            return pd.DataFrame(columns=OHLCV_COLUMNS)
        out = pd.concat(frames).sort_index()
        return out[~out.index.duplicated(keep="first")]

    def fetch_option_chain(self, underlying: str = "BTC") -> pd.DataFrame:
        """Live BTC option tickers with mark price and greeks."""
        rows = self.get_tickers("call_options,put_options")
        recs = []
        for t in rows:
            sym = t.get("symbol") or ""
            if not (sym.startswith("C-") or sym.startswith("P-")):
                continue
            parts = sym.split("-")
            if len(parts) < 4 or parts[1] != underlying:
                continue
            recs.append({
                "symbol": sym,
                "option_type": "CE" if parts[0] == "C" else "PE",
                "strike": float(parts[2]),
                "expiry_raw": parts[3],
                "mark_price": t.get("mark_price"),
                "spot_price": t.get("spot_price"),
                "mark_iv": t.get("mark_iv"),
                "open_interest": t.get("open_interest"),
                "volume": t.get("volume"),
            })
        return pd.DataFrame(recs)

    # ------------------------------------------------------------------
    # Account / trading (private)
    # ------------------------------------------------------------------
    def _require_auth(self, what: str) -> None:
        if not self._authenticated:
            raise DeltaAPIError(
                f"{what} requires authenticated access"
                + (f" (IP {self.client_ip} not whitelisted)" if self._public_only else "")
            )

    def get_balance(self) -> float:
        self._require_auth("get_balance")
        result = self._request("GET", "/v2/wallet/balances").get("result", [])
        for wallet in result:
            asset = wallet.get("asset")
            sym = asset.get("symbol") if isinstance(asset, dict) else asset
            if sym == "USD":
                return float(wallet.get("balance", 0.0))
        return float(result[0].get("balance", 0.0)) if result else 0.0

    def get_positions(self, underlying_asset_symbol: str | None = None) -> list:
        """Open positions, normalised to the Angel field names the engine reads.

        The engine expects `tradingsymbol`, `symboltoken`, `exchange`,
        `netqty` and `buyavgprice`/`avgnetprice`, so Delta's `product_symbol`,
        `size` and `entry_price` are mapped here once.

        Delta rejects an unqualified call with HTTP 400 bad_schema ("one out
        of product_id or underlying_asset_symbol is required"), so the query
        is always sent. BTC-only mode is the default.
        """
        self._require_auth("get_positions")
        symbol = underlying_asset_symbol or "BTC"
        query = f"underlying_asset_symbol={symbol}"
        rows = self._request("GET", "/v2/positions", query).get("result", []) or []
        out = []
        for p in rows:
            size = int(p.get("size", 0) or 0)
            if size == 0:
                continue
            product = p.get("product") or {}
            symbol = p.get("product_symbol") or (
                product.get("symbol") if isinstance(product, dict) else ""
            )
            entry = (p.get("entry_price") or p.get("avg_entry_price")
                     or p.get("mark_price") or 0)
            out.append({
                "tradingsymbol": symbol,
                "symboltoken": symbol,
                "exchange": "DELTA",
                "netqty": size,
                "buyavgprice": float(entry or 0),
                "avgnetprice": float(entry or 0),
                "producttype": "INTRADAY",
                "raw": p,
            })
        return out

    def _product_id(self, symbol: str) -> int | None:
        """Delta's numeric product id for a contract symbol.

        Order placement needs the id, not the symbol, so cache the whole
        product list once per process.
        """
        if self._product_ids is None:
            self._product_ids = {
                p.get("symbol"): p.get("id")
                for p in self.get_products()
                if p.get("symbol")
            }
        return self._product_ids.get(symbol)

    def place_order(
        self, symbol: str, side: str, size: int, order_type: str = "market_order",
        limit_price: float | None = None, client_order_id: str | None = None,
    ) -> dict:
        """Place a Delta order. `side` is 'buy' or 'sell'."""
        self._require_auth("place_order")
        product_id = self._product_id(symbol)
        if product_id is None:
            return {"success": False, "error": f"unknown product {symbol}"}

        body = {
            "product_id": product_id,
            "size": int(size),
            "side": side,
            "order_type": order_type,
        }
        if order_type == "limit_order" and limit_price is not None:
            body["limit_price"] = str(limit_price)
        if client_order_id:
            body["client_order_id"] = client_order_id

        try:
            result = self._request("POST", "/v2/orders", body=body).get("result", {})
        except DeltaAPIError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "order_id": result.get("id"), "raw": result}

    def place_option_order(self, tradingsymbol: str = None, symboltoken: str = None,
                           exchange: str = None, transaction_type: str = "BUY",
                           quantity: int = 0, product_type: str = None,
                           order_type: str = "MARKET", price: float = None,
                           is_exit: bool = False, **kwargs) -> dict:
        """Angel-shaped entry point so the live engine can call either broker.

        Delta ignores `symboltoken`/`exchange` (a symbol is unique) and has no
        product-type concept, so those are accepted and dropped.
        """
        side = "buy" if str(transaction_type).upper() == "BUY" else "sell"
        delta_type = "limit_order" if str(order_type).upper() == "LIMIT" \
            else "market_order"
        try:
            return self.place_order(
                symbol=tradingsymbol, side=side, size=int(quantity or 0),
                order_type=delta_type, limit_price=price,
            )
        except DeltaAPIError as exc:
            # Public-only mode (IP not whitelisted) must refuse the order, not
            # raise — the engine treats a dict without "success" as a skip.
            return {"success": False, "error": str(exc)}

    def square_off_all(self, exchange: str | None = None) -> int:
        """Close every open Delta position with a market order.

        `exchange` is accepted for the Angel-shaped call site and ignored —
        Delta has a single venue. Returns the number of positions closed.
        """
        try:
            positions = self.get_positions()
        except Exception:
            return 0

        closed = 0
        for p in positions:
            symbol = p.get("tradingsymbol")
            qty = int(p.get("netqty", 0) or 0)
            if not symbol or qty == 0:
                continue
            side = "sell" if qty > 0 else "buy"
            res = self.place_order(symbol=symbol, side=side, size=abs(qty))
            if res.get("success"):
                closed += 1
                logger.info(f"Delta square-off: {side} {abs(qty)} {symbol}")
            else:
                logger.error(
                    f"Delta square-off failed for {symbol}: {res.get('error')}")
        return closed

    # ------------------------------------------------------------------
    # Live-path compatibility (the Angel-shaped surface tiger_live expects)
    # ------------------------------------------------------------------
    @property
    def smart_api(self):
        """Always None — this broker has no Angel SmartAPI object.

        Many call sites do `broker.smart_api.<angel_method>()` guarded only by
        a `is not None` check. Returning anything truthy here would send them
        into Angel-specific code and raise AttributeError, so Delta keeps this
        None and the crypto paths are routed explicitly instead.
        """
        return None

    def ws_get_ltp(self, symbol: str, *args, **kwargs) -> float | None:
        """Last traded price for a symbol (Angel's WS accessor name)."""
        try:
            tickers = self.get_tickers()
            for t in tickers:
                if t.get("symbol") == symbol:
                    return float(t.get("mark_price") or t.get("close") or 0.0) or None
        except Exception:
            return None
        return None

    def get_bid_ask(self, symbol: str) -> tuple[float | None, float | None]:
        """Top-of-book (bid, ask) for an option contract symbol."""
        book = self.get_orderbook(symbol)
        if not book:
            return None, None
        bids = book.get("bids") or []
        asks = book.get("asks") or []
        bid = float(bids[0]["price"]) if bids else None
        ask = float(asks[0]["price"]) if asks else None
        return bid, ask

    def get_option_volume(self, symbol: str, token: str = None,
                          exchange: str = None) -> float:
        """Traded volume for an option contract symbol.

        Delta identifies a contract by symbol alone, so `token`/`exchange` are
        accepted (and ignored) to match the Angel-compatible call signature the
        live engine uses.
        """
        try:
            for t in self.get_tickers(contract_types="call_options,put_options"):
                if t.get("symbol") == symbol:
                    return float(t.get("volume") or 0.0)
        except Exception:
            return 0.0
        return 0.0

    def get_order_status(self, order_id: str) -> dict:
        """Order state, normalised to the Angel shape the engine reads.

        The engine checks `status` for the word "reject" and reads `avg_price`
        and `filled_qty`, so Delta's `state` / `average_fill_price` /
        `unfilled_size` are translated here rather than at every call site.
        """
        self._require_auth("get_order_status")
        raw = self._request("GET", f"/v2/orders/{order_id}").get("result", {}) or {}
        if not isinstance(raw, dict):
            raw = {}

        state = str(raw.get("state", "")).lower()
        reason = (raw.get("rejection_reason") or raw.get("cancellation_reason")
                  or raw.get("reason"))
        if "reject" in state or (reason and "reject" in str(reason).lower()):
            status = "rejected"
        elif state in ("closed", "filled"):
            status = "complete"
        elif state in ("cancelled", "canceled"):
            status = "cancelled"
        elif state in ("open", "pending", "partially_filled"):
            status = "open"
        else:
            status = state or "unknown"

        size = float(raw.get("size") or 0)
        unfilled = float(raw.get("unfilled_size") or 0)
        avg = (raw.get("average_fill_price") or raw.get("avg_fill_price")
               or raw.get("limit_price") or raw.get("price") or 0)

        return {
            "order_id": order_id,
            "status": status,
            "avg_price": float(avg or 0),
            "filled_qty": int(size - unfilled),
            "reject_reason": reason,
            "raw": raw,
        }

    def get_orderbook(self, symbol: str, depth: int = 5) -> dict:
        """Public L2 book for a contract (no auth needed)."""
        rows = self._request("GET", f"/v2/l2orderbook/{symbol}",
                             signed=False).get("result", [])
        return rows[0] if isinstance(rows, list) and rows else (rows or {})
