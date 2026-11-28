# Zero-dependency venue adapters

Mafutani routes live orders through plain adapters. None of them require an SDK
or a vendor library; each is `fetch` or stdlib HTTP.

## Contract

```ts
type VenueAdapter = {
  id: string;
  label: string;
  configured: boolean;
  supports(symbol: string): boolean;
  submit(order): Promise<VenueOrder>;
  health?(): Promise<{ ok: boolean; detail?: string }>;
  account?(): Promise<VenueAccount>;
  positions?(): Promise<VenuePosition[]>;
};
```

The order ticket, risk engine, audit log and journal do not know which adapter
executed an order. Adding a venue means adding one module and one registry entry.

## Current adapters

| Adapter | Dependency | Covers | Configured by |
| --- | --- | --- | --- |
| Alpaca | `fetch` REST | US equities, crypto | `ALPACA_API_KEY`, `ALPACA_API_SECRET` |
| **NautilusTrader worker** | open-source execution engine, edge-node worker over HTTPS | FX, crypto, equities, futures; streaming | `NAUTILUS_BRIDGE_URL`, `NAUTILUS_BRIDGE_TOKEN` |
| MT5 bridge (**deprecated**) | stdlib HTTP + MQL5 EA | FX, metals, energy, commodities, indices (legacy only) | `MT5_BRIDGE_URL`, `MT5_BRIDGE_TOKEN` |
| Paper | Postgres only | validation/fills/positions | local `TRADING_MODE=paper` |

Live routing order: **Alpaca → NautilusTrader → MT5 (deprecated)**. Admin →
**Venue adapters** shows the registry and which adapter would receive a
given symbol. `/api/venues?symbol=AAPL` returns the route.

## NautilusTrader worker (the supported live path)

The worker runs headless on the edge node (`services/nautilus/server.py`,
Pi 5 / ARM64), owns the NautilusTrader runtime, and enforces paper/live
separation itself (`NAUTILUS_TRADING_MODE=paper` by default; live requires
`LIVE_TRADING_ENABLED=1`, a configured venue, and the bridge token).

```bash
python3 -m venv .venv-nautilus && . .venv-nautilus/bin/pip install -r services/nautilus/requirements.txt
NAUTILUS_TRADING_MODE=paper NAUTILUS_BRIDGE_TOKEN=<TOKEN> \
  .venv-nautilus/bin/python services/nautilus/server.py --port 8041
```

```bash
netlify env:set NAUTILUS_BRIDGE_URL 'https://edge.mafutani.org:8041' --context production --force
netlify env:set NAUTILUS_BRIDGE_TOKEN '<TOKEN>' --context production --force
```

Acceptance is not a fill: the worker reports `accepted` for orders it has
received but not confirmed filled; the adapter surfaces `status: "open"` with
`raw.filled = false` until a fill is reported. A 504 means the order may or
may not have executed — reconcile by order id before retrying. The Python
side (`brokers/nautilus.py`) enforces the same gates in-process.

## MT5 setup (deprecated, legacy operators only)

MT5 needs a Windows host; it cannot run inside Netlify. **New deployments
use the NautilusTrader worker above.** The bridge remains reachable only
when `MT5_BRIDGE_URL` is still configured (Netlify) or
`MAFUTANI_ALLOW_DEPRECATED_MT5=1` is set (Python).

1. Install MetaTrader 5 and log in to the broker account.
2. On that host:
   ```bash
   python services/mt5/bridge_server.py --port 8031 --token <TOKEN>
   ```
3. Compile `services/mt5/MafutaniBridge.mq5` in MetaEditor and attach it to a
   chart. Add `http://127.0.0.1:8031` to Tools → Options → Expert Advisors →
   Allow WebRequest. Start with `AllowTrading = false` and verify reads.
4. Expose the bridge over HTTPS (Cloudflare named tunnel, Tailscale Funnel, or a
   reverse proxy with TLS). Do not expose plaintext HTTP to the internet.
5. Set:
   ```bash
   netlify env:set MT5_BRIDGE_URL 'https://bridge.example.com' --context production --force
   netlify env:set MT5_BRIDGE_TOKEN '<TOKEN>' --context production --force
   netlify deploy --prod --no-build
   ```

`retcode 10009` is acceptance, not a fill. The adapter reports `open` until the
EA reports a fill. A 504 means the order may or may not have executed; reconcile
by ticket before retrying.
