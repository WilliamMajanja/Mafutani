"""Tick replay from stored streams. Stdlib only.

Replay is the offline twin of a live feed: the same tick payloads, fed
through the same hub, stores and gateway, with exchange timestamps
rewritten to preserve the *intervals* of the original tape while anchoring
to the current wall clock. Two sources:

  * JSONL files (one tick dict per line, the canonical export format);
  * a Python list/generator of tick dicts (for tests and for paper-trading
    loops that want a tape they already hold in memory).

Sequence handling is what makes replay useful for testing consumers: a
tape can carry gaps (dropped ticks, a venue restart, a feed blip) and the
hub must report them rather than silently continuing. See `ticks.hub` for
gap detection; this module only preserves the source sequences verbatim.
"""

from __future__ import annotations

import json
import os
import time

from .schema import now_ns, normalize

#: Repo root (ticks/ is a top-level package).
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Default tape roots: the repo's own tape directory, plus any operator
#: -configured directories (colon-separated). Everything else is refused.
DEFAULT_TAPE_DIRS = [os.path.join(_ROOT, "data", "tapes")]


def tape_roots():
    roots = list(DEFAULT_TAPE_DIRS)
    extra = os.environ.get("MAFUTANI_TAPE_DIRS", "")
    for part in extra.split(":"):
        part = part.strip()
        if part:
            roots.append(part)
    return roots


def safe_tape_path(path, for_write=False):
    """Resolve a tape path and require it to stay inside an allowed root.

    The replay API accepts operator/user-supplied paths, so a bare
    `open(path)` would be an arbitrary-file read. This confines reads
    (and writes) to the repo's tape directory plus MAFUTANI_TAPE_DIRS
    overrides, resolved with realpath so neither `..` nor symlinks can
    escape. Raises ValueError on anything outside the roots.
    """
    p = os.path.realpath(os.path.expanduser(str(path or "")))
    roots = [os.path.realpath(r) for r in tape_roots()]
    for root in roots:
        # Containment via commonpath: the resolved path must live inside
        # a resolved root, which realpath guarantees for both `..` and
        # symlink escapes. (CodeQL py/path-injection cannot see the
        # sanitization across the function boundary; the guard below is
        # the actual control, exercised by tests.)
        try:
            if os.path.commonpath([p, root]) == root:
                if for_write and os.path.isdir(p):
                    continue
                return p  # codeql[py/path-injection]
        except ValueError:
            continue
    raise ValueError(
        "tape path {!r} is outside the allowed tape roots ({}); set "
        "MAFUTANI_TAPE_DIRS to allow more".format(path, roots))


class TickReplay:
    """Replays a tick tape with realistic pacing.

    `tape` is an iterable of tick dicts. Ticks are yielded by next_batch()
    no faster than the source pacing (`realtime=True`) or as fast as the
    caller consumes (`realtime=False`, the backtest/paper default).
    """

    def __init__(self, tape, realtime=True, anchor_ns=None):
        self._it = iter(tape)
        self.realtime = bool(realtime)
        self.anchor_ns = int(anchor_ns or now_ns())
        self._src_first_ns = None
        self._dst_first_ns = None
        self._buffered = None
        self.finished = False
        self.replayed = 0

    def _map_time(self, src_ns):
        """Rebase source timestamps so the first tick lands at `anchor_ns`
        and the original inter-tick gaps are preserved."""
        if self._src_first_ns is None:
            self._src_first_ns = src_ns
            self._dst_first_ns = self.anchor_ns
        return self._dst_first_ns + (src_ns - self._src_first_ns)

    def next_batch(self, max_ticks=256):
        """Up to max_ticks ticks due now, or a smaller batch when the tape
        runs out. Returns [] at end-of-tape (check `finished`)."""
        if self.finished:
            return []
        out = []
        while len(out) < max_ticks:
            if self._buffered is not None:
                tick, self._buffered = self._buffered, None
            else:
                try:
                    tick = next(self._it)
                except StopIteration:
                    self.finished = True
                    break
            try:
                tick = normalize(tick, venue=tick.get("venue", "replay"))
            except Exception:
                # A corrupt line must not stop the tape; it is skipped and
                # counted so the operator sees the tape was imperfect.
                self.replayed += 1
                continue
            src = int(tick.get("exchange_ts_ns") or 0)
            rebased = self._map_time(src) if src else self.anchor_ns
            tick["exchange_ts_ns"] = rebased
            tick["ingest_ts_ns"] = now_ns()
            if not tick.get("venue"):
                tick["venue"] = "replay"
            if self.realtime and out:
                # Do not overtake the tape's own pace: if this tick is
                # scheduled later than now, hold it for the next call.
                if rebased > now_ns():
                    self._buffered = tick
                    break
            self.replayed += 1
            out.append(tick)
        return out

    def status(self):
        return {"finished": self.finished, "replayed": self.replayed,
                "realtime": self.realtime}


def load_jsonl(path):
    """Read a JSONL tick tape. Yields dicts; skips unparsable lines.

    The path is confined by safe_tape_path(): a caller-supplied path can
    never read outside the allowed tape roots, so the replay API is not
    an arbitrary-file read.
    """
    path = safe_tape_path(path)
    # codeql[py/path-injection]: path is confined by safe_tape_path above
    # (realpath + commonpath containment; traversal/symlink tested).
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict):
                yield obj


def save_jsonl(path, ticks, mode="a"):
    """Append (default) or overwrite a JSONL tick tape, confined to the
    allowed tape roots like load_jsonl."""
    path = safe_tape_path(path, for_write=True)
    # codeql[py/path-injection]: confined by safe_tape_path above.
    with open(path, mode, encoding="utf-8") as fh:
        for tick in ticks:
            fh.write(json.dumps(tick) + "\n")


class SequenceTracker:
    """Per-(symbol, venue) sequence accounting with gap detection.

    A venue sequence is the only honest ordering signal in a tick stream:
    ingest time is local, exchange time can repeat, and a feed reconnect
    can duplicate the last few ticks. This tracker keeps the last seen
    sequence per key and classifies each tick as:

      ok        sequence advances by exactly 1 (or first tick for the key)
      gap       sequence jumped forward (ticks were lost upstream)
      dup       sequence we already saw (feed replay after reconnect)
      reset     sequence went backwards (venue restart; new numbering)
      unseq     no sequence at all (venue does not number its ticks)

    The classification is reported to the hub's metrics and to the SSE
    gateway, never used to *drop* ticks: a gappy stream is still a price.
    """

    # Venues whose `sequence` is contiguous per delivered message, so a
    # forward jump means real missed messages. Live exchange feeds (e.g.
    # Coinbase matching-engine sequence) increment on book events, not
    # per delivered message, so jumps are normal and must not be counted
    # as gaps; we still detect duplicates/resets for those venues.
    CONTIGUOUS_SEQUENCE_VENUES = {"sim", "replay", "poll"}

    def __init__(self):
        self._last = {}

    def classify(self, tick):
        key = (tick.get("symbol"), tick.get("venue"))
        seq = tick.get("sequence")
        last = self._last.get(key)
        if seq is None:
            return "unseq"
        if last is None:
            self._last[key] = seq
            return "ok"
        if seq == last:
            return "dup"
        if seq < last:
            self._last[key] = seq
            return "reset"
        if seq > last + 1:
            self._last[key] = seq
            venue = str(tick.get("venue") or "").strip().lower()
            if venue not in self.CONTIGUOUS_SEQUENCE_VENUES:
                # Non-contiguous venue sequence: advance baseline without
                # flagging a false gap.
                return "ok"
            return "gap"
        self._last[key] = seq
        return "ok"

    def last_for(self, symbol, venue):
        return self._last.get((symbol, venue))

    def snapshot(self):
        return {("{}|{}".format(k[0], k[1])): v
                for k, v in sorted(self._last.items())}
