from __future__ import annotations

from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

import pandas as pd

from config import MIN_ZONE_SCORE
from pipeline.intraday_strategies import (
    delta_spike_confirms,
    detect_zones,
    volume_delta,
    zone_touched_on_1m,
)


def closed_candles(
    frame: pd.DataFrame, resolution_seconds: int, now: datetime | pd.Timestamp
) -> pd.DataFrame:
    """Keep only candles whose full interval has elapsed."""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    now_ts = pd.Timestamp(now)
    if frame.index.tz is None and now_ts.tzinfo is not None:
        now_ts = now_ts.tz_localize(None)
    elif frame.index.tz is not None and now_ts.tzinfo is None:
        now_ts = now_ts.tz_localize(frame.index.tz)
    return frame.loc[frame.index + pd.Timedelta(seconds=resolution_seconds) <= now_ts]


def select_option(chain: pd.DataFrame, underlying_price: float, option_type: str,
                  today=None) -> dict | None:
    """Choose the closest-to-ATM live contract with a valid future expiry."""
    if chain is None or chain.empty or underlying_price <= 0:
        return None
    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    required = {"symbol", "option_type", "strike", "mark_price", "expiry_raw"}
    if not required.issubset(chain.columns):
        return None

    candidates = []
    for row in chain.to_dict("records"):
        if row.get("option_type") != option_type:
            continue
        try:
            expiry = datetime.strptime(str(row["expiry_raw"]), "%d%m%y").date()
            strike = float(row["strike"])
            mark_price = float(row["mark_price"])
        except (TypeError, ValueError):
            continue
        if (
            expiry < today
            or not isfinite(strike)
            or not isfinite(mark_price)
            or strike <= 0
            or mark_price <= 0
        ):
            continue
        candidates.append((expiry, abs(strike - underlying_price), row))
    if not candidates:
        return None
    expiry, _, selected = min(candidates, key=lambda item: (item[0], item[1]))
    return {
        "symbol": str(selected["symbol"]),
        "option_type": option_type,
        "strike": float(selected["strike"]),
        "expiry": expiry.isoformat(),
        "mark_price": float(selected["mark_price"]),
        "contract_value": 0.001,
    }


def find_signal(df_15m: pd.DataFrame, df_1m: pd.DataFrame,
                option_chain: pd.DataFrame, now=None) -> dict | None:
    """Find a BTC S/D setup, confirm it on a closed 1m candle, and select an option."""
    if len(df_15m) < 60 or len(df_1m) < 20:
        return None
    now = now or pd.Timestamp.now(tz="Asia/Kolkata")
    closed_15m = closed_candles(df_15m, 15 * 60, now)
    closed_1m = closed_candles(df_1m, 60, now)
    if len(closed_15m) < 60 or len(closed_1m) < 20:
        return None

    zone_index = len(closed_15m) - 1
    signal_bar_index = len(closed_1m) - 1
    signal_bar = closed_1m.iloc[signal_bar_index]
    zones = detect_zones(
        closed_15m, zone_index, lookback=min(120, zone_index + 1),
        cluster_min=4, impulse_min_pct=0.25,
    )
    ema_fast = closed_15m["close"].ewm(span=20, adjust=False).mean()
    ema_slow = closed_15m["close"].ewm(span=50, adjust=False).mean()
    trend_up = float(ema_fast.iloc[-1]) > float(ema_slow.iloc[-1])
    trend_down = float(ema_fast.iloc[-1]) < float(ema_slow.iloc[-1])

    atr = (
        closed_15m["high"].astype(float) - closed_15m["low"].astype(float)
    ).rolling(14).mean()
    atr_pct = float(atr.iloc[-1] / closed_15m["close"].iloc[-1]) if len(atr) else 0.0
    if atr_pct <= 0 or atr_pct > 0.035:
        return None
    candidates = []
    for zone in zones:
        zone_type = zone_touched_on_1m(signal_bar, zone)
        if zone_type is None or zone["score"] < MIN_ZONE_SCORE:
            continue
        if zone_type == "demand" and not trend_up:
            continue
        if zone_type == "supply" and not trend_down:
            continue

        closes = closed_1m["close"].astype(float)
        prior_close = float(closes.iloc[-2])
        current_close = float(closes.iloc[-1])
        continuation = (
            current_close > prior_close
            if zone_type == "demand"
            else current_close < prior_close
        )
        if not continuation:
            continue

        delta = volume_delta(signal_bar)
        is_bullish = zone_type == "demand"
        candle_confirms = (
            float(signal_bar["close"]) > float(signal_bar["open"])
            if is_bullish
            else float(signal_bar["close"]) < float(signal_bar["open"])
        )
        if not candle_confirms or (delta <= 0 if is_bullish else delta >= 0):
            continue

        spike, _, spike_reason = delta_spike_confirms(
            closed_1m, signal_bar_index, zone_type
        )
        score = float(zone["score"]) + (10.0 if spike else 0.0)
        candidates.append((score, zone, zone_type, delta, spike_reason))
    if not candidates:
        return None

    score, zone, zone_type, delta, spike_reason = max(
        candidates, key=lambda item: item[0]
    )
    underlying_price = float(closed_15m.iloc[-1]["close"])
    option_type = "CE" if zone_type == "demand" else "PE"
    contract = select_option(option_chain, underlying_price, option_type)
    if contract is None:
        return None
    return {
        "symbol": "BTCUSD",
        "side": "BUY",
        "direction": zone_type,
        "option_type": option_type,
        "score": round(score, 2),
        "zone": {"top": float(zone["top"]), "bottom": float(zone["bottom"])},
        "underlying_price": underlying_price,
        "bar_time": closed_1m.index[-1].isoformat(),
        "delta_proxy": round(float(delta), 6),
        "delta_spike": spike_reason,
        "contract": contract,
    }
