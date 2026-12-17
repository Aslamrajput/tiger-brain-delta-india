from __future__ import annotations

import os


SYMBOL = "BTCUSD"
UNDERLYING = "BTC"
POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
HISTORY_DAYS_1M = 3
HISTORY_DAYS_15M = 20
MIN_ZONE_SCORE = float(os.getenv("MIN_ZONE_SCORE", "75"))
MIN_OPTION_VOLUME = float(os.getenv("MIN_OPTION_VOLUME", "1"))
MAX_OPTION_SPREAD_PCT = float(os.getenv("MAX_OPTION_SPREAD_PCT", "2.0"))
MAX_PAPER_TRADES_PER_DAY = int(os.getenv("MAX_PAPER_TRADES_PER_DAY", "3"))
PAPER_STOP_LOSS_PCT = float(os.getenv("PAPER_STOP_LOSS_PCT", "25"))
PAPER_TARGET_PCT = float(os.getenv("PAPER_TARGET_PCT", "50"))
PAPER_TRAIL_ACTIVATION_PCT = float(os.getenv("PAPER_TRAIL_ACTIVATION_PCT", "30"))
PAPER_TRAIL_GIVEBACK_PCT = float(os.getenv("PAPER_TRAIL_GIVEBACK_PCT", "15"))
PAPER_STATE_PATH = os.getenv("PAPER_STATE_PATH", "data/paper_state.json")
