from __future__ import annotations

import os


SYMBOL = "BTCUSD"
UNDERLYING = "BTC"
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
HISTORY_DAYS_1M = 3
HISTORY_DAYS_15M = 20
MIN_ZONE_SCORE = float(os.getenv("MIN_ZONE_SCORE", "55"))
# Only take setups that agree with the 15m EMA slope. Measured on 30 days of
# real option candles: the unfiltered engine lost money in both halves of the
# sample, the trend-filtered one was positive in both.
REQUIRE_HTF_TREND = os.getenv("REQUIRE_HTF_TREND", "1").lower() not in ("0", "false", "no")
HTF_EMA_PERIOD = int(os.getenv("HTF_EMA_PERIOD", "50"))
HTF_SLOPE_LOOKBACK = int(os.getenv("HTF_SLOPE_LOOKBACK", "20"))
PAPER_STOP_LOSS_PCT = 25.0
PAPER_TARGET_PCT = 50.0
PAPER_TRAIL_ACTIVATION_PCT = 30.0
PAPER_TRAIL_GIVEBACK_PCT = 15.0
PAPER_STATE_PATH = os.getenv("PAPER_STATE_PATH", "data/paper_state.json")
