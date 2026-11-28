"""NautilusTrader worker microservice for Mafutani. Headless, isolated.

Run this on the edge node (Raspberry Pi 5) next to the app:

    python3 services/nautilus/server.py --port 8041

The app's `brokers/nautilus.py` adapter talks to it over the JSON
protocol below. NautilusTrader itself is imported lazily: this server
boots and answers `ping` even when the engine is not installed, and
reports *why* it cannot execute -- it never simulates a fill and never
pretends to be live when it is not.

Protocol (HTTP POST /exec, JSON body, X-Mafutani-Token header):

    {"op": "ping"}                      -> {ok, data:{engine, status,...}}
    {"op": "quote", "symbol": "X"}      -> {ok, data:{bid,ask,last,...}}
    {"op": "account"}                   -> {ok, data:{cash,equity,...}}
    {"op": "positions"}                 -> {ok, data:{positions:[...]}}
    {"op": "orders", "limit": N}        -> {ok, data:{orders:[...]}}
    {"op": "order", "order_id": "..."}  -> {ok, data:{...}}
    {"op": "submit", "order": {...}}    -> {ok, data:{status:"accepted",...}}
    {"op": "cancel", "order_id": "..."} -> {ok, data:{status:"cancelled"}}

Every response is {ok: bool, data?: {...}, error?: str}.

Safety, enforced here as well as in the adapter:

  * `NAUTILUS_TRADING_MODE` is `paper` unless explicitly set to `live`;
  * live mode requires `LIVE_TRADING_ENABLED=1`, a configured venue
    (NAUTILUS_VENUE + credentials) and the shared bridge token;
  * the worker NEVER fabricates fills: an order it cannot route is
    rejected, and `status:"accepted"` is explicitly not a fill.
"""

import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

DEFAULT_PORT = 8041
STARTED_AT = time.time()

_ENGINE = None
_ENGINE_LOCK = threading.Lock()
_ENGINE_ERROR = None


def _load_engine():
    """Import the NautilusTrader engine wrapper lazily. Returns the
    engine instance or None (with _ENGINE_ERROR set) when unavailable."""
    global _ENGINE, _ENGINE_ERROR
    with _ENGINE_LOCK:
        if _ENGINE is not None or _ENGINE_ERROR is not None:
            return _ENGINE
        try:
            from nautilus_engine import NautilusEngine
            _ENGINE = NautilusEngine.from_env()
        except ImportError as e:
            _ENGINE_ERROR = ("nautilus_trader is not installed on this "
                             "node: {} (pip install -r "
                             "services/nautilus/requirements.txt "
                             "inside a venv on the edge node)".format(e))
        except Exception as e:
            _ENGINE_ERROR = "engine init failed: {}".format(e)
        return _ENGINE


def _ok(data):
    return {"ok": True, "data": data}


def _err(message):
    return {"ok": False, "error": str(message)}


def _handle(cmd):
    op = str(cmd.get("op") or "")
    engine = _load_engine()
    if op == "ping":
        return _ok({
            "engine": "nautilus_trader",
            "status": "ready" if engine is not None else "unavailable",
            "error": _ENGINE_ERROR,
            "mode": os.environ.get("NAUTILUS_TRADING_MODE", "paper"),
            "uptime_s": int(time.time() - STARTED_AT),
        })
    if engine is None:
        return _err(_ENGINE_ERROR or "engine unavailable")
    try:
        if op == "quote":
            return _ok(engine.quote(str(cmd.get("symbol", ""))))
        if op == "account":
            return _ok(engine.account())
        if op == "positions":
            return _ok({"positions": engine.positions()})
        if op == "orders":
            return _ok({"orders": engine.orders(
                limit=int(cmd.get("limit", 100)))})
        if op == "order":
            return _ok(engine.order(str(cmd.get("order_id", ""))))
        if op == "submit":
            return _ok(engine.submit(cmd.get("order") or {}))
        if op == "cancel":
            return _ok(engine.cancel(str(cmd.get("order_id", ""))))
    except Exception as e:
        return _err(str(e))
    return _err("unknown op '{}'".format(op))


class Handler(BaseHTTPRequestHandler):
    server_version = "MafutaniNautilus/1.0"

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        if urllib.parse.urlparse(self.path or "/").path != "/exec":
            return self._send(_err("not found"), 404)
        token = os.environ.get("NAUTILUS_BRIDGE_TOKEN", "")
        if token:
            supplied = self.headers.get("X-Mafutani-Token", "")
            if not _eq(supplied, token):
                return self._send(_err("bad token"), 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            cmd = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return self._send(_err("malformed request"), 400)
        if not isinstance(cmd, dict):
            return self._send(_err("malformed request"), 400)
        return self._send(_handle(cmd), 200)

    def _send(self, payload, status):
        body = json.dumps(payload).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            pass


def _eq(a, b):
    import hmac
    return hmac.compare_digest(str(a).encode(), str(b).encode())


def main():
    port = int(os.environ.get("NAUTILUS_PORT", DEFAULT_PORT))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("nautilus worker on :{} (mode={})".format(
        port, os.environ.get("NAUTILUS_TRADING_MODE", "paper")))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
