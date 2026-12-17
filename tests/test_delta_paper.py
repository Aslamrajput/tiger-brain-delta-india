from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from broker.delta_connect import DeltaBroker
from delta_algo.paper_runner import paper_exit_reason
from delta_algo.strategy import closed_candles, select_option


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
