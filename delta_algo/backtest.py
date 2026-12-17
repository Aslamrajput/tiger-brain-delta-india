from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from typing import Iterable

import pandas as pd

from broker.delta_connect import DeltaBroker
from delta_algo.btc_engine import generate_setup


@dataclass
class Trade:
    entry_time: str
    exit_time: str
    direction: str
    entry: float
    exit: float
    pnl_pct: float
    bars_held: int
    exit_reason: str


@dataclass
class BacktestReport:
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    expectancy_pct: float
    max_drawdown_pct: float


def _metrics(trades: Iterable[Trade]) -> BacktestReport:
    rows = list(trades)
    if not rows:
        return BacktestReport(0, 0, 0, 0.0, 0.0, 0.0, 0.0)
    pnls = [row.pnl_pct for row in rows]
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = 100.0
    peak = equity
    max_drawdown = 0.0
    for pnl in pnls:
        equity *= 1 + pnl / 100
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak * 100)
    profit_factor = gross_profit / gross_loss if gross_loss else (
        float("inf") if gross_profit else 0.0
    )
    return BacktestReport(
        trades=len(rows),
        wins=len(wins),
        losses=len(losses),
        win_rate_pct=len(wins) / len(rows) * 100,
        profit_factor=round(profit_factor, 3) if profit_factor != float("inf") else 999.0,
        expectancy_pct=sum(pnls) / len(pnls),
        max_drawdown_pct=max_drawdown,
    )


def run_7brain_spot_backtest(
    df: pd.DataFrame,
    max_bars: int = 16,
) -> list[Trade]:
    """Chronological spot proxy for the BTC-only 7-brain SMC engine.

    This test does not claim real option P&L. It validates whether the same
    setup engine produces directional edge before option-chain testing.
    """
    if df is None or len(df) < 100:
        return []
    frame = df.copy().sort_index()
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"])

    dummy_chain = pd.DataFrame([
        {"symbol": "C-BTC-TEST", "option_type": "CE", "strike": 1.0,
         "mark_price": 100.0, "expiry_raw": "311229", "volume": 100.0,
         "mark_iv": 0.6},
        {"symbol": "P-BTC-TEST", "option_type": "PE", "strike": 1.0,
         "mark_price": 100.0, "expiry_raw": "311229", "volume": 100.0,
         "mark_iv": 0.6},
    ])

    trades: list[Trade] = []
    i = 80
    while i < len(frame) - max_bars:
        window = frame.iloc[:i + 1]
        ts = pd.Timestamp(frame.index[i])
        setup = generate_setup(window, window, dummy_chain, ts)
        if setup is None:
            i += 1
            continue

        direction = "long" if setup["direction"] == "demand" else "short"
        entry = float(frame["close"].iloc[i])
        zone = setup["zone"]
        if direction == "long":
            structural_stop = float(zone["bottom"])
            stop_distance_pct = max((entry - structural_stop) / entry * 100, 0.15)
            stop = entry * (1 - stop_distance_pct / 100)
            target = entry * (1 + max(stop_distance_pct * 2.0, 0.5) / 100)
        else:
            structural_stop = float(zone["top"])
            stop_distance_pct = max((structural_stop - entry) / entry * 100, 0.15)
            stop = entry * (1 + stop_distance_pct / 100)
            target = entry * (1 - max(stop_distance_pct * 2.0, 0.5) / 100)

        exit_price = None
        exit_reason = "time"
        exit_index = i
        for j in range(i + 1, min(i + max_bars + 1, len(frame))):
            high = float(frame["high"].iloc[j])
            low = float(frame["low"].iloc[j])
            exit_index = j
            if direction == "long":
                if low <= stop:
                    exit_price = stop
                    exit_reason = "stop"
                    break
                if high >= target:
                    exit_price = target
                    exit_reason = "target"
                    break
            else:
                if high >= stop:
                    exit_price = stop
                    exit_reason = "stop"
                    break
                if low <= target:
                    exit_price = target
                    exit_reason = "target"
                    break
        if exit_price is None:
            exit_price = float(frame["close"].iloc[exit_index])

        pnl = (
            (exit_price - entry) / entry * 100
            if direction == "long"
            else (entry - exit_price) / entry * 100
        )
        trades.append(Trade(
            entry_time=str(frame.index[i]),
            exit_time=str(frame.index[exit_index]),
            direction=direction,
            entry=entry,
            exit=exit_price,
            pnl_pct=pnl,
            bars_held=exit_index - i,
            exit_reason=exit_reason,
        ))
        i = exit_index + 1
    return trades


def run_spot_backtest(
    df: pd.DataFrame,
    stop_pct: float = 0.5,
    target_pct: float = 1.0,
    max_bars: int = 16,
) -> list[Trade]:
    """BTC 15m spot backtest. Entry and exit use only candles known by bar i."""
    if df is None or len(df) < 60:
        return []
    frame = df.copy().sort_index()
    for column in ("open", "high", "low", "close"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["open", "high", "low", "close"])
    if len(frame) < 60:
        return []

    ema20 = frame["close"].ewm(span=20, adjust=False).mean()
    ema50 = frame["close"].ewm(span=50, adjust=False).mean()
    range_pct = (frame["high"] - frame["low"]) / frame["close"] * 100
    atr_cap = range_pct.rolling(14).mean()
    trades: list[Trade] = []
    i = 50
    while i < len(frame) - 1:
        close = float(frame["close"].iloc[i])
        fast = float(ema20.iloc[i])
        slow = float(ema50.iloc[i])
        avg_range = float(atr_cap.iloc[i]) if pd.notna(atr_cap.iloc[i]) else 0.0
        if avg_range <= 0 or avg_range > 1.5:
            i += 1
            continue

        if fast > slow and float(frame["close"].iloc[i - 1]) > float(ema20.iloc[i - 1]):
            direction = "long"
        elif fast < slow and float(frame["close"].iloc[i - 1]) < float(ema20.iloc[i - 1]):
            direction = "short"
        else:
            i += 1
            continue

        entry = close
        stop = entry * (1 - stop_pct / 100 if direction == "long" else 1 + stop_pct / 100)
        target = entry * (1 + target_pct / 100 if direction == "long" else 1 - target_pct / 100)
        exit_price = None
        exit_reason = "time"
        exit_index = i
        for j in range(i + 1, min(i + max_bars + 1, len(frame))):
            high = float(frame["high"].iloc[j])
            low = float(frame["low"].iloc[j])
            exit_index = j
            if direction == "long":
                if low <= stop:
                    exit_price = stop
                    exit_reason = "stop"
                    break
                if high >= target:
                    exit_price = target
                    exit_reason = "target"
                    break
            else:
                if high >= stop:
                    exit_price = stop
                    exit_reason = "stop"
                    break
                if low <= target:
                    exit_price = target
                    exit_reason = "target"
                    break
        if exit_price is None:
            exit_price = float(frame["close"].iloc[exit_index])

        pnl = (
            (exit_price - entry) / entry * 100
            if direction == "long"
            else (entry - exit_price) / entry * 100
        )
        trades.append(Trade(
            entry_time=str(frame.index[i]),
            exit_time=str(frame.index[exit_index]),
            direction=direction,
            entry=entry,
            exit=exit_price,
            pnl_pct=pnl,
            bars_held=exit_index - i,
            exit_reason=exit_reason,
        ))
        i = exit_index + 1
    return trades


def walkforward_report(df: pd.DataFrame, train_fraction: float = 0.7) -> dict:
    """Simple chronological split. No parameter optimization is performed."""
    if df is None or len(df) < 100:
        return {"train": None, "test": None}
    split = int(len(df) * train_fraction)
    train = run_7brain_spot_backtest(df.iloc[:split])
    test = run_7brain_spot_backtest(df.iloc[split:])
    return {
        "train": asdict(_metrics(train)),
        "test": asdict(_metrics(test)),
    }


def promote_if_tested(report: BacktestReport) -> dict:
    """Promotion gate: no claim of guaranteed win rate."""
    minimum_trades = 100
    approved = (
        report.trades >= minimum_trades
        and report.profit_factor >= 1.30
        and report.expectancy_pct > 0.15
        and report.max_drawdown_pct <= 15.0
    )
    return {
        "approved_for_more_paper_testing": approved,
        "minimum_trades": minimum_trades,
        "reason": (
            "out-of-sample metrics pass risk gates"
            if approved
            else "insufficient sample or edge below gates"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BTCUSD 15m chronological paper backtest")
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--output", default="")
    args = parser.parse_args(argv)

    broker = DeltaBroker(api_key="", api_secret="")
    frame = broker.fetch_candles("BTCUSD", "15m", args.days)
    trades = run_7brain_spot_backtest(frame)
    report = _metrics(trades)
    walkforward = walkforward_report(frame)
    payload = {
        "symbol": "BTCUSD",
        "venue": "Delta Exchange India",
        "mode": "paper_spot_direction_only",
        "report": asdict(report),
        "walkforward": walkforward,
        "promotion": promote_if_tested(report),
        "trades": [asdict(trade) for trade in trades],
    }
    rendered = json.dumps(payload, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(rendered)
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
