from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import time
from typing import Iterable

import numpy as np
import pandas as pd


@dataclass
class BrainScore:
    brain: int
    name: str
    score: float
    aligned: bool
    detail: str


def _swing_points(frame: pd.DataFrame, window: int = 5) -> tuple[list[float], list[float]]:
    highs: list[float] = []
    lows: list[float] = []
    for i in range(window, len(frame) - window):
        high = frame["high"].astype(float).iloc[i]
        low = frame["low"].astype(float).iloc[i]
        if high == frame["high"].astype(float).iloc[i-window:i+window+1].max():
            highs.append(float(high))
        if low == frame["low"].astype(float).iloc[i-window:i+window+1].min():
            lows.append(float(low))
    return highs[-8:], lows[-8:]


def market_structure(frame: pd.DataFrame) -> dict:
    if len(frame) < 30:
        return {"direction": "range", "bos": False, "choch": False, "score": 0.0}
    highs, lows = _swing_points(frame)
    close = float(frame["close"].iloc[-1])
    prior_close = float(frame["close"].iloc[-2])
    previous_high = highs[-1] if highs else float(frame["high"].max())
    previous_low = lows[-1] if lows else float(frame["low"].min())
    bos_up = prior_close <= previous_high < close
    bos_down = prior_close >= previous_low > close
    ema20 = frame["close"].ewm(span=20, adjust=False).mean()
    ema50 = frame["close"].ewm(span=50, adjust=False).mean()
    trend_up = float(ema20.iloc[-1]) > float(ema50.iloc[-1])
    trend_down = float(ema20.iloc[-1]) < float(ema50.iloc[-1])
    if trend_up and close > float(frame["close"].iloc[-20]):
        direction = "up"
    elif trend_down and close < float(frame["close"].iloc[-20]):
        direction = "down"
    elif bos_up or (trend_up and close > previous_high):
        direction = "up"
    elif bos_down or (trend_down and close < previous_low):
        direction = "down"
    else:
        direction = "range"
    score = 18.0 if direction != "range" else 6.0
    if direction == "up" and trend_up:
        score += 7.0
    if direction == "down" and trend_down:
        score += 7.0
    return {
        "direction": direction,
        "bos": bos_up or bos_down,
        "choch": False,
        "score": score,
    }


def supply_demand_zones(frame: pd.DataFrame, i: int, lookback: int = 80) -> list[dict]:
    if i < 15:
        return []
    start = max(0, i - lookback)
    result: list[dict] = []
    close = frame["close"].astype(float)
    open_ = frame["open"].astype(float)
    high = frame["high"].astype(float)
    low = frame["low"].astype(float)
    volume = frame["volume"].astype(float)
    for k in range(start + 8, i - 2):
        body = abs(float(close.iloc[k] - open_.iloc[k]))
        rng = float(high.iloc[k] - low.iloc[k])
        if rng <= 0:
            continue
        body_ratio = body / rng
        if body_ratio >= 0.35:
            continue
        window = volume.iloc[max(start, k - 20):k]
        avg_volume = float(window.mean()) if len(window) else 0.0
        vol_ratio = float(volume.iloc[k] / avg_volume) if avg_volume > 0 else 0.0
        zone_top = float(high.iloc[k:k+3].max())
        zone_bottom = float(low.iloc[k:k+3].min())

        following = close.iloc[k+1:k+6]
        if len(following) >= 3:
            departure_up = (float(following.max()) - zone_top) / max(zone_top, 1e-9)
            departure_down = (zone_bottom - float(following.min())) / max(zone_bottom, 1e-9)
            if departure_up >= 0.0015:
                fresh = not (close.iloc[k+3:i+1] < zone_bottom).any()
                result.append({"type": "demand", "top": zone_top, "bottom": zone_bottom,
                               "score": 65 + 10 * min(vol_ratio, 2.0),
                               "fresh": fresh, "bar": k})
            if departure_down >= 0.0015:
                fresh = not (close.iloc[k+3:i+1] > zone_top).any()
                result.append({"type": "supply", "top": zone_top, "bottom": zone_bottom,
                               "score": 65 + 10 * min(vol_ratio, 2.0),
                               "fresh": fresh, "bar": k})
    return [z for z in result if z["fresh"]][-12:]


def fair_value_gaps(frame: pd.DataFrame, i: int, lookback: int = 60) -> list[dict]:
    result: list[dict] = []
    start = max(2, i - lookback)
    for k in range(start, i + 1):
        h1 = float(frame["high"].iloc[k - 2])
        l3 = float(frame["low"].iloc[k])
        l1 = float(frame["low"].iloc[k - 2])
        h3 = float(frame["high"].iloc[k])
        if l3 > h1:
            result.append({"type": "bullish", "top": l3, "bottom": h1, "bar": k,
                           "filled": (frame["low"].iloc[k+1:i+1] <= h1).any()
                           if k + 1 <= i else False})
        elif h3 < l1:
            result.append({"type": "bearish", "top": l1, "bottom": h3, "bar": k,
                           "filled": (frame["high"].iloc[k+1:i+1] >= l1).any()
                           if k + 1 <= i else False})
    return [gap for gap in result if not gap["filled"]][-8:]


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def btc_session_score(now: pd.Timestamp) -> tuple[float, str]:
    if now.tzinfo is not None:
        now = now.tz_convert("Asia/Kolkata")
    else:
        now = now.tz_localize("Asia/Kolkata")
    clock = now.time()
    if time(0, 0) <= clock < time(2, 0):
        return 8.0, "Asia quiet"
    if time(2, 0) <= clock < time(6, 0):
        return 11.0, "Asia session"
    if time(6, 0) <= clock < time(10, 0):
        return 9.0, "Europe open"
    if time(10, 0) <= clock < time(15, 0):
        return 12.0, "US pre-market"
    if time(15, 0) <= clock < time(22, 0):
        return 15.0, "US session"
    return 10.0, "late session"


def realized_volatility(frame: pd.DataFrame, bars_per_day: int = 96) -> float:
    close = frame["close"].astype(float)
    returns = np.log(close).diff().dropna()
    if len(returns) < 20:
        return 0.0
    return float(returns.iloc[-96:].std(ddof=1) * np.sqrt(bars_per_day * 365))


def generate_setup(
    df_15m: pd.DataFrame,
    df_1m: pd.DataFrame,
    option_chain: pd.DataFrame,
    now: pd.Timestamp,
) -> dict | None:
    if len(df_15m) < 80 or len(df_1m) < 30 or option_chain is None or option_chain.empty:
        return None

    last_15 = df_15m.iloc[-1]
    bar_1m = df_1m.iloc[-1]
    close_15 = float(last_15["close"])
    structure = market_structure(df_15m)
    zones = supply_demand_zones(df_15m, len(df_15m) - 1)

    direction = None
    best_zone = None
    for zone in zones:
        low = float(bar_1m["low"])
        high = float(bar_1m["high"])
        if zone["type"] == "demand" and low <= zone["top"] * 1.001 and low >= zone["bottom"] * 0.997:
            direction = "BUY"
            best_zone = zone
            break
        if zone["type"] == "supply" and high >= zone["bottom"] * 0.999 and high <= zone["top"] * 1.003:
            direction = "SELL"
            best_zone = zone
            break
    if direction is None or best_zone is None:
        return None

    candle_direction = "BUY" if float(bar_1m["close"]) > float(bar_1m["open"]) else "SELL"
    if candle_direction != direction:
        return None

    fast = df_15m["close"].ewm(span=20, adjust=False).mean()
    slow = df_15m["close"].ewm(span=50, adjust=False).mean()
    trend_aligned = (
        direction == "BUY" and float(fast.iloc[-1]) > float(slow.iloc[-1])
    ) or (
        direction == "SELL" and float(fast.iloc[-1]) < float(slow.iloc[-1])
    )

    rsi_value = float(rsi(df_15m["close"]).iloc[-1])
    rsi_aligned = (direction == "BUY" and rsi_value >= 52) or (
        direction == "SELL" and rsi_value <= 48
    )

    volume = float(bar_1m.get("volume", 0) or 0)
    prior_volume = df_1m["volume"].astype(float).iloc[-21:-1].mean()
    volume_confirmed = prior_volume <= 0 or volume >= prior_volume * 1.15

    gaps = fair_value_gaps(df_15m, len(df_15m) - 1)
    gap_aligned = any(
        gap["type"] == ("bullish" if direction == "BUY" else "bearish")
        and float(last_15["close"]) >= gap["bottom"]
        and float(last_15["close"]) <= gap["top"]
        for gap in gaps
    )

    liquidity_pass = True
    liquidity_detail = "live option chain"
    valid_contracts = option_chain[
        (pd.to_numeric(option_chain["mark_price"], errors="coerce") > 0)
        & (pd.to_numeric(option_chain["volume"], errors="coerce").fillna(0) >= 1)
    ]
    if valid_contracts.empty:
        liquidity_pass = False
        liquidity_detail = "no liquid BTC option"

    rv = realized_volatility(df_15m)
    volatility_safe = 0.20 <= rv <= 1.25

    session_score, session_detail = btc_session_score(now)

    brains = [
        BrainScore(1, "BTC Structure", structure["score"],
                   structure["direction"] == ("up" if direction == "BUY" else "down"),
                   f"{structure['direction']}, BOS={structure['bos']}"),
        BrainScore(2, "SMC Supply/Demand", float(best_zone["score"]),
                   trend_aligned and volume_confirmed,
                   f"{direction} zone fresh={best_zone['fresh']}, volume={volume_confirmed}"),
        BrainScore(3, "FVG/Liquidity", 18.0 if gap_aligned else 8.0,
                   gap_aligned, f"unfilled gap={gap_aligned}"),
        BrainScore(4, "Option Liquidity", 18.0 if liquidity_pass else 0.0,
                   liquidity_pass, liquidity_detail),
        BrainScore(5, "Risk/Volatility", 18.0 if volatility_safe else 0.0,
                   volatility_safe, f"realized_vol={rv:.3f}"),
        BrainScore(6, "Momentum/RSI", 18.0 if rsi_aligned else 8.0,
                   rsi_aligned, f"RSI={rsi_value:.1f}"),
        BrainScore(7, "Session", session_score,
                   session_score >= 12.0, session_detail),
    ]

    total = sum(brain.score for brain in brains)
    aligned = sum(brain.aligned for brain in brains)
    if aligned < 5 or total < 82:
        return None

    option_type = "CE" if direction == "BUY" else "PE"
    contracts = valid_contracts[
        valid_contracts["option_type"].astype(str).str.upper() == option_type
    ]
    if contracts.empty:
        return None
    contracts = contracts.copy()
    contracts["_distance"] = (
        pd.to_numeric(contracts["strike"], errors="coerce") - close_15
    ).abs()
    contract = contracts.sort_values(
        ["expiry_raw", "_distance"], ascending=[True, True]
    ).iloc[0]

    return {
        "symbol": "BTCUSD",
        "side": "BUY",
        "direction": "demand" if direction == "BUY" else "supply",
        "option_type": option_type,
        "underlying_price": close_15,
        "zone": best_zone,
        "score": round(total, 2),
        "aligned_brains": aligned,
        "brains": [asdict(brain) for brain in brains],
        "bar_time": df_1m.index[-1].isoformat(),
        "contract": {
            "symbol": str(contract["symbol"]),
            "option_type": option_type,
            "strike": float(contract["strike"]),
            "expiry_raw": str(contract["expiry_raw"]),
            "mark_price": float(contract["mark_price"]),
            "mark_iv": float(contract.get("mark_iv", 0) or 0),
            "contract_value": 0.001,
        },
    }
