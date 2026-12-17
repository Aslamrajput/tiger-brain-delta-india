from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from broker.delta_connect import DeltaBroker
from delta_algo.paper_runner import paper_exit_reason
from delta_algo.strategy import closed_candles, select_option
from delta_algo.backtest import _metrics, promote_if_tested, run_spot_backtest
from delta_algo.backtest import BacktestReport


def test_closed_candles_excludes_current_bar():
    index = pd.DatetimeIndex(
        ["2026-12-17 10:00:00+05:30", "2026-12-17 10:01:00+05:30"]
    )
    frame = pd.DataFrame({"close": [100.0, 101.0]}, index=index)

    got = closed_candles(frame, 60, pd.Timestamp("2026-12-17 10:02:00+05:30"))

    assert got["close"].tolist() == [100.0, 101.0]


def test_closed_candles_keeps_only_fully_elapsed_bars():
    index = pd.DatetimeIndex(
        ["2026-12-17 10:00:00+05:30", "2026-12-17 10:01:00+05:30"]
    )
    frame = pd.DataFrame({"close": [100.0, 101.0]}, index=index)

    got = closed_candles(frame, 60, pd.Timestamp("2026-12-17 10:01:30+05:30"))

    assert got["close"].tolist() == [100.0]


def test_select_option_filters_expired_and_picks_nearest_atm():
    chain = pd.DataFrame([
        {"symbol": "C-BTC-99000-161226", "option_type": "CE",
         "strike": 99000, "mark_price": 250, "expiry_raw": "161226"},
        {"symbol": "C-BTC-101000-181226", "option_type": "CE",
         "strike": 101000, "mark_price": 180, "expiry_raw": "181226"},
        {"symbol": "C-BTC-100500-181226", "option_type": "CE",
         "strike": 100500, "mark_price": 220, "expiry_raw": "181226"},
    ])

    got = select_option(chain, 100400, "CE", today=date(2026, 12, 17))

    assert got["symbol"] == "C-BTC-100500-181226"
    assert got["contract_value"] == pytest.approx(0.001)


@pytest.mark.parametrize(
    "mark,expected",
    [(74, "stop_loss"), (151, "target"), (110, None)],
)
def test_paper_exit_rules(mark, expected):
    position = {"entry_price": 100.0, "peak_price": 100.0}

    assert paper_exit_reason(position, mark) == expected


def test_paper_trailing_stop_tracks_peak():
    position = {"entry_price": 100.0, "peak_price": 160.0}

    assert paper_exit_reason(position, 132.0) == "trailing_stop"
    assert position["peak_price"] == 160.0


def test_public_data_calls_do_not_sign_requests():
    broker = DeltaBroker(api_key="", api_secret="")
    captured = []

    def fake_request(method, path, query="", signed=True, **kwargs):
        captured.append((path, signed))
        if path == "/v2/history/candles":
            return {"result": []}
        return {"result": []}

    with patch.object(broker, "_request", side_effect=fake_request):
        broker.get_products()
        broker.get_tickers()
        broker.get_candles("BTCUSD", "1m", 1, 2)

    assert captured == [
        ("/v2/products", False),
        ("/v2/tickers", False),
        ("/v2/history/candles", False),
    ]


def test_spot_backtest_never_uses_future_bars_to_build_entry():
    index = pd.date_range("2026-01-01", periods=100, freq="15min", tz="UTC")
    close = pd.Series(range(100, 200), index=index, dtype=float)
    frame = pd.DataFrame({
        "open": close - 0.2,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 100,
    }, index=index)

    trades = run_spot_backtest(frame)

    assert trades
    assert all(trade.entry_time in [str(index[i]) for i in range(len(index))] for trade in trades)
    assert all(trade.bars_held >= 1 for trade in trades)


def test_promotion_gate_rejects_small_and_unprofitable_samples():
    report = BacktestReport(
        trades=20,
        wins=18,
        losses=2,
        win_rate_pct=90.0,
        profit_factor=1.1,
        expectancy_pct=-0.2,
        max_drawdown_pct=30.0,
    )

    assert promote_if_tested(report)["approved_for_more_paper_testing"] is False


def test_promotion_gate_accepts_only_metrics_with_real_sample():
    report = BacktestReport(
        trades=250,
        wins=125,
        losses=125,
        win_rate_pct=50.0,
        profit_factor=1.5,
        expectancy_pct=0.25,
        max_drawdown_pct=12.0,
    )

    assert promote_if_tested(report)["approved_for_more_paper_testing"] is True
