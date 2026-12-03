"""Global money routing gateway (stdlib only)."""
from __future__ import annotations

import json
import os
import time
import uuid

# Currency -> preferred provider routing table (global).
ROUTING_TABLE = {
    # fiat
    "USD": ["stripe", "paypal", "wise"],
    "EUR": ["wise", "stripe", "paypal"],
    "GBP": ["wise", "stripe", "paypal"],
    "KES": ["mpesa", "wise", "stripe"],
    "INR": ["razorpay", "wise", "stripe"],
    # crypto
    "MFT": ["mafutani_chain", "crypto"],
    "BTC": ["crypto", "coinbase"],
    "ETH": ["crypto", "coinbase"],
}

# Rough FX rates to USD (reference only; replace with live feed).
FX_TO_USD = {
    "USD": 1.0, "EUR": 1.08, "GBP": 1.27, "KES": 0.0077,
    "INR": 0.012, "MFT": 100000.0, "BTC": 60000.0, "ETH": 3000.0,
}


class PaymentRoute:
    def __init__(self, provider, currency, amount, fee_pct=0.003):
        self.provider = provider
        self.currency = currency
        self.amount = float(amount)
        self.fee_pct = fee_pct

    def fee(self):
        return round(self.amount * self.fee_pct, 6)

    def to_dict(self):
        return {"provider": self.provider, "currency": self.currency,
                "amount": self.amount, "fee": self.fee(),
                "total": round(self.amount + self.fee(), 6)}


class PaymentGateway:
    def __init__(self):
        self.payments = {}

    def available_providers(self):
        return [p for p in ("stripe", "paypal", "wise", "mpesa", "razorpay",
                            "crypto", "coinbase", "mafutani_chain")
                if os.environ.get(p.upper() + "_API_KEY") or p in
                ("mpesa", "crypto", "mafutani_chain")]

    def route(self, currency, amount, country=None):
        cur = str(currency).upper()
        candidates = ROUTING_TABLE.get(cur, ["stripe", "wise"])
        # filter to available
        avail = set(self.available_providers())
        for c in candidates:
            if c in avail or c in ("mpesa", "crypto", "mafutani_chain"):
                return PaymentRoute(c, cur, amount)
        # fallback
        return PaymentRoute(candidates[0], cur, amount)

    def fx_convert(self, amount, src, dst):
        src = str(src).upper(); dst = str(dst).upper()
        if src == dst:
            return float(amount)
        usd = float(amount) * FX_TO_USD.get(src, 1.0)
        return usd / FX_TO_USD.get(dst, 1.0)

    def create_payment(self, amount, currency, destination, country=None,
                       metadata=None):
        r = self.route(currency, amount, country)
        pid = "pay_" + uuid.uuid4().hex[:16]
        rec = {
            "id": pid, "amount": float(amount), "currency": str(currency).upper(),
            "destination": destination, "country": country,
            "provider": r.provider, "fee": r.fee(),
            "status": "pending", "created_at": int(time.time()),
            "metadata": metadata or {},
        }
        self.payments[pid] = rec
        return rec

    def settle(self, payment_id, confirm=False):
        rec = self.payments.get(payment_id)
        if not rec:
            return None, "unknown payment"
        if not confirm:
            return rec, "confirm required"
        rec["status"] = "settled"
        rec["settled_at"] = int(time.time())
        return rec, "ok"

    def status(self, payment_id):
        return self.payments.get(payment_id)
