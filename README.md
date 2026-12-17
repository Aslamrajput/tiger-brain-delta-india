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

No win-rate percentage is guaranteed. A 98% reported win rate can be
misleading if wins are tiny and losses are large. Production promotion requires
at least 100 out-of-sample trades, profit factor >= 1.20, positive expectancy,
and maximum drawdown <= 20%.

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

# Chronological BTC spot backtest and walk-forward report
python -m delta_algo.backtest --days 60
```

## Deploy on AWS (EC2)

The paper trader runs as a systemd service on one small EC2 instance. It needs
outbound HTTPS to `api.india.delta.exchange` only, so the only inbound rule
is SSH from your IP and the instance holds no Delta credentials.

Cost with defaults (`t3.micro`, 20 GB gp3, `ap-south-1`): roughly USD 9/month
on-demand, and free-tier eligible for the first 12 months on a new account.

1. Provision the host (needs AWS CLI v2 and configured credentials):

   ```bash
   bash deploy/provision_ec2.sh
   ```

   This creates the `tiger-brain-paper` key pair in `~/.ssh`, a security group
   allowing SSH only from your public IP (override with `SSH_CIDR`), and an
   Ubuntu 24.04 instance. It prints the public IP
   and the next steps. Override with `AWS_REGION`, `INSTANCE_TYPE`, `NAME`,
   `VOLUME_GB`, or `VPC_ID` if needed.

2. Add repository secrets in GitHub: `EC2_HOST` (the printed IP), `EC2_USER`
   (`ubuntu`), `EC2_SSH_KEY` (contents of `~/.ssh/tiger-brain-paper.pem`).

3. Actions -> **Deploy and run BTC paper scan** -> Run workflow -> mode
   `service`. This clones/pulls `main` into `~/tiger-brain-delta-india`,
   installs `requirements.txt` into `.venv`, writes the systemd unit, and
   starts the continuous scanner.

The workflow's other modes: `once` for a single scan, `stop` to stop trading,
`backtest` for a 60-day BTC chronological spot report, and `logs` for the last
120 service log lines. The service restarts on reboot
and on crash, and paper state persists in `data/paper_state.json` on the host.

Run `bash deploy/install_service.sh` directly on the host for the same install
without GitHub Actions (clone the private repo first with a read-only token).
Use a newly rotated SSH key for `EC2_SSH_KEY`; never reuse a private key shared
in chat. To stop all billing, terminate the instance.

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
