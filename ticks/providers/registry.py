"""Default provider registry built from environment + availability."""
from __future__ import annotations

import os

from .adapters import (BinanceProvider, CoinbaseProvider, KrakenProvider,
                       BiquoteProvider, FinnhubProvider, AlpacaProvider,
                       TillaProvider, TickDBProvider)
from .manager import ProviderManager


def default_registry():
    reg = {}
    reg["binance"] = BinanceProvider()
    reg["coinbase"] = CoinbaseProvider()
    reg["kraken"] = KrakenProvider()
    reg["biquote"] = BiquoteProvider()
    reg["finnhub"] = FinnhubProvider()
    reg["alpaca"] = AlpacaProvider()
    reg["tilla"] = TillaProvider()
    reg["tickdb"] = TickDBProvider()
    return reg


def manager_from_env():
    return ProviderManager.from_env(default_registry())
