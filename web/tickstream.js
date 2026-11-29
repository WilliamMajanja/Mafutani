/* Mafutani TickStream client. Zero deps: WebSocket + EventSource + rAF.
 *
 * High-frequency tick rendering path. Pairs the edge node's stream
 * gateway (/ws/ticks, /stream/ticks) with a requestAnimationFrame batcher
 * and per-symbol ring buffers, so the UI paints at most once per frame no
 * matter how many ticks arrive, and slow clients can never fall behind
 * an unbounded backlog.
 *
 * Modes (shown in the status bar):
 *   LIVE      WebSocket (or SSE) connected to a local edge daemon
 *   REPLAY    the edge daemon is replaying a tick tape
 *   DEGRADED  no local daemon (e.g. hosted/Netlify build): the app keeps
 *             its existing /api/quotes polling; ticks/sec is null
 *   OFFLINE   not yet connected / reconnecting
 *
 * window.TickStream = { init(onTick), subscribe(syms), unsubscribe(syms),
 *                       series(sym), status(), setStreamUrl(url) }.
 */
"use strict";
window.TickStream = (function () {
  var RING = 600;                 // ticks kept per symbol
  var pending = {};               // symbol -> newest pending tick
  var series = {};                // symbol -> ring buffer of ticks
  var frameQueued = false;
  var status = { mode: "CONNECTING", transport: null, ticksPerSec: 0,
                 latencyMs: null, lastSeq: null, engine: null, npu: null,
                 microblock: null, reconnects: 0 };
  var listeners = [];
  var ws = null, es = null, url = null;
  // Browser<->node clock offset (ms), estimated from status frames so
  // the client-side latency fallback is not polluted by clock skew.
  var clockOffset = 0;
  var tps = { count: 0, windowStart: Date.now() };
  var started = false;  // transports start once per page load

  function streamUrl() {
    if (url) return url;
    try { url = localStorage.getItem("mafutani_stream_url") || ""; } catch (e) {}
    return url || "";
  }

  function base() { return streamUrl() || (location.protocol + "//" + location.host); }

  function setStatus(patch) {
    for (var k in patch) { if (Object.prototype.hasOwnProperty.call(patch, k)) status[k] = patch[k]; }
    renderStatusBar();
    notify({ type: "status", status: status });
  }

  function onTick(fn) {
    if (typeof fn !== "function") return null;
    listeners.push(fn);
    return function () {
      var i = listeners.indexOf(fn);
      if (i >= 0) listeners.splice(i, 1);
    };
  }
  function notify(ev) { for (var i = 0; i < listeners.length; i++) { try { listeners[i](ev); } catch (e) {} } }

  // ---- rAF batcher -----------------------------------------------------
  function queueTick(tick) {
    if (!tick || !tick.symbol) return;
    pending[tick.symbol] = tick;
    if (!frameQueued) {
      frameQueued = true;
      try { requestAnimationFrame(flush); } catch (e) { setTimeout(flush, 16); }
    }
  }

  function flush() {
    frameQueued = false;
    var syms = Object.keys(pending);
    for (var i = 0; i < syms.length; i++) {
      var s = syms[i], t = pending[s];
      var buf = series[s] || (series[s] = []);
      if (buf.length >= RING) buf.shift();
      buf.push(t);
      notify({ type: "tick", tick: t, symbol: s });
    }
    pending = {};
    tps.count += syms.length;
    var now = Date.now();
    if (now - tps.windowStart >= 1000) {
      status.ticksPerSec = Math.round(tps.count * 1000 / (now - tps.windowStart));
      tps.count = 0; tps.windowStart = now;
      renderStatusBar();
    }
  }

  function measureLatency(tick) {
    if (tick && tick.ingest_ts_ns && status.latencyMs == null) {
      var ingestMs = Math.floor(tick.ingest_ts_ns / 1e6);
      if (ingestMs > 0) {
        var lat = Date.now() - ingestMs + clockOffset;
        status.latencyMs = Math.max(0, Math.round(lat));
      }
    }
    if (tick && tick.sequence != null) status.lastSeq = tick.sequence;
  }

  // ---- status bar ------------------------------------------------------
  function el(id) { return document.getElementById(id); }
  function setText(id, text, cls) {
    var node = el(id);
    if (!node) return;
    node.textContent = text;
    if (cls) { node.classList.remove("ok", "warn", "bad"); node.classList.add(cls); }
  }
  function renderStatusBar() {
    setText("sb-stream", "STREAM " + status.mode, status.mode === "LIVE" ? "ok" : (status.mode === "DEGRADED" || status.mode === "CONNECTING" ? "warn" : "bad"));
    setText("sb-tps", status.mode === "DEGRADED" ? "polling" : (status.ticksPerSec + " t/s"), "");
    setText("sb-latency", status.latencyMs == null ? "— ms" : status.latencyMs + " ms",
      // Ergonomics: latency is colored so the operator can feel the
      // feed at a glance -- green <50ms, amber <250ms, red above.
      status.latencyMs == null ? "" :
        (status.latencyMs < 50 ? "ok" : (status.latencyMs < 250 ? "warn" : "bad")));
    setText("sb-engine", "NAUTILUS " + (status.engine || "—"), "");
    setText("sb-npu", "NPU " + (status.npu || "—"), status.npu === "HAILO-10H ONLINE" ? "ok" : "");
    setText("sb-miner", "PIZERO " + (status.microblock || "—"), "");
  }

  function applyStreamStatus(st) {
    if (!st) return;
    var stream = st.stream || {};
    var hub = stream.hub || {};
    if (st.enabled === false || (stream.mode === "OFFLINE")) {
      // The daemon exists but the engine is off: honest OFFLINE.
    }
    status.mode = stream.mode || status.mode;
    status.engine = (stream.mode === "OFFLINE") ? "—" : "PAPER";
    status.npu = (st.npu && st.npu.mode) ? (st.npu.mode === "HAILO-10H ONLINE" ? "HAILO-10H" : (st.npu.mode === "WORKER OFFLINE" ? "WORKER-OFF" : "CPU-FB")) : null;
    var mb = st.microblock && st.microblock.local;
    status.microblock = mb ? mb.mode : null;
    if (hub.ticks_per_second != null) status.ticksPerSec = hub.ticks_per_second;
    // Latency: the server-measured ingest->delivery average is always
    // preferred -- it has no clock-skew component. The client-side
    // per-tick measure is only a fallback and is corrected for the
    // browser<->node clock offset measured here.
    if (st.ts) {
      var skew = st.ts * 1000 - Date.now();
      if (Math.abs(skew) < 300000) clockOffset = skew;
    }
    if (hub.avg_latency_ms != null) status.latencyMs = hub.avg_latency_ms;
    renderStatusBar();
  }

  // ---- message handling ------------------------------------------------
  function handleMsg(msg) {
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "tick") {
      measureLatency(msg.tick);
      queueTick(msg.tick);
    } else if (msg.type === "status") {
      applyStreamStatus(msg.status);
    }
  }

  function subscribe(syms) {
    syms = (syms || []).map(function (s) { return String(s).toUpperCase(); });
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ op: "subscribe", symbols: syms }));
  }
  function unsubscribe(syms) {
    syms = (syms || []).map(function (s) { return String(s).toUpperCase(); });
    if (ws && ws.readyState === 1) ws.send(JSON.stringify({ op: "unsubscribe", symbols: syms }));
  }

  // ---- WebSocket transport ----------------------------------------------
  function wsURL() {
    var b = base();
    var proto = b.indexOf("https:") === 0 ? "wss:" : "ws:";
    return proto + "//" + b.split("//")[1] + "/ws/ticks";
  }

  function connectWS() {
    var sock;
    try { sock = new WebSocket(wsURL()); } catch (e) { fallbackSSE(); return; }
    ws = sock;
    sock.onopen = function () {
      setStatus({ mode: "LIVE", transport: "websocket" });
      if (es) { try { es.close(); } catch (e) {} es = null; }
    };
    sock.onmessage = function (ev) {
      try { handleMsg(JSON.parse(ev.data)); } catch (e) {}
    };
    sock.onclose = function () {
      if (ws !== sock) return;
      ws = null;
      status.reconnects += 1;
      fallbackSSE();
    };
    sock.onerror = function () { /* onclose follows */ };
  }

  function fallbackSSE() {
    if (es) return;
    var b = base() + "/stream/ticks";
    try {
      es = new EventSource(b);
    } catch (e) { degrade(); return; }
    es.onopen = function () { setStatus({ mode: "LIVE", transport: "sse" }); };
    es.onmessage = function (ev) {
      try { handleMsg(JSON.parse(ev.data)); } catch (e) {}
    };
    es.onerror = function () {
      try { es.close(); } catch (e) {}
      es = null;
      status.reconnects += 1;
      degrade();
    };
  }

  function degrade() {
    // No local edge daemon (hosted/Netlify build, or daemon down): the
    // app's existing /api/quotes polling continues to drive the tape.
    setStatus({ mode: "DEGRADED", transport: null, ticksPerSec: null });
    // Retry the upgrade path on a fast cadence: an edge restart should
    // self-heal in seconds, not minutes.
    setTimeout(function () { if (status.mode === "DEGRADED") connectWS(); }, 5000);
  }

  function init(listener) {
    var detach = onTick(listener);
    renderStatusBar();
    // Transports start once per page load; later init() calls (one per
    // page navigation in the SPA) only attach their tick listener.
    if (!started) {
      started = true;
      // Probe the stream status endpoint first: it tells us authoritatively
      // whether the tick engine exists here before we open a socket, and
      // (on hosted deployments) where the operator's edge daemon lives.
      fetch(base() + "/api/stream/status", { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (st) {
          if (st && st.edge_stream_url) {
            // Hosted/remote edge: the operator configured the stream
            // daemon URL (e.g. a tailnet HTTPS endpoint). Use it.
            try {
              localStorage.setItem("mafutani_stream_url", st.edge_stream_url);
            } catch (e) {}
            url = st.edge_stream_url;
          }
          if (st && st.enabled === false && !url) { degrade(); return; }
          applyStreamStatus(st);
          connectWS();
        })
        .catch(function () { connectWS(); });
      // Keep refreshing engine/NPU/microblock telemetry every 15s.
      setInterval(function () {
        if (status.mode === "DEGRADED") return;
        fetch(base() + "/api/stream/status", { credentials: "same-origin" })
          .then(function (r) { return r.json(); })
          .then(applyStreamStatus)
          .catch(function () {});
      }, 15000);
    }
    return {
      onTick: onTick, subscribe: subscribe, unsubscribe: unsubscribe,
      detach: detach,
      series: function (sym) { return series[String(sym).toUpperCase()] || []; },
      status: function () { return status; },
      setStreamUrl: function (u) {
        try { localStorage.setItem("mafutani_stream_url", u || ""); } catch (e) {}
        url = u || "";
        location.reload();
      }
    };
  }

  return { init: init, onTick: onTick, subscribe: subscribe,
           unsubscribe: unsubscribe, status: function () { return status; },
           series: function (s) { return series[String(s).toUpperCase()] || []; },
           setStreamUrl: function (u) {
             try { localStorage.setItem("mafutani_stream_url", u || ""); } catch (e) {}
             url = u || ""; location.reload();
           } };
})();
