from __future__ import annotations

from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

import pandas as pd

from delta_algo.btc_engine import generate_setup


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
    if now is None:
        now = pd.Timestamp.now(tz="Asia/Kolkata")
    return generate_setup(df_15m, df_1m, option_chain, pd.Timestamp(now))
