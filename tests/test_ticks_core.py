"""Tests for the ticks/ core: schema, rings, simulator, replay, hub,
aggregation, stores, wsproto, signals, npu, microblock, attestation.

All stdlib-only, matching the package under test. Store network adapters
(QuestDB ILP, Neon checkpoint push) are exercised against in-process HTTP
servers so no external service is needed; the WebSocket client handshake
is exercised against an in-process stdlib socket server.
"""

import contextlib
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest

from chain import consensus, shares
from node import attestation, cluster as cluster_mod
from ticks import (CandleAggregator, CoalescingRing, MicrostructureScorer,
                   NullStore, RingBuffer, RollingSqliteStore,
                   SequenceTracker, SentimentScorer, TickHub, TickSimulator,
                   TickError, generate, normalize)
from ticks import npu as npu_mod
from ticks.engine import TickEngine
from ticks.gateway import StreamGateway
from ticks.microblock import MicroBlockWorker
from ticks.replay import TickReplay, load_jsonl, save_jsonl
from ticks.sim import DEFAULT_INTERVAL_NS
from ticks.sources import (HttpPollSource, ReplaySource, SimSource,
                           kraken_parser)
from ticks.store import NeonCheckpointStore, QuestDbStore, build_store
from ticks import wsproto


def _tick(symbol="BTCUSD", venue="sim", bid=99.0, ask=101.0, last=100.0,
          volume=1.0, sequence=1, exchange_ts_ns=0):
    return {"symbol": symbol, "venue": venue, "bid": bid, "ask": ask,
            "last": last, "volume": volume, "sequence": sequence,
            "exchange_ts_ns": exchange_ts_ns,
            "ingest_ts_ns": int(time.time_ns())}


@contextlib.contextmanager
def tape_env(d):
    """Run with MAFUTANI_TAPE_DIRS pointing at a test directory, so
    tape files in temp dirs are inside the allowed roots."""
    old = os.environ.get("MAFUTANI_TAPE_DIRS")
    os.environ["MAFUTANI_TAPE_DIRS"] = d
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("MAFUTANI_TAPE_DIRS", None)
        else:
            os.environ["MAFUTANI_TAPE_DIRS"] = old


class SchemaTests(unittest.TestCase):
    def test_canonical_fields_present(self):
        t = normalize(_tick())
        self.assertEqual(set(t.keys()),
                         {"symbol", "venue", "bid", "ask", "last", "volume",
                          "sequence", "exchange_ts_ns", "ingest_ts_ns"})

    def test_uppercases_symbol_and_lowercases_venue(self):
        t = normalize({"symbol": "btcusd", "venue": "KRAKEN"})
        self.assertEqual(t["symbol"], "BTCUSD")
        self.assertEqual(t["venue"], "kraken")

    def test_string_prices_coerced(self):
        t = normalize({"symbol": "X", "venue": "v", "bid": "1.25",
                       "ask": "1.26", "last": "1.255"})
        self.assertAlmostEqual(t["bid"], 1.25)
        self.assertAlmostEqual(t["ask"], 1.26)

    def test_missing_symbol_refused(self):
        with self.assertRaises(TickError):
            normalize({"venue": "v"})

    def test_crossed_book_refused(self):
        with self.assertRaises(TickError):
            normalize(_tick(bid=101.0, ask=99.0))

    def test_bad_sequence_refused(self):
        with self.assertRaises(TickError):
            normalize(_tick(sequence="banana"))

    def test_zero_prices_are_missing_not_fatal(self):
        from ticks.schema import mid
        t = normalize(_tick(bid=0.0, ask=0.0, last=0.0))
        self.assertEqual(t["bid"], 0.0)
        self.assertEqual(mid(t), 0.0)

    def test_spread_bps(self):
        from ticks.schema import spread_bps
        self.assertAlmostEqual(spread_bps(_tick()), 200.0, places=6)


class RingTests(unittest.TestCase):
    def test_bounded_and_wraps(self):
        r = RingBuffer(4)
        for i in range(10):
            r.append({"n": i})
        self.assertEqual(r.size, 4)
        self.assertEqual(r.latest()["n"], 9)
        self.assertEqual([x["n"] for x in r.last_n(4)], [6, 7, 8, 9])
        self.assertEqual(r.dropped, 6)

    def test_last_n_more_than_size_returns_all(self):
        r = RingBuffer(4)
        r.extend([{"n": i} for i in range(3)])
        self.assertEqual([x["n"] for x in r.last_n(99)], [0, 1, 2])

    def test_coalescing_keeps_newest_per_symbol(self):
        r = CoalescingRing(8)
        for i in range(5):
            r.append(_tick(symbol="BTCUSD", last=100 + i))
        self.assertEqual(r.size, 1)  # all coalesced
        r.append(_tick(symbol="ETHUSD", last=50))
        self.assertEqual(r.size, 2)
        out = r.last_n(8)
        self.assertEqual([t["symbol"] for t in out], ["BTCUSD", "ETHUSD"])
        self.assertEqual(out[0]["last"], 104.0)


class SimulatorTests(unittest.TestCase):
    def test_deterministic_across_instances(self):
        a = list(generate(42, ["BTCUSD", "ETHUSD"], 50))
        b = list(generate(42, ["BTCUSD", "ETHUSD"], 50))
        self.assertEqual(a, b)

    def test_sequence_is_monotonic_per_symbol(self):
        a = list(generate(1, ["BTCUSD"], 100))
        seqs = [t["sequence"] for t in a]
        self.assertEqual(seqs, list(range(1, 101)))

    def test_prices_are_positive_and_books_uncrossed(self):
        for t in generate(3, ["BTCUSD"], 200):
            self.assertGreater(t["ask"], 0)
            self.assertLessEqual(t["bid"], t["ask"])

    def test_venue_is_sim(self):
        t = next(generate(1, ["BTCUSD"], 1))
        self.assertEqual(t["venue"], "sim")


class ReplayTests(unittest.TestCase):
    def test_rebase_preserves_gaps_and_anchors(self):
        tape = [_tick(sequence=i, exchange_ts_ns=1000 * i)
                for i in range(1, 6)]
        rep = TickReplay(iter(tape), realtime=False,
                         anchor_ns=10_000_000_000)
        out = rep.next_batch(10)
        self.assertEqual(len(out), 5)
        self.assertTrue(rep.finished)
        self.assertEqual(out[0]["exchange_ts_ns"], 10_000_000_000)
        # Original pacing preserved: tick 5 is 4 intervals after tick 1.
        self.assertEqual(out[4]["exchange_ts_ns"], 10_000_004_000)

    def test_jsonl_roundtrip(self):
        with tempfile.TemporaryDirectory() as d, tape_env(d):
            path = os.path.join(d, "tape.jsonl")
            save_jsonl(path, [_tick(sequence=1), _tick(sequence=2)],
                       mode="w")
            loaded = list(load_jsonl(path))
            self.assertEqual(len(loaded), 2)
            # A corrupt line is skipped, not fatal.
            with open(path, "a") as fh:
                fh.write("{not json\n")
                fh.write(json.dumps(_tick(sequence=3)) + "\n")
            loaded = list(load_jsonl(path))
            self.assertEqual(len(loaded), 3)

    def test_safe_tape_path_confines_reads(self):
        from ticks.replay import safe_tape_path
        import tempfile as _tf
        with tempfile.TemporaryDirectory() as d, tape_env(d):
            # Inside an allowed root: OK (default roots include the
            # repo's data/tapes and MAFUTANI_TAPE_DIRS).
            ok = safe_tape_path(os.path.join(d, "ok.jsonl"))
            self.assertTrue(ok.endswith("ok.jsonl"))
            # Traversal and absolute escapes are refused.
            with self.assertRaises(ValueError):
                safe_tape_path(os.path.join(d, "..", "evil.jsonl"))
            with self.assertRaises(ValueError):
                safe_tape_path("/etc/passwd")
            # Symlinks cannot escape either: they resolve with realpath.
            os.symlink("/etc/passwd", os.path.join(d, "link"))
            with self.assertRaises(ValueError):
                safe_tape_path(os.path.join(d, "link"))

    def test_sequence_tracker_classifies_all_kinds(self):
        tr = SequenceTracker()
        self.assertEqual(tr.classify(_tick(sequence=5)), "ok")
        self.assertEqual(tr.classify(_tick(sequence=6)), "ok")
        self.assertEqual(tr.classify(_tick(sequence=6)), "dup")
        self.assertEqual(tr.classify(_tick(sequence=9)), "gap")
        self.assertEqual(tr.classify(_tick(sequence=2)), "reset")
        self.assertEqual(tr.classify(_tick(sequence=None)), "unseq")
        # Non-contiguous venues (e.g. coinbase): forward jumps are not gaps
        tr2 = SequenceTracker()
        self.assertEqual(tr2.classify(_tick(sequence=1, venue="coinbase")), "ok")
        self.assertEqual(tr2.classify(_tick(sequence=5, venue="coinbase")), "ok")
        self.assertEqual(tr2.classify(_tick(sequence=5, venue="coinbase")), "dup")
        self.assertEqual(tr2.classify(_tick(sequence=4, venue="coinbase")), "reset")


class HubTests(unittest.TestCase):
    def test_subscribe_unsubscribe(self):
        hub = TickHub()
        sub = hub.subscribe("a", ["BTCUSD"])
        hub.publish(_tick(symbol="ETHUSD"))
        self.assertIsNone(sub.pop(timeout=0.05))
        hub.publish(_tick(symbol="BTCUSD"))
        self.assertIsNotNone(sub.pop(timeout=0.05))
        self.assertTrue(hub.unsubscribe("a"))
        hub.publish(_tick(symbol="BTCUSD"))
        self.assertIsNone(sub.pop(timeout=0.05))

    def test_wildcard_subscriber_receives_all(self):
        hub = TickHub()
        sub = hub.subscribe("wild", None)
        hub.publish(_tick(symbol="A"))
        hub.publish(_tick(symbol="B"))
        got = sub.pop_many(10, timeout=0.1)
        self.assertEqual({t["symbol"] for t in got}, {"A", "B"})

    def test_drop_policy_bounds_queue(self):
        hub = TickHub()
        sub = hub.subscribe("slow", ["BTCUSD"], capacity=4, policy="drop")
        for i in range(10):
            hub.publish(_tick(sequence=i))
        got = sub.pop_many(20, timeout=0.1)
        self.assertEqual(len(got), 4)
        self.assertGreaterEqual(hub.status()["subscribers"][0]["dropped"], 6)

    def test_coalesce_policy_keeps_latest_per_symbol(self):
        hub = TickHub()
        sub = hub.subscribe("chart", None, capacity=16, policy="coalesce")
        for i in range(50):
            hub.publish(_tick(symbol="BTCUSD", sequence=i))
        got = sub.pop_many(100, timeout=0.1)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["sequence"], 49)

    def test_coalesce_drain_never_delivers_twice(self):
        hub = TickHub()
        sub = hub.subscribe("chart", None, capacity=16, policy="coalesce")
        hub.publish(_tick(symbol="BTCUSD", sequence=1))
        hub.publish(_tick(symbol="ETHUSD", sequence=1))
        first = sub.pop_many(100, timeout=0.1)
        self.assertEqual(len(first), 2)
        # The ring was cleared by the drain: nothing re-delivers.
        second = sub.pop_many(100, timeout=0.1)
        self.assertEqual(second, [])
        # New ticks after the drain are fresh, exactly once.
        hub.publish(_tick(symbol="BTCUSD", sequence=2))
        third = sub.pop_many(100, timeout=0.1)
        self.assertEqual([t["sequence"] for t in third], [2])
        self.assertEqual(sub.pop_many(100, timeout=0.1), [])

    def test_gap_counting(self):
        hub = TickHub()
        for s in (1, 2, 5, 6, 6, 1):
            hub.publish(_tick(sequence=s))
        st = hub.status()
        self.assertEqual(st["gaps"], 1)
        self.assertEqual(st["duplicates"], 1)
        self.assertEqual(st["resets"], 1)

    def test_metrics_present(self):
        hub = TickHub()
        hub.publish_many([_tick(sequence=i) for i in range(3)])
        st = hub.status()
        for key in ("published", "delivered", "ticks_per_second",
                    "avg_latency_ms", "subscribers", "sequences"):
            self.assertIn(key, st)


class AggregatorTests(unittest.TestCase):
    def test_closes_bars_on_window_crossing(self):
        agg = CandleAggregator(60_000_000_000)
        base = 1_800_000_000_000_000_000  # nonzero epoch (schema: 0 = absent)
        closed = []
        for i in range(3):
            closed.append(agg.add(
                _tick(exchange_ts_ns=base + i * 60_000_000_000)))
        self.assertIsNone(closed[0])      # bar 0 opens
        self.assertIsNotNone(closed[1])   # tick at +60s closes bar 0
        self.assertIsNotNone(closed[2])   # tick at +120s closes bar 1
        self.assertEqual(closed[1]["open"], 100.0)
        bar = agg.current("BTCUSD")
        self.assertEqual(bar["ticks"], 1)

    def test_ohlcv_from_ticks(self):
        agg = CandleAggregator(60_000_000_000)
        base = 1_800_000_000_000_000_000

        def tick_at(px, ts_ns):
            return _tick(bid=px - 0.5, ask=px + 0.5, last=px,
                         exchange_ts_ns=ts_ns)

        agg.add(tick_at(100, base + 1))
        agg.add(tick_at(110, base + 2))
        agg.add(tick_at(90, base + 3))
        closed = agg.add(tick_at(105, base + 60_000_000_001))
        # The 4th tick opens bar 1 and closes bar 0, whose OHLCV it is.
        self.assertIsNotNone(closed)
        self.assertEqual(closed["open"], 100.0)
        self.assertEqual(closed["high"], 110.0)
        self.assertEqual(closed["low"], 90.0)
        self.assertEqual(closed["close"], 90.0)  # last tick in bar 0
        bar = agg.current("BTCUSD")
        self.assertEqual(bar["open"], 105.0)

    def test_flush_closes_open(self):
        agg = CandleAggregator(60_000_000_000)
        agg.add(_tick(last=100, exchange_ts_ns=1))
        closed = agg.flush()
        self.assertEqual(len(closed), 1)
        self.assertIsNone(agg.current("BTCUSD"))


class StoreTests(unittest.TestCase):
    def test_rolling_sqlite_store_writes_and_retains(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ticks.db")
            store = RollingSqliteStore(path, retention_seconds=60)
            for i in range(50):
                store.submit(_tick(sequence=i))
            deadline = time.time() + 5
            while store.status()["written"] < 50 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(store.status()["written"], 50)
            rows = store.latest("BTCUSD", limit=10)
            self.assertEqual(len(rows), 10)
            self.assertEqual(rows[0]["sequence"], 49)
            store.close()

    def test_null_store_discards(self):
        store = NullStore()
        store.submit_many([_tick(), _tick()])
        self.assertEqual(store.status()["dropped"], 0)
        self.assertEqual(store.status()["name"], "null")

    def test_questdb_store_posts_ilp_over_http(self):
        import http.server
        seen = {"body": b"", "count": 0}

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen["body"] = self.rfile.read(
                    int(self.headers.get("Content-Length", "0")))
                seen["count"] += 1
                self.send_response(204)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            store = QuestDbStore("http://127.0.0.1:{}/write?db=mafutani"
                                 .format(srv.server_address[1]))
            store.submit(_tick(sequence=7))
            deadline = time.time() + 5
            while seen["count"] == 0 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(seen["count"], 1)
            body = seen["body"].decode()
            self.assertIn("ticks,symbol=BTCUSD,venue=sim", body)
            self.assertIn("sequence=7i", body)
            store.close()
        finally:
            srv.shutdown()

    def test_neon_checkpoint_pushes_candles(self):
        import http.server
        seen = {}

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(
                    int(self.headers.get("Content-Length", "0")))
                seen["body"] = json.loads(body)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            store = NeonCheckpointStore(
                "http://127.0.0.1:{}/api/stream/checkpoints"
                .format(srv.server_address[1]), token="t")
            store.submit({"symbol": "BTCUSD", "ts": 1, "open": 1.0,
                          "high": 2.0, "low": 0.5, "close": 1.5,
                          "volume": 3.0})
            deadline = time.time() + 5
            while "body" not in seen and time.time() < deadline:
                time.sleep(0.05)
            self.assertIn("candles", seen["body"])
            self.assertEqual(seen["body"]["candles"][0]["symbol"], "BTCUSD")
            self.assertEqual(seen["body"]["token"], "t")
            store.close()
        finally:
            srv.shutdown()

    def test_build_store_factory(self):
        with tempfile.TemporaryDirectory() as d:
            store = build_store("sqlite",
                                path=os.path.join(d, "x.db"))
            self.assertEqual(store.name, "sqlite")
            store.close()
        self.assertEqual(build_store("null").name, "null")
        with self.assertRaises(ValueError):
            build_store("questdb")  # no URL configured

    def test_local_candle_store_persists_into_candles_1m(self):
        from ticks.store import LocalCandleStore
        with tempfile.TemporaryDirectory() as d:
            db_path = os.path.join(d, "trading.db")
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE candles_1m (symbol TEXT NOT NULL, ts INTEGER"
                " NOT NULL, open REAL NOT NULL, high REAL NOT NULL,"
                " low REAL NOT NULL, close REAL NOT NULL,"
                " volume REAL NOT NULL DEFAULT 0,"
                " source TEXT NOT NULL DEFAULT 'synthetic',"
                " UNIQUE (symbol, ts))")
            conn.commit()
            conn.close()
            store = LocalCandleStore(db_path=db_path)
            store.submit({"symbol": "BTCUSD", "ts": 1900000000,
                          "open": 1.0, "high": 2.0, "low": 0.5,
                          "close": 1.5, "volume": 7.0})
            deadline = time.time() + 5
            while store.status()["written"] < 1 and time.time() < deadline:
                time.sleep(0.05)
            store.close()
            conn = sqlite3.connect(db_path)
            row = conn.execute(
                "SELECT * FROM candles_1m WHERE symbol='BTCUSD'"
                " AND ts=1900000000").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[7], "ticks")  # source column
            self.assertAlmostEqual(row[5], 1.5)  # close
            conn.close()


class WsProtoTests(unittest.TestCase):
    def test_frame_roundtrip_through_reader(self):
        reader = wsproto.FrameReader()
        reader.feed(wsproto.frame(wsproto.OP_TEXT, b"hello"))
        msgs = reader.messages()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0], (wsproto.OP_TEXT, b"hello"))

    def test_masked_client_frame(self):
        reader = wsproto.FrameReader()
        reader.feed(wsproto.masked_frame(wsproto.OP_BINARY, b"payload"))
        self.assertEqual(reader.messages()[0][1], b"payload")

    def test_fragmented_message_reassembled(self):
        reader = wsproto.FrameReader()
        p1 = wsproto.frame(wsproto.OP_TEXT, b"hel")[:1] + \
            wsproto.frame(wsproto.OP_TEXT, b"hel")[1:]
        # Simulate a fragmented send: FIN=0 first, then continuation.
        first = bytearray(wsproto.frame(wsproto.OP_TEXT, b"hel"))
        first[0] &= 0x7F  # clear FIN
        reader.feed(bytes(first))
        reader.feed(wsproto.frame(wsproto.OP_CONT, b"lo"))
        self.assertEqual(reader.messages()[0][1], b"hello")

    def test_ping_surfaces(self):
        reader = wsproto.FrameReader()
        reader.feed(wsproto.frame(wsproto.OP_PING, b"x"))
        self.assertEqual(reader.pings(), [b"x"])

    def test_close_sets_closed(self):
        reader = wsproto.FrameReader()
        reader.feed(wsproto.close_frame(1000))
        self.assertTrue(reader.closed)

    def test_client_handshake_against_local_server(self):
        import socket
        got = {}

        def server():
            srv = socket.socket()
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", 0))
            srv.listen(1)
            port = srv.getsockname()[1]
            got["port"] = port
            conn, _ = srv.accept()
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            got["request"] = data
            key = [l for l in data.decode().split("\r\n")
                   if l.lower().startswith("sec-websocket-key")][0]
            accept = wsproto._accept_key(key.split(":", 1)[1].strip())
            conn.sendall((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Accept: {}\r\n\r\n").format(accept).encode())
            # Expect one masked client frame and answer with an unmasked one.
            reader = wsproto.FrameReader()
            collected = []
            deadline = time.time() + 5
            while not collected and time.time() < deadline:
                conn.settimeout(1.0)
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                reader.feed(chunk)
                collected += reader.messages()  # messages() clears itself
            got["messages"] = collected
            conn.sendall(wsproto.frame(wsproto.OP_TEXT, b"pong-msg"))
            time.sleep(0.2)
            conn.close()
            srv.close()

        t = threading.Thread(target=server, daemon=True)
        t.start()
        deadline = time.time() + 3
        while "port" not in got and time.time() < deadline:
            time.sleep(0.01)
        client = wsproto.WebSocketClient(
            "ws://127.0.0.1:{}/".format(got["port"]))
        client.connect()
        client.send("hello-from-client")
        opcode, payload = client.recv(timeout=3.0)
        self.assertEqual((opcode, payload),
                         (wsproto.OP_TEXT, b"pong-msg"))
        self.assertIn(b"Sec-WebSocket-Key", got["request"])
        self.assertEqual(got["messages"][0][1], b"hello-from-client")
        client.close()


class SourcesTests(unittest.TestCase):
    def test_sim_source_batches(self):
        src = SimSource(5, ["BTCUSD"])
        batch = src.next_batch(10)
        self.assertTrue(batch)
        self.assertEqual(batch[0]["venue"], "sim")

    def test_replay_source(self):
        with tempfile.TemporaryDirectory() as d, tape_env(d):
            path = os.path.join(d, "tape.jsonl")
            save_jsonl(path, [_tick(sequence=i) for i in range(1, 6)],
                       mode="w")
            src = ReplaySource(path, realtime=False)
            out = src.next_batch(100)
            self.assertEqual(len(out), 5)
            self.assertEqual(src.next_batch(10), [])

    def test_http_poll_source_normalizes_and_sequences(self):
        calls = {"n": 0}

        def fetch(sym):
            calls["n"] += 1
            return {"bid": 1.0, "ask": 1.1, "last": 1.05, "volume": 2}

        src = HttpPollSource(["X"], fetch, interval_s=0.05, venue="poll")
        batch = src.next_batch(10)
        self.assertEqual(len(batch), 1)
        self.assertEqual(batch[0]["sequence"], 1)
        self.assertEqual(batch[0]["venue"], "poll")
        # Interval pacing: a second immediate call returns nothing (the
        # source clamps its minimum poll interval to 0.1s).
        self.assertEqual(src.next_batch(10), [])
        time.sleep(0.15)
        self.assertEqual(src.next_batch(10)[0]["sequence"], 2)

    def test_kraken_parser(self):
        payload = json.dumps(
            [0, {"pair": "XBT/USD", "a": ["100.1", 1, 2],
                 "b": ["99.9", 1, 2], "c": ["100.0", "1.5"],
                 "v": ["0", "10", "0", "0"], "seq": 7}, "ticker"]).encode()
        ticks = kraken_parser(payload)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["symbol"], "BTCUSD")
        self.assertEqual(ticks[0]["venue"], "kraken")
        self.assertEqual(ticks[0]["sequence"], 7)

    def test_coinbase_parser(self):
        from ticks.sources import coinbase_parser, coinbase_pairs_for
        payload = json.dumps({
            "type": "ticker", "sequence": 12345, "product_id": "BTC-USD",
            "price": "65001.5", "open_24h": "64000", "volume_24h": "1000",
            "best_bid": "65001.0", "best_ask": "65002.0",
            "best_bid_size": "0.5", "best_ask_size": "1.2",
            "side": "buy", "time": "2026-11-29T00:00:00Z",
            "last_size": "0.01"}).encode()
        ticks = coinbase_parser(payload)
        self.assertEqual(len(ticks), 1)
        self.assertEqual(ticks[0]["symbol"], "BTCUSD")
        self.assertEqual(ticks[0]["venue"], "coinbase")
        self.assertEqual(ticks[0]["sequence"], 12345)
        self.assertAlmostEqual(ticks[0]["bid"], 65001.0)
        self.assertAlmostEqual(ticks[0]["last"], 65001.5)
        # Non-ticker messages yield nothing.
        self.assertEqual(coinbase_parser(b'{"type":"heartbeat"}'), [])

    def test_coinbase_parser_match_channel(self):
        from ticks.sources import coinbase_parser
        payload = json.dumps({
            "type": "match", "sequence": 777, "product_id": "SOL-USD",
            "price": "150.25", "size": "2.5", "side": "sell",
            "time": "2026-11-29T00:00:00Z"}).encode()
        ticks = coinbase_parser(payload)
        self.assertEqual(len(ticks), 1)
        t = ticks[0]
        self.assertEqual(t["symbol"], "SOLUSD")
        self.assertEqual(t["side"], "sell")
        self.assertAlmostEqual(t["last"], 150.25)
        self.assertAlmostEqual(t["volume"], 2.5)
        # Trade prints carry the price as the book (no resting quotes).
        self.assertAlmostEqual(t["bid"], 150.25)
        self.assertAlmostEqual(t["ask"], 150.25)
        self.assertEqual(coinbase_parser(b'{"type":"subscriptions"}'), [])

    def test_coinbase_source_subscribes_to_routed_pairs(self):
        from ticks.sources import coinbase_pairs_for, coinbase_source
        pairs = coinbase_pairs_for(["BTCUSD", "ETHUSD", "AAPL"])
        self.assertEqual(pairs, ["BTC-USD", "ETH-USD"])
        src = coinbase_source(["BTCUSD", "ETHUSD"])
        self.assertEqual(src.name, "websocket")
        self.assertEqual(src.url, "wss://ws-feed.exchange.coinbase.com")
        sub = src.subscribe_messages[0]
        self.assertEqual(sub["type"], "subscribe")
        self.assertEqual(sub["product_ids"], ["BTC-USD", "ETH-USD"])
        self.assertEqual(sub["channels"], ["ticker", "matches"])
        with self.assertRaises(ValueError):
            coinbase_source(["AAPL"])  # no coinbase route

    def test_silent_socket_triggers_watchdog_reconnect(self):
        """A TCP-connected but silent feed must self-heal, not report LIVE
        forever on stale ticks (the frozen-stream operational bug)."""
        import time as _t
        from ticks.sources import WebSocketSource, STALL_S

        class SilentWS:
            def recv(self, timeout=1.0):
                return (None, None)  # connected, but no frames ever
            def close(self):
                pass

        src = WebSocketSource("wss://example.invalid", lambda p: [])
        connects = []

        def fake_connect():
            connects.append(1)
            src._ws = SilentWS()
            src._last_data = _t.monotonic()

        src._connect = fake_connect
        src._ws = SilentWS()
        # Pretend the last tick arrived well beyond the stall threshold.
        src._last_data = _t.monotonic() - (STALL_S + 5)
        src.next_batch()
        self.assertGreaterEqual(src.stalls, 1,
                                "silent socket did not trigger the watchdog")
        self.assertGreaterEqual(len(connects), 1,
                                "watchdog did not force a reconnect")
        self.assertEqual(src.status()["stalls"], src.stalls)


class EngineTests(unittest.TestCase):
    def test_engine_consumes_sim_and_publishes(self):
        engine = TickEngine(SimSource(9, ["BTCUSD"]),
                            tick_store=NullStore())
        engine.start()
        deadline = time.time() + 3
        while engine.status()["consumed"] < 10 and time.time() < deadline:
            time.sleep(0.02)
        engine.stop()
        st = engine.status()
        self.assertGreaterEqual(st["consumed"], 10)
        self.assertEqual(st["mode"], "SIM")
        self.assertIn("hub", st)
        engine.close()

    def test_replay_swap(self):
        with tempfile.TemporaryDirectory() as d, tape_env(d):
            path = os.path.join(d, "tape.jsonl")
            save_jsonl(path, [_tick(sequence=i) for i in range(1, 11)],
                       mode="w")
            engine = TickEngine(SimSource(1, ["BTCUSD"]),
                                tick_store=NullStore())
            engine.start_replay(path, realtime=False)
            deadline = time.time() + 3
            while not engine.source.finished and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(engine.status()["mode"], "REPLAY")
            self.assertEqual(engine.status()["consumed"], 10)
            engine.stop()
            engine.close()


class FakeHandler:
    """Minimal duck-typed http.server handler for gateway tests."""

    def __init__(self):
        self.written = bytearray()
        self.headers = {"Upgrade": "websocket", "Connection": "upgrade",
                        "Sec-WebSocket-Key": "x3JJHMbDL1EzLkh9GBhXDw=="}
        self.path = "/ws/ticks"
        self.sent_status = None
        self._headers = []

    def send_response(self, code, msg=None):
        self.sent_status = code

    def send_header(self, k, v):
        self._headers.append((k, v))

    def end_headers(self):
        pass

    @property
    def wfile(self):
        return self

    def write(self, data):
        self.written += data

    def flush(self):
        pass


class GatewayTests(unittest.TestCase):
    def test_sse_streams_ticks_and_status(self):
        engine = TickEngine(SimSource(1, ["BTCUSD"]),
                            tick_store=NullStore())
        engine.start()
        gw = StreamGateway(engine)
        # Run the SSE loop against a handler whose write raises after a
        # byte budget, which bounds the session deterministically.

        class Limited(FakeHandler):
            def write(self, data):
                self.written += data
                if len(self.written) > 12000:
                    raise BrokenPipeError("enough")

        limited = Limited()
        ok = gw.handle_sse(limited, symbols=["BTCUSD"])
        self.assertTrue(ok)
        self.assertGreater(len(limited.written), 0)
        self.assertIn(b"data:", limited.written)
        engine.close()

    def test_status_shape(self):
        engine = TickEngine(SimSource(1, ["BTCUSD"]),
                            tick_store=NullStore())
        gw = StreamGateway(engine)
        st = gw.status()
        self.assertIn("stream", st)
        self.assertIn("npu", st)
        self.assertIn("gateway", st)
        self.assertIn("microblock", st)
        engine.close()


class SignalsTests(unittest.TestCase):
    def test_microstructure_flags_spread_blowout(self):
        scorer = MicrostructureScorer(window=32)
        # 20 calm ticks at ~1bp spread, then a 10x-spread tick.
        for i in range(20):
            px = 100.0
            half = px * 1.0 / 20000.0
            scorer.on_tick(_tick(bid=px - half, ask=px + half,
                                 last=px, sequence=i))
        px = 100.0
        half = px * 30.0 / 20000.0
        score = scorer.on_tick(_tick(bid=px - half, ask=px + half,
                                     last=px, sequence=99))
        self.assertIn("spread_blowout", score["flags"])
        self.assertAlmostEqual(score["spread_bps"], 30.0, places=2)

    def test_vol_regime(self):
        scorer = MicrostructureScorer(window=64, long_window=128)
        prices = [100.0]
        for i in range(100):
            prices.append(prices[-1] * (1 + 0.01 if i % 2 == 0 else 1 - 0.01))
        for i, px in enumerate(prices):
            scorer.on_tick(_tick(last=px, bid=px * 0.999,
                                 ask=px * 1.001, sequence=i))
        self.assertEqual(scorer.last("BTCUSD")["vol_regime"], "volatile")

    def test_sentiment_scores_headlines(self):
        s = SentimentScorer()
        pos = s.score("Bitcoin surges to record high after ETF approval")
        self.assertEqual(pos["label"], "positive")
        neg = s.score("Markets plunge as crisis deepens and banks warn")
        self.assertEqual(neg["label"], "negative")
        neutral = s.score("City council meets on Tuesday")
        self.assertEqual(neutral["label"], "neutral")
        batch = s.score_headlines([{"id": 1, "headline": "stocks rally"},
                                   {"id": 2, "headline": "bonds fall"}])
        self.assertEqual(batch[0]["sentiment"]["label"], "positive")
        self.assertEqual(batch[1]["sentiment"]["label"], "negative")


class NpuTests(unittest.TestCase):
    def test_cpu_fallback_when_no_device_and_no_worker(self):
        with tempfile.TemporaryDirectory() as d:
            old = os.environ.get("MAFUTANI_HAILO_STATUS_FILE")
            os.environ["MAFUTANI_HAILO_STATUS_FILE"] = os.path.join(
                d, "status.json")
            try:
                st = npu_mod.status()
                self.assertEqual(st["mode"], "CPU FALLBACK")
                self.assertEqual(npu_mod.inference_backend(), "cpu")
            finally:
                if old:
                    os.environ["MAFUTANI_HAILO_STATUS_FILE"] = old
                else:
                    os.environ.pop("MAFUTANI_HAILO_STATUS_FILE", None)

    def test_worker_heartbeat_freshness(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "status.json")
            old = os.environ.get("MAFUTANI_HAILO_STATUS_FILE")
            os.environ["MAFUTANI_HAILO_STATUS_FILE"] = path
            try:
                with open(path, "w") as fh:
                    json.dump({"ok": True, "model": "hailo-10h",
                               "ts": time.time()}, fh)
                # A fresh heartbeat is visible even where the device is
                # absent (this runner): the mode is what degrades.
                st = npu_mod.status()
                self.assertTrue(st.get("worker_online"))
                self.assertFalse(npu_mod.npu_present() or False)
            finally:
                if old:
                    os.environ["MAFUTANI_HAILO_STATUS_FILE"] = old
                else:
                    os.environ.pop("MAFUTANI_HAILO_STATUS_FILE", None)


class ShareTests(unittest.TestCase):
    def test_share_targets_are_easier_than_block(self):
        bits = consensus.target_to_bits(consensus.bits_to_target(16))
        share = shares.clamp_share_bits(bits, delta=10)
        self.assertEqual(share, 26)
        self.assertGreater(share, 16)
        # Guardrails clamp both ends.
        self.assertEqual(shares.clamp_share_bits(240, delta=32), 240 + 32)
        self.assertGreaterEqual(shares.clamp_share_bits(2, delta=32),
                                shares.MIN_SHARE_BITS)

    def test_share_verification_matches_consensus_hash(self):
        header = b"mft-header-bytes"
        share_bits = 12
        nonce = None
        for n in range(20000):
            if shares.share_meets(header, n, share_bits):
                nonce = n
                break
        self.assertIsNotNone(nonce)
        job = {"header_hex": header.hex(), "share_bits": share_bits,
               "block_bits": 4}
        verdict = shares.verify_share(job, nonce)
        self.assertTrue(verdict["ok"])
        self.assertIn("block_solution", verdict)
        # A nonce that does not meet the target is refused.
        bad = shares.verify_share(job, nonce + 1) \
            if not shares.share_meets(header, nonce + 1, share_bits) \
            else shares.verify_share(job, 999999999)
        self.assertFalse(bad["ok"])


class ClusterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.registry = cluster_mod.ClusterRegistry(
            db_path=os.path.join(self._tmp.name, "cluster.db"))

    def tearDown(self):
        self.registry.close()
        self._tmp.cleanup()

    def test_enroll_and_classify(self):
        mid, row = self.registry.enroll(
            "pi-zero-1",
            attestation={"machine": "armv7l",
                         "device_tree_model": "Raspberry Pi Zero 2 W",
                         "thermal_zones": ["cpu-thermal"]})
        self.assertEqual(row["device_class"], "sbc")
        members = self.registry.members()
        self.assertEqual(len(members), 1)
        self.assertEqual(members[0]["weight"],
                         cluster_mod.base_weight("sbc"))

    def test_sbc_weight_beats_desktop(self):
        rpi = cluster_mod.member_weight(
            {"device_class": "sbc",
             "attestation": '{"device_tree_model": "Raspberry Pi 5"}'})
        w_pc = cluster_mod.member_weight({"device_class": "desktop"})
        w_mob = cluster_mod.member_weight({"device_class": "mobile"})
        self.assertGreater(rpi, w_pc)
        self.assertGreater(rpi, w_mob)

    def test_hardware_ladder_pi_hat_beats_all(self):
        rpi_hat = cluster_mod.member_weight(
            {"device_class": "sbc", "cluster_id": "c",
             "attestation": '{"device_tree_model": "Raspberry Pi 5",'
                            ' "hailo": true, "storage": "nvme"}'})
        rpi_ssd = cluster_mod.member_weight(
            {"device_class": "sbc", "cluster_id": "c",
             "attestation": '{"device_tree_model": "Raspberry Pi 5",'
                            ' "storage": "ssd"}'})
        rpi_bare = cluster_mod.member_weight(
            {"device_class": "sbc", "cluster_id": "c",
             "attestation": '{"device_tree_model": "Raspberry Pi Zero"}'})
        other_sbc = cluster_mod.member_weight(
            {"device_class": "sbc", "cluster_id": "c",
             "attestation": '{"device_tree_model": "Orange Pi 5"}'})
        gpu_pc = cluster_mod.member_weight(
            {"device_class": "desktop",
             "attestation": '{"gpu": true}'})
        mac = cluster_mod.member_weight(
            {"device_class": "desktop",
             "attestation": '{"apple": true}'})
        self.assertGreater(rpi_hat, rpi_ssd)
        self.assertGreater(rpi_hat, rpi_bare)
        self.assertGreater(rpi_ssd, rpi_bare)
        self.assertGreater(rpi_bare, other_sbc)
        self.assertGreater(rpi_bare, gpu_pc)
        self.assertGreater(rpi_bare, mac)
        # GPU mini-PCs are meager, Macs are low.
        self.assertGreaterEqual(mac, gpu_pc)

    def test_reward_matrix_ladder_published(self):
        matrix = cluster_mod.reward_matrix()
        ladder = matrix["ladder"]
        tiers = {r["machine"]: r["tier"] for r in ladder}
        self.assertEqual(tiers["Raspberry Pi + AI hat (Hailo)"], "highest")
        self.assertEqual(tiers["mini PC / desktop with GPU"], "meager")
        self.assertEqual(tiers["Apple silicon (Mac mini)"], "low")
        weights = {r["machine"]: r["weight"] for r in ladder}
        self.assertGreater(
            weights["Raspberry Pi + AI hat (Hailo)"],
            weights["hatless Raspberry Pi"])
        self.assertGreater(
            weights["hatless Raspberry Pi"],
            weights["mini PC / desktop with GPU"])

    def test_cluster_multiplier_applies(self):
        solo = cluster_mod.member_weight({"device_class": "sbc"})
        clustered = cluster_mod.member_weight({"device_class": "sbc",
                                               "cluster_id": "pi-cluster-a"})
        self.assertGreater(clustered, solo)

    def test_duty_violation_zeroes_weight(self):
        self.assertEqual(cluster_mod.member_weight(
            {"device_class": "sbc"}, duty_ok=False), 0.0)

    def test_job_publish_guardrails(self):
        self.registry.set_miner(DummyMiner())
        job = self.registry.publish_job()
        self.assertLessEqual(job["share_bits"] - job["block_bits"],
                             shares.MAX_SHARE_BITS_DELTA)
        self.assertGreaterEqual(job["share_bits"], shares.MIN_SHARE_BITS)
        self.assertIn("header_hex", job)
        self.assertIn("expires_ts", job)

    def test_share_submission_verified_and_weighted(self):
        self.registry.set_miner(DummyMiner())
        job = self.registry.publish_job()
        # Loosen the test job's share target so a solution is found fast.
        # Guardrail clamps are covered separately; verify/submit do not
        # care what created the job.
        easy = dict(job)
        easy["share_bits"] = 6
        with self.registry._lock:
            self.registry._conn.execute(
                "INSERT OR REPLACE INTO jobs (job_id, height, block_bits,"
                " share_bits, header_hex, expires_ts) VALUES (?,?,?,?,?,?)",
                (easy["job_id"], easy["height"], easy["block_bits"],
                 easy["share_bits"], easy["header_hex"],
                 easy["expires_ts"]))
            self.registry._conn.commit()
            self.registry._job = easy
        header = bytes.fromhex(easy["header_hex"])
        nonce = None
        for n in range(20000):
            if shares.share_meets(header, n, easy["share_bits"]):
                nonce = n
                break
        self.assertIsNotNone(nonce, "no share found in search window")
        mid, _ = self.registry.enroll(
            "pi-a", attestation={"machine": "armv7l",
                                 "device_tree_model": "Raspberry Pi Zero"})
        res = self.registry.submit_share(easy["job_id"], mid, nonce)
        self.assertTrue(res["ok"])
        self.assertEqual(res["class"], "sbc")
        self.assertGreater(res["weight"], 0)
        credit = self.registry.credit()
        self.assertEqual(len(credit["members"]), 1)

    def test_fake_share_refused(self):
        self.registry.set_miner(DummyMiner())
        job = self.registry.publish_job()
        mid, _ = self.registry.enroll("pi-a", attestation={
            "machine": "armv7l", "device_tree_model": "Raspberry Pi Zero"})
        # Nonce 0 almost certainly does not meet the target; the check is
        # deterministic either way -- the point is the refusal path.
        res = self.registry.submit_share(job["job_id"], mid, 0)
        if res.get("ok"):
            self.skipTest("nonce 0 happened to meet the target")
        self.assertFalse(res["ok"])
        self.assertIn("reason", res)

    def test_worker_report_updates_duty(self):
        mid, _ = self.registry.enroll("pi-a", attestation={
            "machine": "armv7l", "device_tree_model": "Raspberry Pi Zero"})
        self.registry.report(mid, {"duty_cycle": 0.5, "temp_c": 40})
        self.assertEqual(self.registry.member(mid)["duty_ok"], 1)
        self.registry.report(mid, {"duty_cycle": 0.95, "temp_c": 40})
        self.assertEqual(self.registry.member(mid)["duty_ok"], 0)


class DummyMiner:
    """Stands in for chain.miner.Miner in registry tests: builds a
    plausible header without touching the real chain DB."""

    address = "mft-dummy-address"

    def build_candidate(self, *a, **kw):
        return {"v": 1, "h": 1, "prev": "00" * 32,
                "mrkl": "11" * 32, "ts": int(time.time()),
                "bits": 16, "epoch": 0, "txs": []}


class AttestationTests(unittest.TestCase):
    def test_classify_sbc_markers(self):
        self.assertEqual(attestation.classify({
            "machine": "aarch64",
            "device_tree_model": "Raspberry Pi 5 Model B Rev 1.0"}), "sbc")
        self.assertEqual(attestation.classify({
            "machine": "armv7l", "thermal_zones": ["cpu-thermal"]}), "sbc")

    def test_classify_mobile_and_tablet(self):
        self.assertEqual(attestation.classify(
            {"machine": "aarch64", "client_ua_class": "mobile"}), "mobile")
        self.assertEqual(attestation.classify(
            {"machine": "x86_64", "client_ua_class": "tablet"}), "tablet")

    def test_classify_desktop(self):
        self.assertEqual(attestation.classify(
            {"machine": "x86_64", "cpuinfo_model": "Intel NUC"}), "desktop")

    def test_classify_ua(self):
        self.assertEqual(attestation.classify_ua(
            "Mozilla/5.0 (Linux; Android 14) AppleWebKit"), "mobile")
        self.assertEqual(attestation.classify_ua(
            "Mozilla/5.0 (iPad; CPU OS 17_0)"), "tablet")

    def test_collect_attestation_is_stable(self):
        a = attestation.collect_attestation(secret="s")
        b = attestation.collect_attestation(secret="s")
        for key in ("machine", "device_tree_model", "hostname"):
            self.assertEqual(a[key], b[key])
        self.assertIn("hmac", a)


class InviteTests(unittest.TestCase):
    """Onboarding: one-time invite tokens -> per-member bearer tokens, so
    a Pi owner joins with their own credentials and never touches the
    operator's shared cluster secret."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.registry = cluster_mod.ClusterRegistry(
            db_path=os.path.join(self._tmp.name, "cluster.db"))
        self.registry.set_miner(DummyMiner())

    def tearDown(self):
        self.registry.close()
        self._tmp.cleanup()

    def test_invite_redeem_lifecycle(self):
        inv = self.registry.create_invite(cluster_id="pi-cluster-a")
        self.assertIn("invite_token", inv)
        self.assertTrue(len(inv["invite_token"]) > 20)
        # Only the hash is stored, never the plaintext.
        rows = self.registry.invites()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("token_hash", rows[0])
        mid, member_token, member = self.registry.redeem_invite(
            inv["invite_token"], name="user-pi-zero",
            attestation={"machine": "armv7l",
                         "device_tree_model": "Raspberry Pi Zero 2 W"})
        self.assertEqual(member["device_class"], "sbc")
        self.assertEqual(member["cluster_id"], "pi-cluster-a")
        self.assertTrue(len(member_token) > 20)
        # The token verifies for its member...
        self.assertTrue(self.registry.verify_member_token(mid, member_token))
        # ...and for nobody else.
        self.assertFalse(self.registry.verify_member_token(mid, "wrong"))
        self.assertFalse(self.registry.verify_member_token("other",
                                                           member_token))

    def test_invite_is_single_use(self):
        inv = self.registry.create_invite(max_uses=1)
        mid, tok, _ = self.registry.redeem_invite(inv["invite_token"])
        with self.assertRaises(cluster_mod.ClusterLimitError):
            self.registry.redeem_invite(inv["invite_token"])
        # Multi-use invites honor their count.
        inv2 = self.registry.create_invite(max_uses=2)
        self.registry.redeem_invite(inv2["invite_token"])
        mid2, tok2, _ = self.registry.redeem_invite(inv2["invite_token"])
        with self.assertRaises(cluster_mod.ClusterLimitError):
            self.registry.redeem_invite(inv2["invite_token"])
        self.assertTrue(self.registry.verify_member_token(mid2, tok2))

    def test_unknown_invite_refused(self):
        with self.assertRaises(cluster_mod.ClusterLimitError):
            self.registry.redeem_invite("not-a-real-token")

    def test_expired_invite_refused(self):
        inv = self.registry.create_invite(ttl_s=-1000)  # clamped to 60s+? no
        # ttl_s is clamped to >= 60: simulate expiry by manipulating the
        # stored row directly.
        import hashlib
        with self.registry._lock:
            self.registry._conn.execute(
                "UPDATE invites SET expires_ts = 1")
            self.registry._conn.commit()
        with self.assertRaises(cluster_mod.ClusterLimitError):
            self.registry.redeem_invite(inv["invite_token"])

    def test_revoke_member_token(self):
        inv = self.registry.create_invite()
        mid, tok, _ = self.registry.redeem_invite(inv["invite_token"])
        self.assertTrue(self.registry.verify_member_token(mid, tok))
        self.registry.revoke_member_token(mid)
        self.assertFalse(self.registry.verify_member_token(mid, tok))

    def test_worker_bearer_auth_accepted_by_route(self):
        """The member token authenticates the worker endpoints without a
        session or the global secret."""
        import json as _json
        from api.routes import Router
        from data.db import connect as _db_connect
        inv = self.registry.create_invite()
        mid, tok, _ = self.registry.redeem_invite(
            inv["invite_token"],
            attestation={"machine": "armv7l",
                         "device_tree_model": "Raspberry Pi Zero 2 W"})
        router = Router()
        # Monkeypatch the singleton so the route uses THIS registry.
        import node.cluster as _cm
        old = _cm._REGISTRY
        _cm._REGISTRY = self.registry
        conn = _db_connect()
        try:
            class _RFile:
                def __init__(self, data):
                    self._data = data

                def read(self, n=-1):
                    return self._data

            class H:
                def __init__(self, headers, body=b""):
                    self.headers = headers
                    self._body = body
                    self.command = "POST"
                    self.path = "/api/node/cluster/report"
                    self.sent = None
                    self.rfile = _RFile(body)

                def send_response(self, code, msg=None):
                    self.sent = code

                def send_header(self, k, v):
                    pass

                def end_headers(self):
                    pass

                @property
                def wfile(self):
                    return self

                def write(self, data):
                    self.written = data

            os.environ.pop("MAFUTANI_CLUSTER_TOKEN", None)
            body = _json.dumps({"member_id": mid,
                                "telemetry": {"duty_cycle": 0.5,
                                              "temp_c": 40}}).encode()
            h = H({"X-Member-Id": mid, "X-Member-Token": tok,
                   "Content-Length": str(len(body))}, body)
            router._cluster_report(h)
            self.assertEqual(h.sent, 200)
            # Wrong token: indistinguishable from missing for callers.
            h2 = H({"X-Member-Id": mid, "X-Member-Token": "forged",
                    "Content-Length": str(len(body))}, body)
            router._cluster_report(h2)
            self.assertEqual(h2.sent, 404)
        finally:
            _cm._REGISTRY = old
            conn.close()


class MicroblockTests(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.registry = cluster_mod.ClusterRegistry(
            db_path=os.path.join(self._tmp.name, "cluster.db"))
        self.registry.set_miner(DummyMiner())
        self.worker = MicroBlockWorker(registry=self.registry,
                                       member_id="local-pi")

    def tearDown(self):
        self.registry.close()
        self._tmp.cleanup()

    def test_disabled_without_env_flag(self):
        old = os.environ.pop("MAFUTANI_MICROBLOCK_ENABLED", None)
        try:
            res = self.worker.run_once(rounds=100)
            self.assertFalse(res["ok"])
            self.assertIn("disabled", res["reason"])
        finally:
            if old:
                os.environ["MAFUTANI_MICROBLOCK_ENABLED"] = old

    def test_status_reports_idle_and_policy(self):
        st = self.worker.status()
        self.assertEqual(st["local"]["mode"], "IDLE")
        self.assertIn("policy", st)
        self.assertIn("sbc", st["policy"]["base_weights"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
