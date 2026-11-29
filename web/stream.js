/* Mafutani Live Stream page — the Bloomberg-beating tick wall.
 * Zero deps: DOM + canvas + window.TickStream events.
 *
 * window.MafutaniStream = { render(view, onTick) }
 *   view    the #view element to fill
 *   onTick  called (q, prev) for every tick the app's stream hook sees
 *
 * Layout:
 *   [ header metrics strip ]   tps · latency · last seq · reconnects · source
 *   [ per-symbol board ]       top-of-book, flash, spread bps, sparkline
 *   [ the scroll ]             monospace tick log, newest first, pause/clear
 *
 * The scroll appends DOM nodes (capped at 400) so the page never pays a
 * full re-render per tick; sparklines redraw at 2 Hz off the client's
 * ring-buffered series. Everything on screen is real: every number came
 * over the wire, and the source + latency basis is printed honestly.
 */
"use strict";
window.MafutaniStream = (function () {
  var el = {};
  var log = [];           // [{ts, q, prev, dir}]
  var paused = false;
  var lastSpark = 0;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(x, d) {
    if (x == null || x === "" || !isFinite(x)) return "—";
    var n = Number(x);
    if (d === undefined) {
      d = Math.abs(n) >= 1000 ? 2 : (Math.abs(n) >= 1 ? 4 : 6);
    }
    return n.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function fmtTime(ts) {
    try { return new Date(ts).toISOString().slice(11, 19); } catch (e) { return "--:--:--"; }
  }
  function flash(prev, q) {
    var pl = prev ? (prev.last != null ? prev.last : prev.ask) : null;
    var l = q.last != null ? q.last : q.ask;
    if (pl == null || l == null || pl === l) return "";
    return l > pl ? "up" : "down";
  }

  // ---- per-symbol board ------------------------------------------------
  function boardCell(sym, q, series) {
    var dir = flash(el.prevs[sym], q);
    var last = q.last != null ? q.last : q.ask;
    var spread = (q.bid > 0 && q.ask > 0 && last > 0)
      ? ((q.ask - q.bid) / last * 10000) : null;
    // Provenance: synthetic/simulated quotes carry a visible marker so a
    // fake tape can never masquerade as market data on this page.
    var sim = (q.source === "synthetic" || q.venue === "sim")
      ? " <span class='sim-mark' title='synthetic/simulated'>·sim</span>" : "";
    return "<div class='stream-sym' data-sym='" + esc(sym) + "'>" +
      "<div class='stream-sym-head'><b>" + esc(sym) + "</b>" +
      "<span class='stream-last " + dir + "'>" + num(last) + sim + "</span></div>" +
      "<div class='stream-sym-sub'>" +
      "bid <b>" + num(q.bid) + "</b> · ask <b>" + num(q.ask) + "</b>" +
      (spread != null ? " · <span class='stream-spread'>" + spread.toFixed(1) + " bps</span>" : "") +
      "</div>" +
      "<canvas class='stream-spark' width='150' height='34' data-sym='" + esc(sym) + "'></canvas>" +
      "</div>";
  }

  function drawSparks() {
    var canvases = el.board.querySelectorAll("canvas.stream-spark");
    for (var i = 0; i < canvases.length; i++) {
      var cv = canvases[i];
      var series = window.TickStream ? window.TickStream.series(cv.getAttribute("data-sym")) : [];
      var ctx = cv.getContext("2d");
      ctx.clearRect(0, 0, cv.width, cv.height);
      if (series.length < 2) continue;
      var sample = series.slice(-80);
      var lo = Infinity, hi = -Infinity;
      for (var j = 0; j < sample.length; j++) {
        var p = sample[j].last != null ? sample[j].last : sample[j].ask;
        if (p != null && p > 0) { if (p < lo) lo = p; if (p > hi) hi = p; }
      }
      if (!isFinite(lo) || hi - lo <= 0) continue;
      var W = cv.width, H = cv.height, pad = 3;
      ctx.strokeStyle = "#2bffa3";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      for (j = 0; j < sample.length; j++) {
        var px = sample[j].last != null ? sample[j].last : sample[j].ask;
        if (px == null || px <= 0) continue;
        var x = pad + (j / (sample.length - 1)) * (W - 2 * pad);
        var y = H - pad - ((px - lo) / (hi - lo)) * (H - 2 * pad);
        if (j === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
  }

  function renderBoard() {
    var html = "";
    var syms = Object.keys(el.quotes()).sort();
    for (var i = 0; i < syms.length; i++) {
      var sym = syms[i];
      html += boardCell(sym, el.quotes()[sym],
                        window.TickStream ? window.TickStream.series(sym) : []);
    }
    el.board.innerHTML = html || "<p class='stream-empty'>waiting for the stream…</p>";
    drawSparks();
  }

  // ---- the scroll --------------------------------------------------------
  function logRow(entry) {
    var q = entry.q, prev = entry.prev;
    var last = q.last != null ? q.last : q.ask;
    var pl = prev ? (prev.last != null ? prev.last : prev.ask) : null;
    var cls = (pl != null && last != null && last !== pl)
      ? (last > pl ? "stream-up" : "stream-down") : "";
    var vol = q.volume != null ? q.volume : 0;
    return "<div class='stream-line " + cls + "'>" +
      "<span class='stream-t'>" + fmtTime(entry.ts) + "</span>" +
      "<span class='stream-venue'>" + esc(q.venue || "—") + "</span>" +
      "<span class='stream-sym'>" + esc(q.symbol) + "</span>" +
      "<span class='stream-px'>" + num(last) + "</span>" +
      "<span class='stream-vol'>" + num(vol, 4) + "</span>" +
      (q.sequence != null ? "<span class='stream-seq'>#" + q.sequence + "</span>" : "") +
      "</div>";
  }

  function appendLog(q, prev) {
    log.unshift({ ts: Date.now(), q: q, prev: prev });
    if (log.length > 400) log.pop();
    if (paused) { el.logPaused.textContent = "PAUSED (" + log.length + " buffered)"; return; }
    var node = document.createElement("div");
    node.innerHTML = logRow(log[0]);
    var first = node.firstChild;
    el.log.insertBefore(first, el.log.firstChild);
    while (el.log.children.length > 400) el.log.removeChild(el.log.lastChild);
  }

  function replayLog() {
    el.log.innerHTML = log.map(logRow).join("");
  }

  // ---- metrics strip -------------------------------------------------------
  function updateMetrics() {
    var st = window.TickStream ? window.TickStream.status() : {};
    el.metricMode.textContent = st.mode || "—";
    el.metricMode.className = "metric-v " + (st.mode === "LIVE" ? "ok" : (st.mode === "DEGRADED" ? "warn" : "bad"));
    el.metricTps.textContent = st.ticksPerSec != null ? Math.round(st.ticksPerSec) + " t/s" : "—";
    el.metricLat.textContent = st.latencyMs != null ? st.latencyMs + " ms" : "—";
    var latCls = "bad";
    if (st.latencyMs != null && st.latencyMs < 50) latCls = "ok";
    else if (st.latencyMs != null && st.latencyMs < 250) latCls = "warn";
    el.metricLat.className = "metric-v " + latCls;
    el.metricSeq.textContent = st.lastSeq != null ? "#" + st.lastSeq : "—";
    el.metricSrc.textContent = st.transport || (st.mode === "DEGRADED" ? "polling" : "—");
  }

  // ---- public ----------------------------------------------------------------
  function render(view, getQuotes) {
    el.view = view;
    el.quotes = getQuotes || function () { return {}; };
    el.prevs = {};
    view.innerHTML =
      "<style>" +
      ".stream-page{display:flex;flex-direction:column;gap:10px;font-family:ui-monospace,Menlo,Consolas,monospace}" +
      ".stream-metrics{display:flex;gap:14px;flex-wrap:wrap;padding:8px 12px;background:#071018;border:1px solid #14242f;border-radius:6px;color:#7d93a1}" +
      ".stream-metrics b{color:#c8d4cf}" +
      ".metric-v.ok{color:#2bffa3}.metric-v.warn{color:#ffb020}.metric-v.bad{color:#ff5470}" +
      ".stream-board{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:8px}" +
      ".stream-sym{background:#071018;border:1px solid #14242f;border-radius:6px;padding:8px 10px}" +
      ".stream-sym-head{display:flex;justify-content:space-between;align-items:baseline}" +
      ".stream-sym-head b{color:#c8d4cf}.stream-last{font-weight:700}" +
      ".stream-last.up{color:#2bffa3}.stream-last.down{color:#ff5470}" +
      ".sim-mark{color:#ffb020;font-size:10px;font-weight:400}" +
      ".stream-sym-sub{font-size:11px;color:#7d93a1;margin:2px 0 4px}" +
      ".stream-sym-sub b{color:#aab8c0}" +
      ".stream-spread{color:#ffb020}" +
      ".stream-spark{display:block;width:100%;height:34px}" +
      ".stream-scroll{background:#020507;border:1px solid #14242f;border-radius:6px;height:44vh;overflow-y:auto;padding:6px 0}" +
      ".stream-line{display:flex;gap:10px;padding:1px 12px;font-size:12px;color:#7d93a1;white-space:nowrap}" +
      ".stream-line.stream-up{color:#2bffa3}.stream-line.stream-down{color:#ff5470}" +
      ".stream-line .stream-t{color:#40525c}.stream-line .stream-venue{color:#5d7280;min-width:60px}" +
      ".stream-line .stream-sym{min-width:70px;font-weight:700}.stream-line .stream-px{min-width:100px;text-align:right}" +
      ".stream-line .stream-vol{min-width:70px;text-align:right;color:#40525c}" +
      ".stream-line .stream-seq{color:#40525c;font-size:10px}" +
      ".stream-tools{display:flex;gap:10px;align-items:center}" +
      ".stream-tools button{background:#0d1a23;color:#7d93a1;border:1px solid #1d303c;border-radius:4px;padding:4px 12px;cursor:pointer}" +
      ".stream-empty{color:#40525c;padding:12px}" +
      ".stream-note{font-size:11px;color:#40525c}" +
      "</style>" +
      "<div class='stream-page'>" +
      "<div class='stream-metrics'>" +
      "<span>STREAM <b id='sm-mode' class='metric-v'>—</b></span>" +
      "<span>throughput <b id='sm-tps' class='metric-v'>—</b></span>" +
      "<span>latency <b id='sm-lat' class='metric-v'>—</b></span>" +
      "<span>last seq <b id='sm-seq' class='metric-v'>—</b></span>" +
      "<span>transport <b id='sm-src' class='metric-v'>—</b></span>" +
      "<span class='stream-note' style='margin-left:auto'>every number crossed the wire; latency is client-measured end-to-end</span>" +
      "</div>" +
      "<div id='sm-board' class='stream-board'></div>" +
      "<div class='stream-tools'>" +
      "<b style='color:#7d93a1'>THE SCROLL</b>" +
      "<button id='sm-pause'>pause</button>" +
      "<button id='sm-clear'>clear</button>" +
      "<span id='sm-paused' class='stream-note'></span>" +
      "<span class='stream-note' style='margin-left:auto'>advisory display only — never execution input</span>" +
      "</div>" +
      "<div id='sm-log' class='stream-scroll'></div>" +
      "</div>";
    el.board = view.querySelector("#sm-board");
    el.log = view.querySelector("#sm-log");
    el.metricMode = view.querySelector("#sm-mode");
    el.metricTps = view.querySelector("#sm-tps");
    el.metricLat = view.querySelector("#sm-lat");
    el.metricSeq = view.querySelector("#sm-seq");
    el.metricSrc = view.querySelector("#sm-src");
    el.logPaused = view.querySelector("#sm-paused");
    var pauseBtn = view.querySelector("#sm-pause");
    pauseBtn.onclick = function () {
      paused = !paused;
      pauseBtn.textContent = paused ? "resume" : "pause";
      el.logPaused.textContent = paused ? "PAUSED (" + log.length + " buffered)" : "";
      if (!paused) replayLog();
    };
    view.querySelector("#sm-clear").onclick = function () {
      log = [];
      el.log.innerHTML = "";
    };
    log = [];
    updateMetrics();
    renderBoard();
    return {
      onTick: function (q, prev) {
        if (!q || !q.symbol) return;
        el.prevs[q.symbol] = q;
        appendLog(q, prev);
        if (!paused) renderBoard();
      },
      tick: function (intervalMs) {
        updateMetrics();
        drawSparks();
      },
      board: renderBoard,
    };
  }

  return { render: render };
})();
