"""Tick providers: free/open-source market data adapters.

Each provider implements `TicksProvider` and can either stream ticks via
WebSocket (returning a WebSocketSource) or poll a REST endpoint (returning
an HttpPollSource / fetch callable). The provider manager selects and
fails over between providers based on health and configuration.
"""
from .base import TicksProvider, ProviderCapabilities, ProviderHealth
from .manager import ProviderManager

__all__ = ["TicksProvider", "ProviderCapabilities", "ProviderHealth",
           "ProviderManager"]