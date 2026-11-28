#!/usr/bin/env bash
# Mafutani PiNet Cluster — one-command Pi onboarding (own Tailscale or HTTPS).
#
# Onboard ANY Raspberry Pi (Zero/5/SBC) into a Mafutani PiNet cluster:
#
#   curl -fsSL <EDGE_URL>/cluster_onboard.sh | sudo bash -s -- \
#       <EDGE_URL> <INVITE_TOKEN> [cluster_name] [duty_cycle]
#
# or, from this repository:
#
#   sudo bash scripts/cluster_onboard.sh \
#       https://edge.tailxxxx.ts.net <INVITE_TOKEN>
#
# What it does:
#   1. downloads the stdlib-only micro-block worker (no pip, no git, no
#      Docker — the Pi Zero needs none of it);
#   2. redeems the one-time invite for a PER-MEMBER bearer token (the
#      shared cluster secret never leaves the operator's edge);
#   3. installs and starts a systemd unit with duty-cycle (<=80%) and
#      thermal caps;
#   4. the worker attests the device (device-tree / cpuinfo / arch), so
#      the cluster classifies it SBC and applies SBC-first reward weight.
#
# Transport: use YOUR OWN Tailscale — point EDGE_URL at the operator's
# edge over any reachable path (same tailnet, shared node, or public
# HTTPS/Funnel). See docs/EDGE_PI5_PIZERO_RUNBOOK.md.

set -euo pipefail

EDGE_URL="${1:-}"
INVITE="${2:-}"
CLUSTER_ID="${3:-}"
DUTY="${4:-0.8}"
WORKER_SRC="${MAFUTANI_WORKER_SRC:-https://raw.githubusercontent.com/WilliamMajanja/Mafutani/main/edge/microblock/worker.py}"
INSTALL_DIR="${MAFUTANI_WORKER_DIR:-/opt/mafutani-worker}"

if [ -z "$EDGE_URL" ] || [ -z "$INVITE" ]; then
  echo "usage: $0 <EDGE_URL> <INVITE_TOKEN> [cluster_name] [duty_cycle]" >&2
  echo "  e.g. $0 https://edge.tailxxxx.ts.net mft_invite_... pi-cluster-a 0.8" >&2
  exit 1
fi

echo "== Mafutani PiNet Cluster onboarding =="
echo "   edge:   $EDGE_URL"
echo "   worker: $INSTALL_DIR"

# 1. Fetch the worker (stdlib-only; no build tools needed).
mkdir -p "$INSTALL_DIR"
if command -v curl >/dev/null 2>&1; then
  curl -fsSL "$WORKER_SRC" -o "$INSTALL_DIR/worker.py"
elif command -v wget >/dev/null 2>&1; then
  wget -q "$WORKER_SRC" -O "$INSTALL_DIR/worker.py"
else
  echo "need curl or wget" >&2; exit 1
fi
python3 -m py_compile "$INSTALL_DIR/worker.py"

# 2. Environment for the worker.
ENV_FILE="/etc/default/mafutani-microblock"
cat > "$ENV_FILE" <<EOF
MAFUTANI_MICROBLOCK_ENABLED=1
MAFUTANI_CLUSTER_URL=$EDGE_URL
MAFUTANI_CLUSTER_INVITE=$INVITE
MAFUTANI_CLUSTER_ID=$CLUSTER_ID
MAFUTANI_MICROBLOCK_DUTY=$DUTY
MAFUTANI_MICROBLOCK_MAX_TEMP_C=75
MAFUTANI_MICROBLOCK_MEMBER_ID_FILE=$INSTALL_DIR/member_id.json
MAFUTANI_MICROBLOCK_MEMBER_TOKEN_FILE=$INSTALL_DIR/member_token
EOF
chmod 600 "$ENV_FILE"

# 3. systemd unit (lightweight: stdlib Python, capped memory/CPU).
UNIT="/etc/systemd/system/mafutani-microblock.service"
cat > "$UNIT" <<EOF
[Unit]
Description=Mafutani PiNet Cluster micro-block worker
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR
ExecStart=/usr/bin/python3 $INSTALL_DIR/worker.py
EnvironmentFile=$ENV_FILE
Restart=on-failure
RestartSec=15
MemoryMax=256M
CPUQuota=${DUTY_PCT:-80}%

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now mafutani-microblock

sleep 4
echo
echo "== status =="
systemctl --no-pager --lines=8 status mafutani-microblock || true
echo
echo "Done. The worker redeems the invite once and stores its per-member"
echo "token at $INSTALL_DIR/member_token (root-only). Watch it:"
echo "  journalctl -u mafutani-microblock -f"
echo "On the edge: OpenTerminal -> 'cluster status' shows this device"
echo "with its SBC-first capture-credit weight."
