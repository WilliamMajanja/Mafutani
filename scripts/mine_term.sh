#!/usr/bin/env bash
# Mafutani immersive mining rig: katakana Matrix rain + live telemetry.
#
# Requires: tmux, and the stdlib-only `unimatrix` script (GPL-3, by
# will8211) installed on PATH. On the edge Pi:
#
#   sudo apt install -y tmux
#   sudo curl -fsSL https://raw.githubusercontent.com/will8211/unimatrix/master/unimatrix.py \
#        -o /usr/local/bin/unimatrix && sudo chmod +x /usr/local/bin/unimatrix
#   bash scripts/mine_term.sh
#
# Layout (tmux session "mafutani-mine"):
#   left  : unimatrix -l k  (Japanese katakana rain, the immersive half)
#   right : scripts/mine_panel.py (server-verified hashrate/shares/ladder)
#
# The rain is decoration; the right pane is truth: every number is what
# the edge node verified. Nothing here promises value -- CommCoin/MFT is
# experimental and unaudited.

set -euo pipefail

SESSION="mafutani-mine"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EDGE_URL="${MAFUTANI_CLUSTER_URL:-http://127.0.0.1:8000}"

command -v tmux >/dev/null || { echo "tmux required: sudo apt install tmux" >&2; exit 1; }
command -v unimatrix >/dev/null || { echo "unimatrix required (see header)" >&2; exit 1; }

# Reuse the session if it exists; attach rather than stack duplicates.
if tmux has-session -t "$SESSION" 2>/dev/null; then
  tmux attach-session -t "$SESSION"
  exit 0
fi

tmux new-session -d -s "$SESSION" -x 220 -y 56
tmux split-window -h -l 88 -t "$SESSION"
tmux send-keys -t "$SESSION:0.0" "unimatrix -l k -f 65 -s 95" Enter
tmux send-keys -t "$SESSION:0.1" \
  "python3 $REPO_DIR/scripts/mine_panel.py $EDGE_URL" Enter
tmux select-pane -t "$SESSION:0.0"
tmux attach-session -t "$SESSION"
