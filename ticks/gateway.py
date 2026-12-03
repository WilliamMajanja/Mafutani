"""Stream gateway: WebSocket + SSE fan-out to clients. Stdlib only.

Two transports, one protocol:

    server -> client   {"type":"tick","tick":{...}}
                       {"type":"status","status":{...}}   (every 5s)
                       {"type":"sub","symbols":[...]}      (WS ack only)
    client -> server   {"op":"subscribe","symbols":[...]}   (WS only)
                       {"op":"unsubscribe","symbols":[...]} (WS only)
                       {"op":"ping"}

* `/ws/ticks`      -- WebSocket, bidirectional subscribe/unsubscribe.
* `/stream/ticks`  -- SSE; `?symbols=A,B` sets the subscription once
                     (reconnect to change it; SSE is unidirectional).
* `/api/stream/status` -- engine + NPU + micro-block telemetry JSON
                     (wired through api/routes.py).
* `/api/stream/replay` -- POST {path, realtime} to swap the engine onto
                     a JSONL tape (authenticated + CSRF, wired in routes).

Backpressure: each client is a `hub` subscriber with the `coalesce`
policy, so a slow client receives the *newest* tick per symbol instead of
an ever-growing backlog, and the queue length stays bounded. The gateway
never blocks the pump thread: ticks are queued, not delivered inline.
"""

from __future__ import annotations

import json
import os
import time
import uuid

from . import npu as npu_mod

STATUS_INTERVAL_S = 5.0
SSE_MAX_S = 3600  # SSE connections are recycled hourly; clients reconnect


def cors_origins():
    """Allowlist for cross-origin stream access, from
    MAFUTANI_STREAM_CORS_ORIGINS (comma-separated). Empty by default:
    the gateway is same-origin only unless an operator explicitly opens
    it for a specific UI origin (e.g. the hosted frontend on Netlify or
    another tailnet node's UI)."""
    raw = os.environ.get("MAFUTANI_STREAM_CORS_ORIGINS", "")
    return [o.strip() for o in raw.split(",") if o.strip()]


def cors_headers(handler):
    """Access-Control-Allow-Origin for stream endpoints when the
    request Origin is in the operator's allowlist. Returns a dict for
    send_header use; {} when CORS is closed (the default)."""
    origins = cors_origins()
    if not origins or not hasattr(handler, "headers"):
        return {}
    origin = handler.headers.get("Origin", "")
    if not origin:
        return {}
    if "*" in origins:
        return {"Access-Control-Allow-Origin": "*", "Vary": "Origin"}
    if origin in origins:
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
    return {}


class StreamGateway:
    """Bridges the tick hub to network clients."""

    def __init__(self, engine, microblock=None):
        self.engine = engine
        self.microblock = microblock  # ticks.microblock control plane or None
        self.clients = 0
        self._max_clients = 64

    # -- status ------------------------------------------------------------
    def status(self):
        st = {
            "stream": self.engine.status() if self.engine else None,
            "npu": npu_mod.status(),
            "microblock": self.microblock.status()
            if self.microblock is not None else None,
            "gateway": {"clients": self.clients,
                        "max_clients": self._max_clients},
            "ts": int(time.time()),
        }
        return st

    # -- transport helpers ---------------------------------------------------
    def _new_subscriber(self, name):
        return self.engine.hub.subscribe(name, capacity=2048,
                                         policy="coalesce")

    def _drain(self, sub, batch_limit=256):
        return sub.pop_many(max_n=batch_limit, timeout=0.0)

    # -- WebSocket ------------------------------------------------------------
    def handle_websocket(self, handler):
        """Run the WS session for one handler. Blocks until the client
        disconnects or the connection dies. Returns True when handled."""
        from .wsproto import (FrameReader, OP_CLOSE, OP_TEXT, WSClosed,
                              WSProtocolError, accept_upgrade, close_frame,
                              frame)
        if not accept_upgrade(handler):
            return False
        self.clients += 1
        name = "ws:{}".format(uuid.uuid4().hex[:8])
        sub = self._new_subscriber(name)
        reader = FrameReader()
        symbols = set()
        last_status = time.time()
        try:
            while True:
                # -- send anything queued ---------------------------------
                sent = 0
                for tick in self._drain(sub, batch_limit=128):
                    try:
                        handler.wfile.write(frame(
                            OP_TEXT, json.dumps({"type": "tick",
                                                 "tick": tick})))
                        sent += 1
                    except (OSError, ValueError):
                        raise WSClosed("write failed")
                if sent:
                    try:
                        handler.wfile.flush()
                    except (OSError, ValueError):
                        raise WSClosed("flush failed")
                if time.time() - last_status >= STATUS_INTERVAL_S:
                    last_status = time.time()
                    try:
                        handler.wfile.write(frame(
                            OP_TEXT, json.dumps(
                                {"type": "status", "status": self.status()})))
                        handler.wfile.flush()
                    except (OSError, ValueError):
                        raise WSClosed("status write failed")
                # -- read commands ----------------------------------------
                try:
                    handler.rfile.settimeout(0.05)
                    chunk = handler.rfile.read(65536)
                except (OSError, ValueError):
                    raise WSClosed("read failed")
                except AttributeError:
                    chunk = b""
                if chunk:
                    try:
                        reader.feed(chunk)
                    except WSProtocolError:
                        raise WSClosed("protocol error")
                    for p in reader.pings():
                        try:
                            handler.wfile.write(frame(0xA, p))
                            handler.wfile.flush()
                        except (OSError, ValueError):
                            raise WSClosed("pong write failed")
                    for opcode, payload in reader.messages():
                        if opcode == OP_CLOSE:
                            raise WSClosed("client closed")
                        if opcode != OP_TEXT:
                            continue
                        self._handle_command(handler, sub, payload,
                                             symbols)
                if reader.closed:
                    raise WSClosed("client closed")
        except (WSClosed, WSProtocolError):
            pass
        except Exception:
            pass
        finally:
            try:
                self.engine.hub.unsubscribe(name)
            except Exception:
                pass
            self.clients = max(0, self.clients - 1)
            try:
                handler.wfile.write(close_frame(1000, b"bye"))
                handler.wfile.flush()
            except Exception:
                pass
        return True

    def _handle_command(self, handler, sub, payload, symbols):
        try:
            msg = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(msg, dict):
            return
        op = str(msg.get("op") or "").lower()
        if op == "subscribe":
            syms = msg.get("symbols") or []
            symbols.update(str(s).strip().upper() for s in syms if s)
            self.engine.hub.update_subscription(sub.name,
                                                list(symbols) or None)
            self._ack(handler, symbols)
        elif op == "unsubscribe":
            syms = set(str(s).strip().upper() for s in (msg.get("symbols")
                                                        or []))
            symbols.difference_update(syms)
            self.engine.hub.update_subscription(sub.name,
                                                list(symbols) or None)
            self._ack(handler, symbols)
        elif op == "ping":
            self._ack(handler, symbols)

    @staticmethod
    def _ack(handler, symbols):
        from .wsproto import OP_TEXT, frame
        try:
            handler.wfile.write(frame(
                OP_TEXT, json.dumps({"type": "sub",
                                     "symbols": sorted(symbols)})))
            handler.wfile.flush()
        except (OSError, ValueError):
            pass

    # -- SSE -------------------------------------------------------------------
    def handle_sse(self, handler, symbols=None):
        """Run an SSE session. Blocks until the client leaves or the max
        session length expires. Returns True."""
        from .wsproto import WSClosed
        try:
            handler.send_response(200)
            handler.send_header("Content-Type", "text/event-stream")
            handler.send_header("Cache-Control", "no-cache")
            handler.send_header("Connection", "keep-alive")
            handler.send_header("X-Accel-Buffering", "no")
            for k, v in cors_headers(handler).items():
                hk = str(k).replace("\r", "").replace("\n", "")
                hv = str(v).replace("\r", "").replace("\n", "")
                if hk:
                    handler.send_header(hk, hv)
            handler.end_headers()
        except Exception:
            return True
        self.clients += 1
        name = "sse:{}".format(uuid.uuid4().hex[:8])
        if symbols:
            symbols = [str(s).strip().upper() for s in symbols if s]
        sub = self._new_subscriber(name)
        sub.symbols = set(symbols or [])
        last_status = time.time()
        started = time.time()
        try:
            while time.time() - started < SSE_MAX_S:
                batch = self._drain(sub, batch_limit=128)
                for tick in batch:
                    self._sse_write(handler,
                                    "data: {}\n\n".format(json.dumps(
                                        {"type": "tick", "tick": tick})))
                if time.time() - last_status >= STATUS_INTERVAL_S:
                    last_status = time.time()
                    self._sse_write(handler, "data: {}\n\n".format(
                        json.dumps({"type": "status",
                                    "status": self.status()})))
                if not batch:
                    time.sleep(0.05)
            self._sse_write(handler,
                            "data: {\"type\":\"status\",\"note\":\"session "
                            "limit reached; reconnect\"}\n\n")
        except (BrokenPipeError, ConnectionResetError, WSClosed, OSError):
            pass
        except Exception:
            pass
        finally:
            try:
                self.engine.hub.unsubscribe(name)
            except Exception:
                pass
            self.clients = max(0, self.clients - 1)
        return True

    @staticmethod
    def _sse_write(handler, text):
        try:
            handler.wfile.write(text.encode("utf-8"))
            handler.wfile.flush()
        except Exception:
            raise BrokenPipeError("sse write failed")

    # -- replay -----------------------------------------------------------------
    def start_replay(self, path, realtime=False):
        """Swap the engine onto a JSONL tape. Returns (ok, message)."""
        try:
            self.engine.start_replay(path, realtime=realtime)
            return True, "replay started from {}".format(path)
        except Exception as e:
            return False, "replay failed: {}".format(e)
