"""Delta Exchange India WebSocket feed for BTC 24/7 trading.

Unlike Angel One (which streams ticks carrying *cumulative day volume* and
needs TickCandleBuilder to diff them into bars), Delta pushes **complete
OHLCV bars** on the `candlestick_1m` / `candlestick_15m` channels. Each
message is the current state of one bar, so the store simply upserts the bar
identified by its candle-start timestamp.

Message shape (private socket, key-auth required):
    {"type":"candlestick_1m","sy":"BTCUSD","res":"1m",
     "o":..,"h":..,"l":..,"c":..,"v":..,
     "cst":<candle start, microseconds>,"ts":<event, microseconds>}

Usage:
    ws = DeltaWebSocket()
    ws.seed_history("BTCUSD", days_back=5)
    ws.start()
    df = ws.get_1m_dataframe("BTCUSD")
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import pandas as pd

try:
    import websocket  # websocket-client
except ImportError:  # pragma: no cover
    websocket = None

from broker.delta_connect import DELTA_WS_PRIVATE, IST, DeltaBroker

logger = logging.getLogger(__name__)

OHLCV_COLUMNS = ["open", "high", "low", "close", "volume"]
MAX_BARS_KEPT = 1500

# Delta omits a "v" field on some bar updates; treat missing as 0.
FIELD_MAP = {"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"}


class DeltaWebSocket:
    """Live BTC (or any Delta symbol) bar feed with auto-reconnect.

    Thread-safe: bars are written from the socket thread and read from the
    trading thread, guarded by a lock.
    """

    def __init__(self, broker: DeltaBroker | None = None,
                 resolutions: tuple[str, ...] = ("1m", "15m")):
        self.broker = broker or DeltaBroker()
        self.resolutions = resolutions
        self.url = DELTA_WS_PRIVATE

        self._ws = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._authenticated = threading.Event()
        self._last_error: str | None = None
        self._lock = threading.RLock()

        self._bars: dict[tuple[str, str], list[dict]] = {}
        self._ltp: dict[str, float] = {}
        self._last_msg_ts: float = 0.0
        self._msg_count = 0
        self._symbols: set[str] = set()
        self._reconnects = 0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, symbols: list[str] | None = None, block: bool = False) -> None:
        if websocket is None:
            raise RuntimeError("websocket-client not installed")
        if symbols:
            self._symbols.update(symbols)
        if not self._symbols:
            raise ValueError("no symbols to subscribe")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_forever, daemon=True,
                                        name="delta-ws")
        self._thread.start()
        if block:
            self._thread.join()

    def stop(self) -> None:
        self._stop.set()
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)

    def subscribe(self, symbols: list[str]) -> None:
        new = [s for s in symbols if s not in self._symbols]
        if not new:
            return
        self._symbols.update(new)
        if self._authenticated.is_set() and self._ws is not None:
            self._send_subscribe(new)

    # Angel-shaped aliases so the live engine can drive either feed.
    def subscribe_symbols(self, symbols: list[str]) -> None:
        """Start the feed on first call, then subscribe (Angel's method name)."""
        if self._thread is None:
            self.start(symbols)
            return
        self.subscribe(symbols)

    def get_ltp_by_symbol(self, symbol: str) -> float:
        return self.get_ltp(symbol)

    def _resolve_symbol_token(self, symbol: str):
        """Delta trades by symbol name, so the symbol is its own token.

        Mirrors TigerWebSocket._resolve_symbol_token so the live engine can
        merge WS candles without knowing which feed is active.
        """
        return symbol if symbol in self._symbols else None

    def get_1m_candles(self, token: str, min_bars: int = 5):
        """Live 1m candles for a symbol, or None if not enough bars yet."""
        return self.get_1m_dataframe(str(token), min_bars)

    def _run_forever(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self._ws = websocket.WebSocketApp(
                    self.url,
                    on_open=self._on_open,
                    on_message=self._on_message,
                    on_error=self._on_error,
                    on_close=self._on_close,
                )
                self._ws.run_forever(ping_interval=20, ping_timeout=10)
            except Exception as exc:
                logger.warning("Delta WS crashed: %s", exc)
            self._connected.clear()
            if self._stop.is_set():
                break
            self._reconnects += 1
            logger.warning("Delta WS reconnecting in %.1fs (attempt %d)",
                           backoff, self._reconnects)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 30.0)

    def _on_open(self, wsapp) -> None:
        self._connected.set()
        logger.info("Delta WS connected (private): %s", self.url)
        self._send_auth()

    def _send_auth(self) -> None:
        """Authenticate the socket. Delta expects this as the first message.

        The signature covers "GET" + timestamp + "/live" — Delta signs the
        /live path regardless of the request path, which is why the literal
        is used here rather than `self.url`.
        """
        api_key = getattr(self.broker, "api_key", None)
        api_secret = getattr(self.broker, "api_secret", None)
        if not api_key or not api_secret:
            self._last_error = "missing Delta API key/secret — cannot authenticate"
            logger.error("Delta WS %s", self._last_error)
            return
        timestamp = str(int(time.time()))
        signature = hmac.new(
            api_secret.encode(), ("GET" + timestamp + "/live").encode(),
            hashlib.sha256,
        ).hexdigest()
        payload = {
            "type": "key-auth",
            "payload": {"api-key": api_key, "signature": signature,
                        "timestamp": timestamp},
        }
        try:
            self._ws.send(json.dumps(payload))
            logger.info("Delta WS key-auth sent")
        except Exception as exc:
            self._last_error = f"key-auth send failed: {exc}"
            logger.warning("Delta WS %s", self._last_error)

    def _send_subscribe(self, symbols: list[str]) -> None:
        channels = [{"name": f"candlestick_{res}", "symbols": symbols}
                    for res in self.resolutions]
        payload = {"type": "subscribe", "payload": {"channels": channels}}
        try:
            self._ws.send(json.dumps(payload))
            logger.info("Delta WS subscribed: %s x %s", symbols, self.resolutions)
        except Exception as exc:
            logger.warning("Delta WS subscribe failed: %s", exc)

    def _on_message(self, wsapp, message) -> None:
        try:
            data = json.loads(message)
        except (TypeError, ValueError):
            return
        msg_type = data.get("type", "")
        if msg_type == "key-auth":
            self._handle_auth_ack(data)
            return
        # No market data before the socket is authenticated — an open but
        # unauthenticated socket must not feed the engine.
        if not self._authenticated.is_set():
            return
        if msg_type.startswith("candlestick_"):
            self._store_bar(msg_type.replace("candlestick_", ""), data)
        elif msg_type == "trades":
            sym = data.get("sy")
            price = data.get("p")
            if sym and price is not None:
                with self._lock:
                    self._ltp[sym] = float(price)
        else:
            return  # subscription acks / heartbeats
        with self._lock:
            self._msg_count += 1
            self._last_msg_ts = time.time()

    def _handle_auth_ack(self, data: dict) -> None:
        if data.get("success"):
            self._authenticated.set()
            self._last_error = None
            logger.info("Delta WS authenticated (private feed)")
            self._send_subscribe(sorted(self._symbols))
        else:
            self._authenticated.clear()
            self._last_error = str(data.get("status") or data.get("error")
                                   or "authentication rejected")
            logger.error("Delta WS auth failed: %s", self._last_error)

    def _on_error(self, wsapp, error) -> None:
        self._last_error = str(error)
        logger.warning("Delta WS error: %s", error)

    def _on_close(self, wsapp, *args) -> None:
        self._connected.clear()
        self._authenticated.clear()
        logger.warning("Delta WS closed")

    # ------------------------------------------------------------------
    # Bar storage
    # ------------------------------------------------------------------
    def _store_bar(self, resolution: str, data: dict) -> None:
        symbol = data.get("sy")
        cst = data.get("cst")
        if not symbol or cst is None:
            return
        try:
            ts = pd.Timestamp(int(cst), unit="us", tz="UTC").tz_convert(IST)
        except (ValueError, TypeError, OverflowError):
            return

        bar = {"ts": ts}
        for src, dst in FIELD_MAP.items():
            val = data.get(src)
            bar[dst] = float(val) if val is not None else 0.0

        key = (symbol, resolution)
        with self._lock:
            bars = self._bars.setdefault(key, [])
            if bars and bars[-1]["ts"] == ts:
                bars[-1] = bar
            else:
                bars.append(bar)
                if len(bars) > MAX_BARS_KEPT:
                    del bars[: len(bars) - MAX_BARS_KEPT]
            self._ltp.setdefault(symbol, bar["close"])

    # ------------------------------------------------------------------
    # History seeding
    # ------------------------------------------------------------------
    def seed_history(self, symbol: str, days_back: int = 5,
                     resolutions: tuple[str, ...] | None = None) -> dict:
        """Preload REST candles so the strategy has enough bars immediately.

        Delta's 1m history is limited to ~4000 bars per request; 5 days of 1m
        is ~7200 bars, so this paginates via DeltaBroker.fetch_candles.
        """
        resolutions = resolutions or self.resolutions
        loaded = {}
        for res in resolutions:
            try:
                df = self.broker.fetch_candles(symbol, res, days_back)
            except Exception as exc:
                logger.warning("seed_history %s %s failed: %s", symbol, res, exc)
                continue
            if df.empty:
                continue
            bars = [{"ts": idx, "open": r.open, "high": r.high, "low": r.low,
                     "close": r.close, "volume": r.volume}
                    for idx, r in df.iterrows()]
            key = (symbol, res)
            with self._lock:
                existing = self._bars.setdefault(key, [])
                have = {b["ts"] for b in existing}
                merged = [b for b in bars if b["ts"] not in have] + existing
                merged.sort(key=lambda b: b["ts"])
                self._bars[key] = merged[-MAX_BARS_KEPT:]
            loaded[res] = len(bars)
            logger.info("Delta WS seeded %s %s: %d bars", symbol, res, len(bars))
        return loaded

    # ------------------------------------------------------------------
    # Read API (mirrors TickCandleBuilder)
    # ------------------------------------------------------------------
    def get_dataframe(self, symbol: str, resolution: str = "1m",
                      min_bars: int = 5) -> pd.DataFrame | None:
        with self._lock:
            bars = list(self._bars.get((symbol, resolution), []))
        if len(bars) < min_bars:
            return None
        df = pd.DataFrame(bars).set_index("ts")
        df.index.name = "datetime"
        return df[OHLCV_COLUMNS]

    def get_1m_dataframe(self, symbol: str, min_bars: int = 5) -> pd.DataFrame | None:
        return self.get_dataframe(symbol, "1m", min_bars)

    def get_15m_dataframe(self, symbol: str, min_bars: int = 5) -> pd.DataFrame | None:
        return self.get_dataframe(symbol, "15m", min_bars)

    def get_ltp(self, symbol: str) -> float:
        with self._lock:
            return self._ltp.get(symbol, 0.0)

    def get_bar_count(self, symbol: str, resolution: str = "1m") -> int:
        with self._lock:
            return len(self._bars.get((symbol, resolution), []))

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------
    def is_connected(self) -> bool:
        """True only when the socket is open AND authenticated.

        A socket that is merely open is not a usable feed: Delta withholds
        data until key-auth succeeds.
        """
        return self._connected.is_set() and self._authenticated.is_set()

    @property
    def tick_count(self) -> int:
        with self._lock:
            return self._msg_count

    def last_tick_age_seconds(self) -> float:
        with self._lock:
            if not self._last_msg_ts:
                return float("inf")
            return time.time() - self._last_msg_ts

    def is_healthy(self, max_age: float = 120.0) -> bool:
        return self.is_connected() and self.last_tick_age_seconds() < max_age

    def status(self) -> dict:
        """Connection state in the Angel-compatible shape the engine reads.

        The engine logs `healthy` / `tick_count` / `subscribed_tokens` /
        `last_error`, so those names are provided alongside Delta's own.
        """
        connected = self.is_connected()
        return {
            "healthy": connected,
            "connected": connected,
            "reconnects": self._reconnects,
            "tick_count": self.tick_count,
            "messages": self.tick_count,
            "subscribed_tokens": len(self._symbols),
            "last_tick_age_s": round(self.last_tick_age_seconds(), 2),
            "last_error": self._last_error,
            "private": True,
            "authenticated": self._authenticated.is_set(),
            "symbols": sorted(self._symbols),
            "bars": {f"{s}/{r}": len(v) for (s, r), v in self._bars.items()},
        }
