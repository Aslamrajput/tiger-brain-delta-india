from __future__ import annotations

import argparse
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from broker.delta_connect import DeltaAPIError, DeltaBroker
from config import (
    HISTORY_DAYS_1M,
    HISTORY_DAYS_15M,
    PAPER_STATE_PATH,
    PAPER_STOP_LOSS_PCT,
    PAPER_TARGET_PCT,
    PAPER_TRAIL_ACTIVATION_PCT,
    PAPER_TRAIL_GIVEBACK_PCT,
    POLL_INTERVAL_SECONDS,
    MAX_PAPER_TRADES_PER_DAY,
    MAX_OPTION_SPREAD_PCT,
    MIN_OPTION_VOLUME,
    SYMBOL,
    UNDERLYING,
)
from delta_algo.strategy import find_signal

logger = logging.getLogger("delta_algo.paper")


def _read_state(path: Path) -> dict:
    if not path.exists():
        return {
            "open_position": None,
            "last_signal_bar": None,
            "trades": [],
            "risk_events": [],
        }
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read paper state at {path}: {exc}") from exc


def _write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(temp, path)


def paper_exit_reason(position: dict, mark_price: float) -> str | None:
    if mark_price <= 0:
        return None
    entry = float(position["entry_price"])
    position["peak_price"] = max(float(position.get("peak_price", entry)), mark_price)
    change_pct = (mark_price - entry) / entry * 100
    peak_drawdown_pct = (
        (mark_price - position["peak_price"]) / position["peak_price"] * 100
    )
    if change_pct <= -PAPER_STOP_LOSS_PCT:
        return "stop_loss"
    if change_pct >= PAPER_TARGET_PCT:
        return "target"
    if (
        change_pct >= PAPER_TRAIL_ACTIVATION_PCT
        and peak_drawdown_pct <= -PAPER_TRAIL_GIVEBACK_PCT
    ):
        return "trailing_stop"
    return None


def run_once(broker: DeltaBroker, state_path: Path) -> dict:
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    candles_1m = broker.fetch_candles(SYMBOL, "1m", HISTORY_DAYS_1M)
    candles_15m = broker.fetch_candles(SYMBOL, "15m", HISTORY_DAYS_15M)
    chain = broker.fetch_option_chain(UNDERLYING)
    state = _read_state(state_path)

    position = state.get("open_position")
    if position:
        current = chain.loc[chain["symbol"] == position["option_symbol"]]
        if current.empty:
            return {"status": "position_price_unavailable",
                    "option_symbol": position["option_symbol"]}
        try:
            mark = float(current.iloc[0]["mark_price"])
        except (TypeError, ValueError):
            return {"status": "position_price_unavailable",
                    "option_symbol": position["option_symbol"]}
        if not (mark > 0):
            return {"status": "position_price_unavailable",
                    "option_symbol": position["option_symbol"]}
        reason = paper_exit_reason(position, mark)
        if reason:
            state["trades"].append({
                **position,
                "exit_price": mark,
                "exit_time": now.isoformat(),
                "exit_reason": reason,
                "pnl_per_contract_usd": (mark - float(position["entry_price"])) * 0.001,
            })
            state["open_position"] = None
            _write_state(state_path, state)
            return {"status": "paper_exit", "reason": reason, "price": mark}
        _write_state(state_path, state)
        return {"status": "paper_hold", "option_symbol": position["option_symbol"],
                "mark_price": mark, "peak_price": position["peak_price"]}

    signal = find_signal(candles_15m, candles_1m, chain, now=now)
    if signal is None:
        return {"status": "no_signal"}
    if signal["bar_time"] == state.get("last_signal_bar"):
        return {"status": "bar_already_processed", "bar_time": signal["bar_time"]}

    contract = signal["contract"]
    today_key = now.date().isoformat()
    trades_today = [
        trade for trade in state.get("trades", [])
        if str(trade.get("entry_time", "")).startswith(today_key)
    ]
    if len(trades_today) >= MAX_PAPER_TRADES_PER_DAY:
        state.setdefault("risk_events", []).append({
            "time": now.isoformat(),
            "event": "daily_paper_trade_cap",
            "trades_today": len(trades_today),
        })
        _write_state(state_path, state)
        return {"status": "risk_limit", "reason": "daily_paper_trade_cap"}

    try:
        option_volume = float(broker.get_option_volume(contract["symbol"]))
    except (AttributeError, DeltaAPIError, TypeError, ValueError):
        option_volume = 0.0
    if option_volume < MIN_OPTION_VOLUME:
        return {
            "status": "liquidity_skip",
            "reason": "option_volume_too_low",
            "option_volume": option_volume,
        }

    try:
        bid, ask = broker.get_bid_ask(contract["symbol"])
    except (AttributeError, DeltaAPIError, TypeError, ValueError):
        bid, ask = None, None
    if bid is not None and ask is not None and bid > 0 and ask > bid:
        spread_pct = (ask - bid) / ((ask + bid) / 2) * 100
        if spread_pct > MAX_OPTION_SPREAD_PCT:
            return {
                "status": "liquidity_skip",
                "reason": "option_spread_too_wide",
                "spread_pct": round(spread_pct, 3),
            }

    position = {
        "option_symbol": contract["symbol"],
        "option_type": contract["option_type"],
        "underlying_price": signal["underlying_price"],
        "entry_price": contract["mark_price"],
        "peak_price": contract["mark_price"],
        "option_volume": option_volume,
        "bid": bid,
        "ask": ask,
        "quantity_contracts": 1,
        "contract_value_btc": contract["contract_value"],
        "entry_time": now.isoformat(),
        "signal": signal,
    }
    state["open_position"] = position
    state["last_signal_bar"] = signal["bar_time"]
    _write_state(state_path, state)
    return {"status": "paper_entry", **signal}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BTC Delta India paper-trading scanner")
    parser.add_argument("--once", action="store_true", help="Run one scan and exit")
    parser.add_argument("--state", default=PAPER_STATE_PATH, help="Paper state JSON path")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    # No credentials are loaded: this runner only calls public market-data APIs.
    broker = DeltaBroker(api_key="", api_secret="")
    state_path = Path(args.state)
    while True:
        result = run_once(broker, state_path)
        print(json.dumps(result, indent=2, default=str))
        if args.once:
            return 0
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
