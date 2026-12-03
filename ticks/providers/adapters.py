"""Concrete tick providers (stdlib only)."""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

from .base import TicksProvider, ProviderCapabilities


def _get(url, timeout=8):
    req = urllib.request.Request(url, headers={"User-Agent": "mafutani/1.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _sym_binance(sym):
    s = str(sym).upper()
    if s.endswith("USD") and not s.endswith("USDT"):
        return s + "T"
    return s


class BinanceProvider(TicksProvider):
    name = "binance"
    @property
    def capabilities(self):
        return ProviderCapabilities(("crypto",), False, True, False, True, 1200)
    def fetch_book(self, symbol):
        try:
            s = _sym_binance(symbol)
            d = _get("https://api.binance.com/api/v3/ticker/bookTicker?symbol=" + urllib.parse.quote(s))
            return {"bid": float(d.get("bidPrice") or 0),
                    "ask": float(d.get("askPrice") or 0),
                    "last": float(d.get("bidPrice") or 0),
                    "volume": 0.0}
        except Exception as e:
            self.mark_fail(e); return None
    def supports_streaming(self):
        return True
    def make_ws_source(self, symbols):
        from ticks.sources import WebSocketSource
        pairs = [_sym_binance(s).lower() for s in symbols]
        def parser(payload):
            try:
                msg = json.loads(payload.decode("utf-8"))
            except Exception:
                return []
            if not isinstance(msg, dict):
                return []
            if msg.get("e") != "bookTicker":
                return []
            sym = str(msg.get("s") or "").upper()
            # map back
            if sym.endswith("USDT"):
                sym = sym[:-1]  # keep USD? BTCUSDT -> BTCUSD
            # Actually keep original mapping not trivial; use as-is normalized later
            return [{"symbol": sym[:-1] if sym.endswith("T") and sym.endswith("USDT") else sym,
                     "venue": "binance",
                     "bid": float(msg.get("b") or 0),
                     "ask": float(msg.get("a") or 0),
                     "last": float(msg.get("a") or 0),
                     "volume": 0.0}]
        return WebSocketSource(
            "wss://stream.binance.com:9443/ws/" + "/".join(p + "@bookTicker" for p in pairs),
            parser, subscribe_messages=())


class CoinbaseProvider(TicksProvider):
    name = "coinbase"
    @property
    def capabilities(self):
        return ProviderCapabilities(("crypto",), True, True, False, True, 600)
    def fetch_book(self, symbol):
        try:
            s = str(symbol).upper()
            if s.endswith("USD") and not s.endswith("USDT"):
                prod = s[:-3] + "-USD"
            else:
                prod = s
            d = _get("https://api.exchange.coinbase.com/products/" + urllib.parse.quote(prod) + "/ticker")
            return {"bid": float(d.get("bid") or 0),
                    "ask": float(d.get("ask") or 0),
                    "last": float(d.get("price") or 0),
                    "volume": float(d.get("volume") or 0)}
        except Exception as e:
            self.mark_fail(e); return None
    def supports_streaming(self):
        return True
    def make_ws_source(self, symbols):
        from ticks.sources import coinbase_source
        return coinbase_source(symbols)


class KrakenProvider(TicksProvider):
    name = "kraken"
    @property
    def capabilities(self):
        return ProviderCapabilities(("crypto", "fx",), True, True, False, True, 60)
    def fetch_book(self, symbol):
        try:
            s = str(symbol).upper()
            pair = "XBTUSD" if s == "BTCUSD" else s
            d = _get("https://api.kraken.com/0/public/Ticker?pair=" + urllib.parse.quote(pair))
            res = (d.get("result") or {})
            key = next(iter(res), None)
            if not key:
                return None
            r = res[key]
            a = r.get("a") or [0]
            b = r.get("b") or [0]
            c = r.get("c") or [0]
            return {"bid": float(b[0]), "ask": float(a[0]),
                    "last": float(c[0]), "volume": float((r.get("v") or [0])[1] if isinstance(r.get("v"), list) and len(r.get("v")) > 1 else 0)}
        except Exception as e:
            self.mark_fail(e); return None
    def supports_streaming(self):
        return True
    def make_ws_source(self, symbols):
        from ticks.sources import build_kraken_source
        return build_kraken_source(symbols)


class BiquoteProvider(TicksProvider):
    name = "biquote"
    @property
    def capabilities(self):
        return ProviderCapabilities(("fx", "crypto", "metals", "indices", "equities"), True, True, False, True, 15000)
    def fetch_book(self, symbol):
        try:
            d = _get("https://biquote.io/api/" + urllib.parse.quote(str(symbol).upper()))
            return {"bid": float(d.get("bid") or d.get("Bid") or 0),
                    "ask": float(d.get("ask") or d.get("Ask") or 0),
                    "last": float(d.get("last") or d.get("Last") or d.get("price") or 0),
                    "volume": float(d.get("volume") or 0)}
        except Exception as e:
            self.mark_fail(e); return None


class FinnhubProvider(TicksProvider):
    name = "finnhub"
    @property
    def capabilities(self):
        return ProviderCapabilities(("equities", "fx", "crypto"), False, True, True, True, 60)
    def _key(self):
        return os.environ.get("FINNHUB_API_KEY")
    def fetch_book(self, symbol):
        k = self._key()
        if not k:
            self.mark_fail("no key"); return None
        try:
            d = _get("https://finnhub.io/api/v1/quote?symbol=" + urllib.parse.quote(str(symbol).upper()) + "&token=" + k)
            px = float(d.get("c") or 0)
            return {"bid": px, "ask": px, "last": px, "volume": 0.0}
        except Exception as e:
            self.mark_fail(e); return None


class TillaProvider(TicksProvider):
    name = "tilla"
    @property
    def capabilities(self):
        return ProviderCapabilities(("equities", "crypto", "fx", "macro"), False, True, True, True, 100)
    def _key(self):
        return os.environ.get("TILLA_API_KEY")
    def fetch_book(self, symbol):
        k = self._key()
        if not k:
            self.mark_fail("no key"); return None
        try:
            d = _get("https://api.tillacrypto.com/v1/tick?markets=" + urllib.parse.quote(str(symbol).lower()) + "&key=" + k)
            # best-effort parse
            px = 0.0
            if isinstance(d, dict):
                px = float(d.get("price") or d.get("last") or 0)
            return {"bid": px, "ask": px, "last": px, "volume": 0.0}
        except Exception as e:
            self.mark_fail(e); return None


class TickDBProvider(TicksProvider):
    name = "tickdb"
    @property
    def capabilities(self):
        return ProviderCapabilities(("equities", "crypto", "fx", "metals", "indices"), False, True, True, True, 60)
    def _key(self):
        return os.environ.get("TICKDB_API_KEY")
    def fetch_book(self, symbol):
        k = self._key()
        if not k:
            self.mark_fail("no key"); return None
        try:
            d = _get("https://api.tickdb.ai/v1/market/ticker?symbol=" + urllib.parse.quote(str(symbol).upper()) + "&apikey=" + k)
            px = float((d.get("data") or {}).get("last") or d.get("last") or 0) if isinstance(d, dict) else 0.0
            return {"bid": px, "ask": px, "last": px, "volume": 0.0}
        except Exception as e:
            self.mark_fail(e); return None


class AlpacaProvider(TicksProvider):
    name = "alpaca"
    @property
    def capabilities(self):
        return ProviderCapabilities(("equities", "crypto"), True, True, True, True, 200)
    def _headers(self):
        return {
            "APCA-API-KEY-ID": os.environ.get("ALPACA_API_KEY", ""),
            "APCA-API-SECRET-KEY": os.environ.get("ALPACA_API_SECRET", ""),
        }
    def fetch_book(self, symbol):
        if not os.environ.get("ALPACA_API_KEY"):
            self.mark_fail("no key"); return None
        try:
            import urllib.request
            url = "https://data.alpaca.markets/v2/stocks/" + urllib.parse.quote(str(symbol).upper()) + "/quotes/latest"
            req = urllib.request.Request(url, headers=self._headers())
            with urllib.request.urlopen(req, timeout=8) as resp:
                d = json.loads(resp.read().decode())
            q = d.get("quote") or {}
            bid = float(q.get("bp") or 0)
            ask = float(q.get("ap") or 0)
            return {"bid": bid, "ask": ask, "last": (bid+ask)/2 if bid and ask else 0.0, "volume": 0.0}
        except Exception as e:
            self.mark_fail(e); return None
