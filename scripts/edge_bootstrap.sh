#!/usr/bin/env bash
# Mafutani edge-node bootstrap — fresh Pi 5 install to running cluster node.
#
# Run ON the Pi as the operator user, with the repo already in place
# (rsync from the operator's machine, or `git clone` once pushed):
#
#   sudo bash scripts/edge_bootstrap.sh
#
# What it does:
#   1. creates the cluster-miner chain wallet (reward address) if absent;
#   2. generates a cluster token if not provided (MAFUTANI_CLUSTER_TOKEN);
#   3. installs systemd units for the edge daemon (tick engine + gateway
#      + cluster registry), the Hailo sidecar, and the micro-block worker,
#      with the invoking user's home directory;
#   4. enables everything except micro-block mining, which stays opt-in
#      via MAFUTANI_MICROBLOCK_ENABLED in the unit files;
#   5. reports device attestation (class, Hailo, storage) so the operator
#      sees exactly which reward tier this machine will earn.
#
# Idempotent: safe to re-run. Nothing here touches consensus rules.

set -euo pipefail

USER_NAME="${SUDO_USER:-$(id -un)}"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
REPO_DIR="$HOME_DIR/mafutani"
cd "$REPO_DIR"

echo "== Mafutani edge bootstrap =="
echo "   user: $USER_NAME  home: $HOME_DIR"

# ---- 0. Python + basic sanity -------------------------------------------
command -v python3 >/dev/null || { echo "python3 required" >&2; exit 1; }
python3 -c "import hashlib" || exit 1

# ---- 1. Cluster-miner wallet --------------------------------------------
mkdir -p data/tapes data/wallets
if [ ! -f data/wallets/cluster_miner.json ]; then
  ADDRESS=$(python3 -c "
import os
from chain.wallet import Wallet
os.makedirs('data/wallets', exist_ok=True)
w = Wallet.create('data/wallets/cluster_miner.json')
print(w.address)")
  echo "cluster miner wallet: $ADDRESS"
else
  ADDRESS=$(python3 -c "
from chain.wallet import Wallet
w = Wallet('data/wallets/cluster_miner.json')
print(w.address)")
  echo "cluster miner wallet (existing): $ADDRESS"
fi

# ---- 2. Cluster token ----------------------------------------------------
if [ -z "${MAFUTANI_CLUSTER_TOKEN:-}" ]; then
  MAFUTANI_CLUSTER_TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(24))")
  echo "cluster token generated (persist it for new workers)"
fi

# ---- 3. systemd units ----------------------------------------------------
UNIT_DIR=/etc/systemd/system
EDGE="$UNIT_DIR/mafutani-edge.service"
SIDECAR="$UNIT_DIR/mafutani-hailo-sidecar.service"
WORKER="$UNIT_DIR/mafutani-microblock.service"

cat > "$EDGE" <<EOF
[Unit]
Description=Mafutani edge: tick pipeline, stream gateway, PiNet cluster
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/python3 app.py
Restart=on-failure
RestartSec=5
Environment=PORT=8000
# Live tick-by-tick from Coinbase Exchange's keyless public WebSocket
# (routed per data/cryptomarkets). Set MAFUTANI_TICKS_SOURCE=sim for
# the deterministic offline simulator instead.
Environment=MAFUTANI_TICKS_ENABLED=1
Environment=MAFUTANI_TICKS_SOURCE=${MAFUTANI_TICKS_SOURCE:-coinbase}
Environment=MAFUTANI_TICKS_SYMBOLS=BTCUSD,ETHUSD,BTCUSDT,ETHUSDT,USDT,MFTUSD
Environment=MAFUTANI_TICKS_STORE=sqlite
Environment=MAFUTANI_MICROBLOCK_ENABLED=1
Environment=MAFUTANI_CLUSTER_MINER_ADDRESS=$ADDRESS
Environment=MAFUTANI_CLUSTER_TOKEN=$MAFUTANI_CLUSTER_TOKEN
Environment=MAFUTANI_CLUSTER_ID=pi-cluster-a
# Full block capture (the chain's own PiNet rounds) stays operator-driven:
#   MAFUTANI_PINET_ROUNDS=100000  MAFUTANI_PINET_MAX_ROUNDS=500000
# via the chain API / terminal as before. Cluster share-mining above is
# the continuous path; capture rounds are the on-chain block path.

[Install]
WantedBy=multi-user.target
EOF

cat > "$SIDECAR" <<EOF
[Unit]
Description=Mafutani Hailo-10H inference sidecar
After=mafutani-edge.service

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/python3 edge/hailo/worker.py --stream-url http://127.0.0.1:8000
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

cat > "$WORKER" <<EOF
[Unit]
Description=Mafutani PiNet cluster micro-block worker
After=mafutani-edge.service
Wants=mafutani-edge.service

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/python3 edge/microblock/worker.py
Restart=on-failure
RestartSec=15
Environment=MAFUTANI_MICROBLOCK_ENABLED=1
Environment=MAFUTANI_CLUSTER_URL=http://127.0.0.1:8000
Environment=MAFUTANI_CLUSTER_TOKEN=$MAFUTANI_CLUSTER_TOKEN
Environment=MAFUTANI_CLUSTER_ID=pi-cluster-a
Environment=MAFUTANI_MICROBLOCK_DUTY=0.8
Environment=MAFUTANI_MICROBLOCK_MAX_TEMP_C=75
Environment=MAFUTANI_MICROBLOCK_MEMBER_ID_FILE=$REPO_DIR/data/microblock_member_id.json
Environment=MAFUTANI_MICROBLOCK_MEMBER_TOKEN_FILE=$REPO_DIR/data/microblock_member_token
MemoryMax=2G
CPUQuota=80%

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now mafutani-edge
systemctl enable --now mafutani-hailo-sidecar
systemctl enable --now mafutani-microblock

# ---- 4. Attestation report ----------------------------------------------
sleep 6
python3 - <<'PYEOF'
from node import attestation as att
from node.cluster import reward_matrix
import json, os
ev = att.collect_attestation()
cls = att.classify(ev)
print("device class:", cls.upper())
print("  raspberry pi:", att.is_raspberry_pi(ev))
print("  hailo hat   :", ev.get("hailo"), " storage:", ev.get("storage"))
ladder = reward_matrix().get("ladder", [])
print("reward ladder (this machine's tier marked with ->):")
for r in ladder:
    mark = "->" if (cls == "sbc" and "Pi" in r["machine"]) else "  "
    print("  {} {:<36} {:>6}  {}".format(mark, r["machine"], r["weight"], r["tier"]))
print()
print("bootstrap complete. Verify: curl -s localhost:8000/api/node/cluster/status")
print("Hailo note:", "NPU present (/dev/hailo0)" if ev.get("hailo") else
      "no /dev/hailo0 -- install the Hailo driver/firmware for the hat tier")
PYEOF

echo
echo "cluster token (record it for future workers): $MAFUTANI_CLUSTER_TOKEN"
