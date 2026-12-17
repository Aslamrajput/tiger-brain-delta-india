from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from broker.delta_connect import DeltaBroker
from delta_algo.paper_runner import paper_exit_reason
from delta_algo.strategy import closed_candles, htf_trend_allows, select_option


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


def _trend_frame(step: float, bars: int = 80) -> pd.DataFrame:
    index = pd.date_range("2026-12-17 00:00:00+05:30", periods=bars, freq="15min")
    close = [45000.0 + step * i for i in range(bars)]
    return pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1.0},
        index=index,
    )


def test_htf_trend_allows_only_with_trend():
    up = _trend_frame(5.0)
    down = _trend_frame(-5.0)

    assert htf_trend_allows(up, "demand") is True
    assert htf_trend_allows(up, "supply") is False
    assert htf_trend_allows(down, "supply") is True
    assert htf_trend_allows(down, "demand") is False


def test_htf_trend_filter_can_be_disabled():
    down = _trend_frame(-5.0)
    assert htf_trend_allows(down, "demand", required=False) is True


def test_htf_trend_allows_when_history_too_short():
    short = _trend_frame(-5.0, bars=10)
    assert htf_trend_allows(short, "demand") is True
