#!/usr/bin/env python3
"""Mafutani mining telemetry panel. Stdlib only.

The readable half of the immersive mining rig (scripts/mine_term.sh):
polls /api/node/cluster/status from the edge and renders a live panel --
hashrate, shares, members, the machine reward ladder, and the honest
policy line. Designed to sit in a tmux pane next to unimatrix's katakana
rain, so the show is real: every number on screen is server-verified.

Usage:
    python3 scripts/mine_panel.py [EDGE_URL]     # default http://127.0.0.1:8000
"""

import json
import os
import sys
import time
import urllib.request


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "mafutani/1.1"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def render(st, width=68):
    lines = []
    bar = "=" * width
    lines.append(bar)
    lines.append(" MAFUTANI PiNET CLUSTER — live mining telemetry")
    lines.append(bar)
    job = st.get("job") or {}
    lines.append(" job: {}  {}".format(
        job.get("job_id", "—")[:24],
        st.get("share_target_note") or "no job published"))
    lines.append(" members: {members} ({sbc} sbc, {online} online)  "
                 "mining: {run}".format(
                     members=st.get("members"),
                     sbc=st.get("sbc_members"),
                     online=st.get("members_online"),
                     run="ON" if st.get("running") else "OFF"))
    lines.append("-" * width)
    lines.append(" {:<22} {:>10} {:>10} {:>12}".format(
        "member", "class", "weight", "shares"))
    credit = st.get("credit") or {}
    rows = credit.get("members") or []
    for m in rows[:8]:
        lines.append(" {:<22} {:>10} {:>10} {:>12}".format(
            str(m.get("member_id"))[:22],
            str((m.get("member") or {}).get("device_class", "?"))[:10],
            (m.get("member") or {}).get("weight", "?"),
            m.get("n", 0)))
    if not rows:
        lines.append("   (no shares yet — the rain is patient)")
    lines.append("-" * width)
    lines.append(" machine reward ladder (capture-credit weight):")
    for r in (st.get("reward_matrix") or {}).get("ladder") or []:
        lines.append("   {:<38} {:>6}  {}".format(
            r["machine"][:38], r["weight"], r["tier"]))
    lines.append("-" * width)
    lines.append(" honest line: experimental/unaudited chain. Weights are")
    lines.append(" incentive policy, not consensus security. MFT has no")
    lines.append(" guaranteed value; mine for the network, not the promise.")
    return "\n".join(lines)


def main():
    base = (sys.argv[1] if len(sys.argv) > 1 else
            os.environ.get("MAFUTANI_CLUSTER_URL", "http://127.0.0.1:8000")
            ).rstrip("/")
    url = base + "/api/node/cluster/status"
    first = True
    while True:
        try:
            st = fetch(url)
            out = render(st)
            if not first:
                sys.stdout.write("\x1b[2J\x1b[H")
            sys.stdout.write(out + "\n")
            sys.stdout.flush()
        except Exception:
            pass
        first = False
        time.sleep(2.0)


if __name__ == "__main__":
    main()
