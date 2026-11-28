"""FastAPI/uvicorn stream gateway for the Pi 5 edge node.

The optional, third-party-hosted twin of the in-app stdlib gateway
(ticks/gateway.py + app.py's /ws/ticks and /stream/ticks). Both share
the ticks/ core (schema, hub, sources, stores), so a deployment can run
this ASGI gateway in front of the same engine state as the app server.

This file lives in edge/ precisely because it imports FastAPI: the app
tree stays stdlib-only, and the zero-dependency sweep exempts edge/ the
same way it exempts services/.

Usage:
    cd edge && .venv/bin/uvicorn gateway.app:app --host 0.0.0.0 --port 8042
"""

import asyncio
import json
import os

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))))

from ticks.engine import build_engine, engine_enabled  # noqa: E402
from ticks.gateway import StreamGateway  # noqa: E402

app = FastAPI(title="Mafutani Tick Stream Gateway", version="1.0.0")

_ENGINE = None
_GATEWAY = None


def _bootstrap():
    global _ENGINE, _GATEWAY
    if _ENGINE is None:
        if not engine_enabled():
            raise RuntimeError(
                "tick engine disabled: set MAFUTANI_TICKS_ENABLED=1")
        _ENGINE = build_engine()
        _ENGINE.start()
        _GATEWAY = StreamGateway(_ENGINE)
    return _GATEWAY


@app.get("/api/stream/status")
async def status():
    try:
        gw = _bootstrap()
        return gw.status()
    except RuntimeError:
        # The detail goes to the gateway's own log (uvicorn); clients get
        # a fixed note, never a raw exception message.
        return {"mode": "OFFLINE",
                "note": "tick engine disabled or misconfigured; "
                        "see the gateway log"}


@app.get("/stream/ticks")
async def sse(symbols: str = ""):
    gw = _bootstrap()
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()]

    async def gen():
        sub = gw._new_subscriber("sse-fastapi")
        sub.symbols = set(syms or [])
        try:
            while True:
                batch = sub.pop_many(max_n=128, timeout=0.0)
                for tick in batch:
                    yield "data: {}\n\n".format(json.dumps(
                        {"type": "tick", "tick": tick}))
                if not batch:
                    await asyncio.sleep(0.05)
        finally:
            gw.engine.hub.unsubscribe(sub.name)

    return StreamingResponse(gen(), media_type="text/event-stream")


@app.websocket("/ws/ticks")
async def ws(websocket: WebSocket):
    await websocket.accept()
    gw = _bootstrap()
    sub = gw._new_subscriber("ws-fastapi")
    symbols = set()

    async def pump():
        while True:
            batch = sub.pop_many(max_n=128, timeout=0.0)
            for tick in batch:
                await websocket.send_json({"type": "tick", "tick": tick})
            if not batch:
                await asyncio.sleep(0.02)

    try:
        task = asyncio.create_task(pump())
        while True:
            msg = await websocket.receive_json()
            op = str(msg.get("op") or "").lower()
            if op == "subscribe":
                symbols.update(str(s).upper() for s in msg.get("symbols")
                               or [])
                gw.engine.hub.update_subscription(sub.name,
                                                  list(symbols) or None)
                await websocket.send_json({"type": "sub",
                                           "symbols": sorted(symbols)})
            elif op == "unsubscribe":
                symbols.difference_update(
                    str(s).upper() for s in msg.get("symbols") or [])
                gw.engine.hub.update_subscription(sub.name,
                                                  list(symbols) or None)
                await websocket.send_json({"type": "sub",
                                           "symbols": sorted(symbols)})
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        task.cancel()
        gw.engine.hub.unsubscribe(sub.name)
