"""NautilusTrader execution adapter: a Broker driven by an isolated,
headless NautilusTrader worker microservice on the edge node.

    Mafutani app (Pi 5 / any host)
            |
            | HTTPS JSON (stdlib urllib; NAUTILUS_BRIDGE_URL/TOKEN)
            v
    services/nautilus/server.py  (headless ARM64 microservice)
            |
            v
    NautilusTrader (open-source execution engine, paper + live adapters)

Why this shape
---------------
NautilusTrader is an open-source, event-driven execution engine that
replaces the MetaTrader 5 EA bridge as the live order path. It cannot run
inside the stdlib-only app tree, so -- exactly like the old MT5 bridge --
it runs as an isolated process with its own dependencies, and the app
talks to it over a small JSON protocol. The part that can be tested
(the protocol, the gates, the transport) lives here, in Python, where
the suite covers it; only the thin NautilusTrader wiring lives in
`services/nautilus/`, which the zero-dependency sweep exempts like the
MT5 bridge before it.

The single most important property of this adapter
---------------------------------------------------
**`accepted` does not mean `filled`.** The worker reports
`status="accepted"` for orders NautilusTrader received but has not yet
confirmed filled, and this adapter surfaces that as `status="open"` with
`raw.filled=False` -- the same invariant the MT5 adapter enforced and the
same reason: the easiest way to lose money silently is reading an
acknowledgement as a fill.

Strict paper vs. live separation, tier verification and operator
confirmation are enforced *before* anything is queued to the worker
(`assert_live_allowed`), exactly like every other live path.
"""

import json
import os
import time
import urllib.error
import urllib.request

from .base import (Broker, BrokerAuthError, BrokerError, BrokerNotSupported,
                   BrokerRejectedError, BrokerUnavailableError,
                   BrokerValidationError, Credentials, Order, OrderRequest,
                   Position, Quote, assert_live_allowed)

#: The worker speaks plain HTTP only to loopback by default, for the same
#: reason the MT5 bridge did: the payload is a shared token to a local
#: process, not venue credentials to a third party.
NAUTILUS_HOSTS_ALLOWED_PLAINTEXT = ("127.0.0.1", "::1", "localhost",
                                    "host.docker.internal")

DEFAULT_TIMEOUT_S = 25.0
DEFAULT_TIMEOUT_MARGIN_S = 5.0

#: Worker-reported statuses -> normalized order statuses. Anything
#: unknown passes through verbatim rather than collapsing into a generic
#: state, because a new status deserves to be visible, not guessed at.
_STATUS_MAP = {
    "accepted": "open",
    "submitted": "open",
    "pending": "open",
    "open": "open",
    "filled": "filled",
    "partially_filled": "partial",
    "partial": "partial",
    "canceled": "cancelled",
    "cancelled": "cancelled",
    "rejected": "rejected",
    "expired": "expired",
}


class NautilusBroker(Broker):
    """Broker adapter for the NautilusTrader worker microservice."""

    name = "nautilus"
    venue = "NautilusTrader"
    is_live = True
    supports_streaming = True

    def __init__(self, credentials=None, live=False, confirm=False,
                 tier_live_enabled=None, token="", url=None,
                 timeout=DEFAULT_TIMEOUT_S, **_kw):
        super().__init__(credentials=credentials)
        self.live = bool(live)
        self.confirm = bool(confirm)
        self.tier_live_enabled = tier_live_enabled
        self.token = token or (credentials.get("api_key")
                               if credentials else "")
        url = url or os.environ.get(
            "NAUTILUS_BRIDGE_URL", "http://127.0.0.1:8041")
        self.base_url = str(url).rstrip("/")
        self.timeout = float(timeout)
        self._probe_result = None

    # -- lifecycle ------------------------------------------------------
    def connect(self):
        res = self._read({"op": "ping"})
        self._probe_result = res
        self._connected = True
        return self

    def worker_info(self):
        if self._probe_result is None:
            self.connect()
        return dict(self._probe_result or {})

    # -- reads ----------------------------------------------------------
    def quote(self, symbol):
        data = self._read({"op": "quote", "symbol": str(symbol).upper()})
        return Quote(symbol=str(symbol).upper(),
                     bid=float(data.get("bid") or 0.0),
                     ask=float(data.get("ask") or 0.0),
                     bid_size=float(data.get("bid_size") or 0.0),
                     ask_size=float(data.get("ask_size") or 0.0),
                     last=float(data.get("last") or 0.0),
                     ts=int(data.get("ts") or 0))

    def account(self):
        d = self._read({"op": "account"})
        return {"cash": float(d.get("cash") or 0.0),
                "equity": float(d.get("equity") or 0.0),
                "buying_power": float(d.get("buying_power") or 0.0),
                "currency": d.get("currency") or "",
                "account_id": d.get("account_id") or ""}

    def positions(self):
        out = []
        for d in self._read({"op": "positions"}).get("positions") or []:
            out.append(Position(
                symbol=d.get("symbol", ""),
                qty=float(d.get("qty") or 0.0),
                avg_price=float(d.get("avg_price") or 0.0),
                realized_pnl=float(d.get("realized_pnl") or 0.0),
                unrealized_pnl=(float(d["unrealized_pnl"])
                                if d.get("unrealized_pnl") is not None
                                else None),
                venue=self.venue,
                raw=dict(d)))
        return out

    def list_orders(self, symbol=None, status=None, limit=100):
        payload = {"op": "orders", "limit": int(limit)}
        if symbol:
            payload["symbol"] = str(symbol).upper()
        if status:
            payload["status"] = status
        return [self._order_from(d) for d in
                self._read(payload).get("orders") or []]

    def get_order(self, order_id):
        d = self._read({"op": "order", "order_id": str(order_id)})
        if not d:
            raise BrokerNotSupported("NautilusTrader reported no such order")
        return self._order_from(d)

    # -- writes ---------------------------------------------------------
    def submit_order(self, request):
        """Send an order. Reports `open` on acceptance, never `filled`.

        The three-part live gate runs before anything is queued, so a
        blocked order never reaches the worker at all.
        """
        req = (request if isinstance(request, OrderRequest)
               else OrderRequest(**dict(request or {})))
        req.validate()
        assert_live_allowed(venue=self.venue, confirm=self.confirm,
                            tier_live_enabled=self.tier_live_enabled)
        payload = {"op": "submit", "order": self._order_to(req)}
        res = self._call(payload)
        if not res.get("ok"):
            raise BrokerRejectedError(
                "NautilusTrader worker refused the order: {}".format(
                    res.get("error") or "unspecified"), venue=self.venue)
        d = res.get("data") or {}
        status = str(d.get("status") or "accepted")
        norm = _STATUS_MAP.get(status, status)
        if norm not in ("open", "filled", "partial"):
            raise BrokerRejectedError(
                "NautilusTrader rejected {}: {}".format(req.symbol, status),
                venue=self.venue, status=d.get("reason"))
        filled = float(d.get("filled_qty") or 0.0)
        return Order(
            order_id=str(d.get("order_id") or d.get("client_order_id") or ""),
            client_order_id=req.client_order_id,
            symbol=req.symbol,
            side=req.side,
            qty=req.qty,
            type=req.type,
            status=norm,
            price=float(d.get("price") or req.price or 0.0),
            filled_qty=filled,
            avg_price=float(d.get("avg_price") or 0.0),
            venue=self.venue,
            ts=int(d.get("ts") or time.time()),
            raw={"status": status, "filled": filled > 0,
                 "note": "worker status reported verbatim; acceptance is "
                         "not a fill"})

    def cancel_order(self, order_id):
        res = self._call({"op": "cancel", "order_id": str(order_id)})
        if not res.get("ok"):
            raise BrokerRejectedError(
                "NautilusTrader cancel rejected: {}".format(
                    res.get("error") or "unspecified"), venue=self.venue)
        return {"order_id": str(order_id), "status": "cancelled"}

    # -- translation ----------------------------------------------------
    @staticmethod
    def _order_to(req):
        return {"symbol": req.symbol, "side": req.side, "qty": req.qty,
                "type": req.type, "price": req.price,
                "stop_price": req.stop_price, "trail_pct": req.trail_pct,
                "client_order_id": req.client_order_id,
                "reduce_only": bool(req.reduce_only),
                "time_in_force": req.time_in_force}

    def _order_from(self, d):
        status = str(d.get("status") or "accepted")
        return Order(
            order_id=str(d.get("order_id") or d.get("client_order_id") or ""),
            client_order_id=d.get("client_order_id") or "",
            symbol=d.get("symbol", ""), side=d.get("side", "buy"),
            qty=float(d.get("qty") or 0.0), type=d.get("type", "market"),
            status=_STATUS_MAP.get(status, status),
            price=float(d.get("price") or 0.0),
            filled_qty=float(d.get("filled_qty") or 0.0),
            avg_price=float(d.get("avg_price") or 0.0),
            venue=self.venue, ts=int(d.get("ts") or 0),
            raw=dict(d))

    # -- transport ------------------------------------------------------
    def _read(self, cmd):
        res = self._call(cmd)
        if not res.get("ok"):
            raise BrokerRejectedError(
                "NautilusTrader worker reported an error: {}".format(
                    res.get("error") or "unspecified"), venue=self.venue)
        return res.get("data") or {}

    def _call(self, cmd, timeout=None):
        """POST one command. Error kinds stay separated: unavailable
        (retryable), rejected (never retry), auth (operator fix needed).
        The socket timeout is deliberately set above the worker's own
        execution window, so the worker's explicit 504 -- "may or may not
        have executed; reconcile by order id" -- wins over a generic
        socket timeout, exactly as the MT5 adapter did."""
        url = self.base_url + "/exec"
        body = dict(cmd or {})
        body["_timeout"] = float(body.pop("_timeout",
                                          DEFAULT_TIMEOUT_S))
        payload = json.dumps(body).encode("utf-8")
        sock = float(timeout or self.timeout)
        if timeout is None and sock <= body["_timeout"]:
            sock = body["_timeout"] + DEFAULT_TIMEOUT_MARGIN_S
        req = urllib.request.Request(url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("X-Mafutani-Token", str(self.token))
        try:
            with urllib.request.urlopen(req, timeout=sock) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = json.loads(e.read().decode()).get("error", "")
            except Exception:
                pass
            if e.code in (401, 403):
                raise BrokerAuthError(
                    "NautilusTrader worker refused the token (HTTP {}); "
                    "check NAUTILUS_BRIDGE_TOKEN".format(e.code),
                    venue=self.venue, status=e.code)
            if e.code == 400:
                raise BrokerValidationError(
                    "NautilusTrader worker rejected the command",
                    venue=self.venue, status=e.code)
            if e.code == 504:
                raise BrokerUnavailableError(
                    detail or ("NautilusTrader worker did not confirm the "
                               "order; it may or may not have executed -- "
                               "reconcile by order id before retrying"),
                    venue=self.venue, status=504, retryable=False)
            raise BrokerUnavailableError(
                "NautilusTrader worker HTTP {}".format(e.code),
                venue=self.venue, status=e.code, retryable=True)
        except (urllib.error.URLError, OSError) as e:
            raise BrokerUnavailableError(
                "cannot reach NautilusTrader worker at {}: {}".format(
                    self.base_url, e), venue=self.venue)
        try:
            res = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise BrokerUnavailableError(
                "NautilusTrader worker returned non-JSON", venue=self.venue)
        if not isinstance(res, dict):
            raise BrokerUnavailableError(
                "NautilusTrader worker returned an unexpected shape",
                venue=self.venue)
        return res


def build(**kw):
    """Registry entry point. Refuses plaintext to a non-loopback host."""
    url = kw.get("url") or os.environ.get(
        "NAUTILUS_BRIDGE_URL", "http://127.0.0.1:8041")
    host = str(url).split("://", 1)[-1].split("/", 1)[0].split(":")[0]
    if not str(url).lower().startswith("https://") and \
            host not in NAUTILUS_HOSTS_ALLOWED_PLAINTEXT:
        raise BrokerValidationError(
            "refusing plaintext NautilusTrader worker at non-loopback host "
            "'{}': put the worker behind TLS or keep it on the same "
            "machine".format(host))
    return NautilusBroker(**kw)
