#!/usr/bin/env python3
"""Fetch a few ticks/quotes from a provider and print JSON."""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ticks.providers.registry import default_registry


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default=os.environ.get("MAFUTANI_TICKS_SOURCE", "biquote"))
    ap.add_argument("--symbols", default="BTCUSD")
    ap.add_argument("--n", type=int, default=5)
    args = ap.parse_args()
    reg = default_registry()
    if args.provider not in reg:
        print("unknown provider", args.provider); return 2
    p = reg[args.provider]
    syms = [s.strip() for s in args.symbols.split(",") if s.strip()]
    out = []
    for s in syms:
        for _ in range(args.n):
            b = p.fetch_book(s)
            out.append({"symbol": s, "book": b})
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())