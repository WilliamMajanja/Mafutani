"""Pluggable tick feed sources. Stdlib only.

A source is anything with `next_batch(max_ticks) -> [tick dicts]` and
`status() -> dict`. The engine (`ticks/engine.py`) owns the loop; sources
own only *how the next ticks are obtained*:

  * SimSource       -- deterministic simulator (offline, zero keys)
  * ReplaySource    -- JSONL tape replay with preserved pacing
  * WebSocketSource -- direct exchange WebSocket (stdlib client)
  * HttpPollSource  -- REST top-of-book polling, normalized into ticks

WebSocketSource ships with a Kraken public-feed mapping as the reference
implementation (no key required); operators can supply their own mapping
function for Databento/Polygon/Finnhub-shaped feeds by subclassing or by
passing `parser` -- a callable `(payload) -> [tick dicts]` -- plus
`subscribe_messages`, which are sent after connect. Exchange adapters
belong behind this seam, never in the hub.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request

from .replay import TickReplay, load_jsonl
from .schema import normalize, now_ns
from .sim import TickSimulator

DEFAULT_BATCH = 256
# Wall-clock budget for one source read cycle. Batching must not turn
# into latency: ticks are published within ~this window of ingest.
BATCH_WINDOW_S = 0.1
# Liveness watchdog: a venue socket can stay TCP-"connected" while going
# silent (subscription dropped server-side, missed pong, half-open link).
# If no tick arrives for this long, force a reconnect + resubscribe rather
# than reporting LIVE forever on a frozen feed.
STALL_S = 30.0


class SimSource:
    """Deterministic simulator as a source."""

    name = "sim"

    def __init__(self, seed, symbols, interval_ns=None, start_price=100.0):
        self._sim = TickSimulator(seed, symbols,
                                  interval_ns=interval_ns
                                  or TickSimulator.DEFAULT_INTERVAL_NS,
                                  start_price=start_price)
        self.started_at = time.time()
        self.emitted = 0

    def next_batch(self, max_ticks=DEFAULT_BATCH):
        out = []
        while len(out) < max_ticks:
            batch = self._sim.next_batch()
            if not batch:
                break
            for raw in batch:
                try:
                    out.append(normalize(raw, venue="sim"))
                    self.emitted += 1
                except Exception:
                    continue
            # The simulator emits one batch per interval; yield control
            # rather than spinning the whole loop in one call.
            break
        return out

    def status(self):
        return {"source": self.name, "emitted": self.emitted,
                "uptime_s": int(time.time() - self.started_at)}


class ReplaySource:
    """JSONL tape replay with preserved pacing."""

    name = "replay"

    def __init__(self, path, realtime=False, anchor_ns=None):
        self.path = str(path)
        self._replay = TickReplay(load_jsonl(self.path), realtime=realtime,
                                  anchor_ns=anchor_ns)
        self.started_at = time.time()

    @property
    def finished(self):
        return self._replay.finished

    def next_batch(self, max_ticks=DEFAULT_BATCH):
        return self._replay.next_batch(max_ticks=max_ticks)

    def status(self):
        st = self._replay.status()
        st["source"] = self.name
        st["path"] = self.path
        return st


class WebSocketSource:
    """Direct exchange WebSocket feed.

    Reconnects with exponential backoff (capped) and re-sends the
    subscribe messages on every reconnect, because a resubscribed socket
    is the only correct state after a drop. Sequence numbers, when the
    venue provides them, pass through untouched for gap detection.
    """

    name = "websocket"

    def __init__(self, url, parser, subscribe_messages=(), backoff_base=1.0,
                 backoff_cap=30.0, headers=None, verify_tls=True):
        self.url = str(url)
        self.parser = parser
        self.subscribe_messages = list(subscribe_messages or ())
        self.backoff_base = float(backoff_base)
        self.backoff_cap = float(backoff_cap)
        self.headers = dict(headers or {})
        self.verify_tls = bool(verify_tls)
        self._lock = threading.Lock()
        self._ws = None
        self.reconnects = 0
        self.dropped_ticks = 0
        self._last_data = time.monotonic()
        self.stalls = 0

    def _connect(self):
        from .wsproto import WebSocketClient, WSProtocolError
        ws = WebSocketClient(self.url, timeout=10.0, headers=self.headers,
                             verify_tls=self.verify_tls)
        ws.connect()
        for msg in self.subscribe_messages:
            ws.send(json.dumps(msg))
        self._ws = ws
        self._last_data = time.monotonic()

    def next_batch(self, max_ticks=DEFAULT_BATCH):
        from .wsproto import WSClosed, WSProtocolError
        out = []
        backoff = self.backoff_base
        with self._lock:
            if self._ws is None:
                try:
                    self._connect()
                except Exception:
                    self._ws = None
                    time.sleep(min(backoff, self.backoff_cap))
                    return out
            # Liveness watchdog: a TCP-connected but silent socket is a
            # frozen feed. Force a reconnect + resubscribe after STALL_S
            # without data, so the stream self-heals instead of reporting
            # LIVE forever on stale ticks.
            elif time.monotonic() - self._last_data > STALL_S:
                try:
                    self._ws.close()
                except Exception:
                    pass
                self._ws = None
                self.stalls += 1
                self.reconnects += 1
                try:
                    self._connect()
                except Exception:
                    self._ws = None
                    time.sleep(min(backoff, self.backoff_cap))
                    return out
            ws = self._ws
        # Latency budget: collect for at most BATCH_WINDOW_S before
        # returning, even when far from max_ticks. Without this, a
        # 14 t/s feed fills a 256-tick batch in ~18s and every tick is
        # published seconds stale -- the whole stream feels slow.
        deadline = time.monotonic() + BATCH_WINDOW_S
        while len(out) < max_ticks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                opcode, payload = ws.recv(timeout=min(1.0, remaining))
            except (WSClosed, WSProtocolError, OSError):
                with self._lock:
                    if self._ws is ws:
                        self._ws = None
                        self.reconnects += 1
                    else:
                        ws = self._ws
                if self._ws is None:
                    return out
                continue
            if opcode is None:
                break
            try:
                parsed = self.parser(payload)
            except Exception:
                self.dropped_ticks += 1
                continue
            for raw in parsed or []:
                try:
                    out.append(normalize(raw, venue=raw.get("venue")
                                         or self.name))
                    self._last_data = time.monotonic()
                except Exception:
                    self.dropped_ticks += 1
        return out

    def close(self):
        with self._lock:
            if self._ws is not None:
                try:
                    self._ws.close()
                except Exception:
                    pass
                self._ws = None

    def status(self):
        return {"source": self.name, "url": self.url,
                "reconnects": self.reconnects,
                "stalls": self.stalls,
                "last_data_age_s": round(time.monotonic() - self._last_data, 1),
                "dropped_ticks": self.dropped_ticks,
                "connected": self._ws is not None}


def kraken_parser(payload):
    """Reference parser: Kraken public `ticker` channel messages.

    Accepts the raw WS payload; yields ticks for each pair in a
    `ticker`-type update. The outer message shape is
    `[channel_id, data, channel_name]` where data is a pair dict (or, for
    some channels, a list of pair dicts). Pair names like XBT/USD become
    BTCUSD; the venue's own pair name is kept otherwise (normalization
    only uppercases).
    """
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    if not isinstance(msg, list) or len(msg) < 3:
        return []
    chname = msg[2]
    if chname != "ticker":
        return []
    data = msg[1]
    items = data if isinstance(data, list) else [data]
    ticks = []
    for item in items:
        if not isinstance(item, dict):
            continue
        pair = item.get("pair") or ""
        bid = item.get("b") or []
        ask = item.get("a") or []
        last = item.get("c") or []
        v = item.get("v") or []
        ticks.append({
            "symbol": str(pair).replace("/", "").replace("XBT", "BTC"),
            "venue": "kraken",
            "bid": float(bid[0]) if isinstance(bid, list) and bid else 0.0,
            "ask": float(ask[0]) if isinstance(ask, list) and ask else 0.0,
            "last": float(last[0]) if isinstance(last, list) and last
            else 0.0,
            "volume": float(v[1]) if isinstance(v, list) and len(v) > 1
            else 0.0,
            "sequence": item.get("seq"),
            "exchange_ts_ns": now_ns(),
            "ingest_ts_ns": now_ns(),
        })
    return ticks


def coinbase_parser(payload):
    """Parser for the Coinbase Exchange public `ticker` + `matches`
    channels.

    The ticker channel pushes a message on every trade AND on top-of-book
    changes, so each message is a genuine tick-by-tick update: sequence
    numbers are preserved for gap detection, and best_bid/best_ask give
    a two-sided book. The matches channel adds one trade-print message
    per execution (with side and size), roughly doubling the tick flow.
    Pair names like BTC-USD map back to BTCUSD.
    """
    try:
        msg = json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return []
    if not isinstance(msg, dict):
        return []
    mtype = msg.get("type")
    if mtype == "ticker":
        product = str(msg.get("product_id") or "")
        return [{
            "symbol": product.replace("-", ""),
            "venue": "coinbase",
            "bid": float(msg.get("best_bid") or 0),
            "ask": float(msg.get("best_ask") or 0),
            "last": float(msg.get("price") or 0),
            "volume": float(msg.get("last_size") or 0),
            "sequence": msg.get("sequence"),
            "exchange_ts_ns": now_ns(),
            "ingest_ts_ns": now_ns(),
        }]
    if mtype in ("match", "last_match"):
        # Trade print: price and size only (no resting book). Carries the
        # taker side; bid/ask are set to the trade price so downstream
        # consumers of the common tick shape keep working.
        product = str(msg.get("product_id") or "")
        try:
            px = float(msg.get("price") or 0)
            sz = float(msg.get("size") or 0)
        except (TypeError, ValueError):
            return []
        return [{
            "symbol": product.replace("-", ""),
            "venue": "coinbase",
            "bid": px,
            "ask": px,
            "last": px,
            "volume": sz,
            "side": str(msg.get("side") or ""),
            "sequence": msg.get("sequence"),
            "exchange_ts_ns": now_ns(),
            "ingest_ts_ns": now_ns(),
        }]
    return []


def coinbase_pairs_for(symbols):
    """Mafutani symbols -> Coinbase product ids, reusing the routing in
    data/cryptomarkets (which owns symbol->venue-pair agreement)."""
    pairs = []
    try:
        from data import cryptomarkets as _cm
    except ImportError:  # pragma: no cover - alternate sys.path
        import cryptomarkets as _cm
    for sym in (symbols or []):
        try:
            route = _cm.route_for(sym)
        except Exception:
            route = None
        if route and str(route[0]).lower() == "coinbase":
            pairs.append(route[1])
    return pairs


def coinbase_source(symbols, url="wss://ws-feed.exchange.coinbase.com"):
    """Live tick-by-tick Coinbase Exchange feed for the routed symbols.
    Zero API keys: the public ticker channel requires none."""
    pairs = coinbase_pairs_for(symbols)
    if not pairs:
        raise ValueError("no symbols routed to coinbase in {}".format(
            symbols))
    return WebSocketSource(
        url,
        coinbase_parser,
        subscribe_messages=[{
            "type": "subscribe",
            "product_ids": list(pairs),
            "channels": ["ticker", "matches"],
        }])


def kraken_source(pairs, url="wss://ws.kraken.com"):
    """A ready-to-run WebSocketSource for Kraken's public ticker feed."""
    return WebSocketSource(
        url,
        kraken_parser,
        subscribe_messages=[{
            "event": "subscribe",
            "pair": list(pairs),
            "subscription": {"name": "ticker"},
        }])


def kraken_pairs_for(symbols):
    """Map Mafutani symbols to Kraken pair names, reusing the venue
    routing already in data/cryptomarkets (which owns symbol->venue-pair
    mapping). Symbols without a Kraken route are skipped, never guessed:
    a guessed pair name silently subscribes to nothing."""
    pairs = []
    try:
        from data import cryptomarkets as _cm
    except ImportError:  # pragma: no cover - alternate sys.path
        import cryptomarkets as _cm
    for sym in (symbols or []):
        try:
            route = _cm.route_for(sym)
        except Exception:
            route = None
        if route and str(route[0]).lower() == "kraken":
            pairs.append(route[1])
    return pairs


def build_kraken_source(symbols, url=None):
    """Live tick-by-tick Kraken public feed for the routed symbol set.
    Zero API keys: ticker updates stream for every pair we subscribe to."""
    pairs = kraken_pairs_for(symbols)
    if not pairs:
        raise ValueError("no symbols routed to kraken in {}".format(
            symbols))
    return kraken_source(pairs, url=url or "wss://ws.kraken.com")


class HttpPollSource:
    """REST top-of-book polling, normalized into the tick schema.

    `fetch(symbol)` returns a raw book dict ({bid, ask, last, volume, ...}
    or None on failure); the source polls every `interval_s` and emits one
    tick per symbol per successful poll. Sequences are synthetic and
    monotonic per symbol, so gap detection sees a clean per-source tape.
    """

    name = "http_poll"

    def __init__(self, symbols, fetch, interval_s=1.0, venue="poll"):
        self.symbols = [str(s).strip().upper() for s in (symbols or [])]
        self.fetch = fetch
        self.interval_s = max(0.1, float(interval_s))
        self.venue = str(venue or "poll")
        self._seq = {s: 0 for s in self.symbols}
        self._next_at = 0.0
        self.failures = 0

    def next_batch(self, max_ticks=DEFAULT_BATCH):
        now = time.monotonic()
        if now < self._next_at:
            return []
        self._next_at = now + self.interval_s
        out = []
        for sym in self.symbols:
            try:
                book = self.fetch(sym)
            except Exception:
                self.failures += 1
                continue
            if not isinstance(book, dict):
                continue
            bid = float(book.get("bid") or 0)
            ask = float(book.get("ask") or 0)
            if bid <= 0 or ask <= 0 or ask < bid:
                self.failures += 1
                continue
            self._seq[sym] += 1
            try:
                out.append(normalize({
                    "symbol": sym, "venue": self.venue,
                    "bid": bid, "ask": ask,
                    "last": float(book.get("last") or 0),
                    "volume": float(book.get("volume") or 0),
                    "sequence": self._seq[sym],
                    "exchange_ts_ns": now_ns(),
                    "ingest_ts_ns": now_ns(),
                }))
            except Exception:
                continue
        return out

    def status(self):
        return {"source": self.name, "venue": self.venue,
                "interval_s": self.interval_s, "failures": self.failures}


def url_fetch_source(symbols, url_template, interval_s=1.0, venue="poll"):
    """HttpPollSource bound to a URL template with a {symbol} placeholder.

    Example: `https://api.example.com/v1/quote/{symbol}` returning
    JSON `{"bid":..., "ask":..., "last":...}`.
    """
    def fetch(sym):
        url = str(url_template).replace("{symbol}",
                                        urllib.parse.quote(str(sym)))
        req = urllib.request.Request(url, headers={
            "User-Agent": "mafutani/1.1"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    return HttpPollSource(symbols, fetch, interval_s=interval_s, venue=venue)


def build_source(kind, **kw):
    """Factory: sim | replay | websocket | http_poll | kraken."""
    kind = str(kind or "sim").strip().lower()
    if kind == "sim":
        return SimSource(kw.get("seed", 1), kw.get("symbols", []),
                         interval_ns=kw.get("interval_ns"),
                         start_price=kw.get("start_price", 100.0))
    if kind == "replay":
        return ReplaySource(kw["path"], realtime=kw.get("realtime", False),
                            anchor_ns=kw.get("anchor_ns"))
    if kind == "websocket":
        return WebSocketSource(
            kw["url"], kw["parser"],
            subscribe_messages=kw.get("subscribe_messages", ()),
            headers=kw.get("headers"), verify_tls=kw.get("verify_tls", True))
    if kind == "kraken":
        return build_kraken_source(kw.get("symbols", []),
                                   url=kw.get("url"))
    if kind == "coinbase":
        return coinbase_source(kw.get("symbols", []),
                               url=kw.get("url", "wss://ws-feed.exchange.coinbase.com"))
    if kind == "http_poll":
        return HttpPollSource(kw.get("symbols", []), kw["fetch"],
                              interval_s=kw.get("interval_s", 1.0),
                              venue=kw.get("venue", "poll"))
    if kind == "provider":
        from .providers.registry import manager_from_env
        mgr = manager_from_env()
        return mgr.make_source(kw.get("symbols", []),
                               interval_s=kw.get("interval_s", 1.0))
    if kind == "provider_named":
        from .providers.registry import default_registry
        from .providers.manager import ProviderManager
        name = str(kw.get("provider", "")).strip().lower()
        reg = default_registry()
        if name not in reg:
            raise ValueError("unknown provider '{}'".format(name))
        mgr = ProviderManager({name: reg[name]}, primary=name, fallbacks=[])
        return mgr.make_source(kw.get("symbols", []),
                               interval_s=kw.get("interval_s", 1.0))
    raise ValueError("unknown tick source kind '{}'".format(kind))
