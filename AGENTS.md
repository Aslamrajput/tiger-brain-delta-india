# AGENTS.md

BTC-only paper trader for Delta Exchange India. It reads public BTC candles and
option mark prices and records simulated trades; it never places or cancels
orders and holds no exchange credentials.

## Local checks

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m delta_algo.paper_runner --once   # one public-data scan
```

## Deploy to AWS (paper trading)

Target: one EC2 host running `tiger-brain-paper.service`, which loops every
`POLL_INTERVAL_SECONDS` (default 60) and restarts on crash and reboot.

### Fresh account / no host yet

```bash
bash deploy/provision_ec2.sh    # needs AWS CLI v2 + credentials
```

It creates the `tiger-brain-paper` key pair in `~/.ssh`, a security group with
no inbound rules, and an Ubuntu 24.04 `t3.micro` in `ap-south-1`, then prints
the public IP and the next steps. Overrides: `AWS_REGION`, `INSTANCE_TYPE`,
`NAME`, `VOLUME_GB`, `VPC_ID`, `KEY_PATH`.

### Host already exists

```bash
ssh -i ~/.ssh/<key>.pem <user>@<host>     # Amazon Linux: ec2-user, Ubuntu: ubuntu
```

Install Python if missing: Amazon Linux `sudo dnf install -y python3.12
python3.12-pip`; Ubuntu `sudo apt-get install -y python3-venv git`.

Then clone the private repo with a read-only token and run the installer:

```bash
git clone "https://x-access-token:$GITHUB_TOKEN@github.com/Aslamrajput/tiger-brain-delta-india.git" \
  ~/tiger-brain-delta-india
cd ~/tiger-brain-delta-india && bash deploy/install_service.sh
```

The installer creates `.venv` with the best available Python (3.12 > 3.11 > 3),
installs `requirements.txt`, writes `/etc/systemd/system/tiger-brain-paper.service`,
enables it, restarts it, and prints status plus the last log lines.

### GitHub Actions path

Workflow **Deploy and run BTC paper scan** (`workflow_dispatch`) takes
`mode`: `service` (install/update + restart), `once` (single scan), `stop`,
`logs` (last 120 lines). It needs repository secrets `EC2_HOST`, `EC2_USER`,
`EC2_SSH_KEY`, SSHes in, pulls `main` into `~/tiger-brain-delta-india`, and
applies the mode. Use it for redeploys after merging to `main`.

## Operations

- Paper state: `~/tiger-brain-delta-india/data/paper_state.json` (gitignored, survives deploys)
- Live logs: `journalctl -u tiger-brain-paper -f`
- Status: `systemctl status tiger-brain-paper`
- Stop: `sudo systemctl stop tiger-brain-paper` (or workflow `mode=stop`)
- Redeploy: merge to `main`, then run the workflow with `mode=service`
- Billing stops when the instance is terminated

## Gotchas

- Amazon Linux 2023 defaults to Python 3.9; install `python3.12` so pandas and
  numpy resolve to prebuilt wheels on a 1 GB instance.
- The deploy script refuses to pull over local edits on the host; fix with
  `git -C ~/tiger-brain-delta-india checkout -- .`.
- The security group needs inbound 22 only for operator SSH; the trader needs
  outbound HTTPS to `api.india.delta.exchange` and nothing else.
- Never commit keys or tokens. `*.pem` is gitignored; keep it that way.
- `PAPER_STATE_PATH` and `POLL_INTERVAL_SECONDS` are the only runtime knobs.
