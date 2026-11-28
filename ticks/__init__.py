"""Mafutani tick core: deterministic tick-by-tick streaming, hot storage,
fan-out and edge intelligence. Stdlib only (enforced by
tests/test_zero_dependency.py, which sweeps this package).

Modules:
  schema      canonical Tick Event Schema + normalization
  ring        bounded ring buffers (hot-path data structure)
  sim         deterministic tick-market simulator (offline, zero keys)
  replay      JSONL tick replay + sequence gap tracking
  sources     pluggable feeds: sim / replay / websocket / http poll
  wsproto     minimal RFC 6455 WebSocket codec + client (stdlib)
  hub         fan-out hub with per-subscriber backpressure + metrics
  agg         tick-to-candle aggregation (checkpoint currency for Neon)
  store       hot stores (sqlite rolling / QuestDB ILP / null) + Neon
              candle checkpoint pusher
  engine      source -> hub -> stores orchestrator (LIVE/REPLAY/SIM)
  gateway     WebSocket + SSE stream gateway for app.py
  signals     microstructure/regime scoring + local sentiment tagging
  npu         Hailo-10H status abstraction (CPU fallback by design)
  microblock  Pi Zero micro-block worker control plane (PiNet cluster)

The third-party edge stack (FastAPI gateway, NautilusTrader worker,
HailoRT sidecar, Pi Zero worker) lives in edge/ and is exempted from the
stdlib sweep exactly like services/ -- see tests/test_zero_dependency.py.
"""

__version__ = "1.0.0"

from .schema import (TICK_FIELDS, TickError, is_valid, mid, normalize,  # noqa: F401,E402
                     now_ns, spread_bps, to_dict)
from .ring import CoalescingRing, RingBuffer  # noqa: F401,E402
from .hub import Subscriber, TickHub  # noqa: F401,E402
from .agg import CandleAggregator  # noqa: F401,E402
from .replay import SequenceTracker, TickReplay, load_jsonl  # noqa: F401,E402
from .sim import TickSimulator, generate  # noqa: F401,E402
from .signals import MicrostructureScorer, SentimentScorer  # noqa: F401,E402
from .store import (HotStore, NeonCheckpointStore, NullStore,  # noqa: F401,E402
                    QuestDbStore, RollingSqliteStore, build_store)
from .engine import TickEngine, build_engine, engine_enabled, get_engine  # noqa: F401,E402

__all__ = [
    "__version__", "TICK_FIELDS", "TickError", "normalize", "is_valid",
    "mid", "spread_bps", "now_ns", "to_dict",
    "RingBuffer", "CoalescingRing", "TickHub", "Subscriber",
    "CandleAggregator", "SequenceTracker", "TickReplay", "load_jsonl",
    "TickSimulator", "generate", "MicrostructureScorer", "SentimentScorer",
    "HotStore", "RollingSqliteStore", "QuestDbStore", "NeonCheckpointStore",
    "NullStore", "build_store", "TickEngine", "build_engine",
    "engine_enabled", "get_engine",
]
