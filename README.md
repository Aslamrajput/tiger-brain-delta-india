# Tiger Brain — Delta Exchange India

BTC-only, paper-trading adaptation of Tiger Brain for Delta Exchange India.
The scanner reads BTCUSD candles and BTC options from Delta's public market
data API. It does not place or cancel orders.

## What it contains

- `broker/delta_connect.py`: Delta India REST client. Public market-data calls
  work without an API key; private account/order methods require credentials
  and a whitelisted caller IP.
- `broker/delta_websocket.py`: authenticated Delta candle WebSocket adapter.
- `pipeline/intraday_strategies.py`: supply/demand zone and price/volume
  confirmation helpers adapted from the original Tiger Brain.
- `delta_algo/strategy.py`: BTC-only closed-candle signal and nearest-expiry,
  near-ATM option selection.
- `delta_algo/paper_runner.py`: paper entries/exits saved locally to
  `data/paper_state.json`; no broker order calls.

The paper simulator tracks one contract (each Delta BTC option contract is
0.001 BTC) and uses a 25% premium stop, 50% target, and trailing protection.
This is a testing scaffold, not evidence of profitability or a live-ready
strategy. Paper fills use option mark prices and do not model execution
slippage, fees, or partial fills.

## Run

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install -r requirements-dev.txt

# One public-data scan; no credentials or IP whitelist needed
python -m delta_algo.paper_runner --once

# Keep scanning; paper state persists between runs
python -m delta_algo.paper_runner

# Offline unit tests
python -m pytest -q
```

For a one-time EC2 paper scan, configure the repository Actions secrets
`EC2_HOST`, `EC2_USER`, and `EC2_SSH_KEY`, then run **Deploy and run BTC paper
scan** manually from the Actions tab. The workflow clones/pulls this private
repository, installs runtime dependencies in `.venv`, and runs one public-data
paper scan. It never submits broker orders. Use a newly rotated SSH key in
`EC2_SSH_KEY`; never reuse a private key shared in chat.

Public REST testing does not need an API key or IP allowlisting. The included
paper runner deliberately constructs a public-only broker and cannot send
orders. The private WebSocket and private account/order methods are not used
by the paper runner.

## Credentials

Do not commit API keys, API secrets, or account data. If private endpoints are
added later, provide credentials via environment variables:

```bash
export DELTA_API_KEY="..."
export DELTA_API_SECRET="..."
```

Treat any credentials previously committed to another repository as
compromised: revoke/rotate them before use.
