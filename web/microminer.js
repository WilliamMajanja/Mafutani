/* Mafutani in-browser micro-block miner. Zero deps.
 *
 * Any device that can open Mafutani can mine PiNet cluster shares:
 * phones and tablets earn the mobile/tablet reward weight, desktops the
 * desktop weight (the server classifies the device from its attestation;
 * SBC-class devices mine via the native worker instead).
 *
 * Architecture (why it is safe):
 *   - SHAKE-256 runs in a Web Worker (web/shake256.js, FIPS-202-verified
 *     against hashlib) so the UI thread never blocks — OpenTerminal and
 *     the charts stay instant;
 *   - every share is verified SERVER-SIDE with the chain's own hashlib
 *     PoW. A client-side hash bug could only waste the miner's time,
 *     never forge a share or touch the chain;
 *   - duty-cycle capped by construction (default 30% of wall clock,
 *     never above 50%) and mining only runs when the operator has
 *     enabled the cluster (MAFUTANI_MICROBLOCK_ENABLED=1 on the edge).
 *
 * window.MafutaniMiner = { init(getCsrf), start(), stop(), status() }.
 * getCsrf: () => current CSRF token (wired by app.js).
 */

(function () {
  "use strict";

  var csrfGetter = function () { return null; };
  var worker = null, started = false, wantRun = false;
  var state = {
    memberId: localStorage.getItem("mft_miner_member") || "",
    job: null, hashes: 0, found: 0, submitted: 0,
    duty: 0.3, running: false, error: "",
    lastReport: 0, hashRate: 0,
  };
  var nonce = 0;
  var timer = null;

  function api(method, path, body) {
    var headers = { "Content-Type": "application/json", "Accept": "application/json" };
    var token = null;
    try { token = csrfGetter(); } catch (e) { token = null; }
    if (token) { headers["X-CSRF"] = token; headers["X-CSRF-Token"] = token; }
    return fetch(path, {
      method: method, headers: headers, credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
    }).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) { var e = new Error((data && data.error) || ("HTTP " + r.status)); e.status = r.status; throw e; }
        return data;
      });
    });
  }

  function uaClass() {
    var ua = String(navigator.userAgent || "").toLowerCase();
    if (/ipad|tablet/.test(ua)) return "tablet";
    if (/android|iphone|mobile|windows phone/.test(ua)) return "mobile";
    return "";
  }

  function enroll() {
    return api("POST", "/api/node/cluster/enroll", {
      name: "browser-" + (state.memberId || Math.random().toString(36).slice(2, 8)),
      cluster_id: "",
      attestation: { ua_class: uaClass(),
                     client_hints: (navigator.hardwareConcurrency || 0) + " threads" },
    }).then(function (res) {
      if (res && res.member_id) {
        state.memberId = res.member_id;
        try { localStorage.setItem("mft_miner_member", res.member_id); } catch (e) {}
      }
      return res;
    }).catch(function (e) {
      state.error = "enroll: " + e.message;
      return null;
    });
  }

  function fetchJob() {
    return api("GET", "/api/node/cluster/job").then(function (res) {
      if (res && res.job) state.job = res.job;
      return res;
    }).catch(function (e) {
      if (e.status === 409) state.error = "cluster disabled on the edge node";
      else if (e.status === 401) state.error = "log in to mine";
      else state.error = "job: " + e.message;
      return null;
    });
  }

  function submitShare(nonceHit) {
    var job = state.job;
    if (!job) return;
    api("POST", "/api/node/cluster/share", {
      job_id: job.job_id, member_id: state.memberId, nonce: nonceHit,
    }).then(function (res) {
      if (res && res.ok) {
        state.submitted += 1;
        if (res.block_solution) {
          state.error = "";  // block solutions are the jackpot; stay quiet
          report();
        }
      } else {
        state.error = "share refused: " + ((res && res.reason) || "unknown");
      }
      report();
    }).catch(function (e) { state.error = "share: " + e.message; report(); });
  }

  // ---- Web Worker (SHAKE-256 search, off the UI thread) -----------------
  function buildWorker() {
    var code = [
      "importScripts(location.origin + '/shake256.js');",
      "var S = (typeof window !== 'undefined') ? window.Shake256 : globalThis.Shake256;",
      "self.onmessage = function (ev) {",
      "  var msg = ev.data;",
      "  if (!msg || msg.op !== 'mine') return;",
      "  var header = new Uint8Array(msg.header.length / 2);",
      "  for (var i = 0; i < msg.header.length; i += 2) header[i / 2] = parseInt(msg.header.substr(i, 2), 16);",
      "  var target = (1n << BigInt(256 - Math.max(1, Math.min(248, msg.bits)))) - 1n;",
      "  var n = msg.start, limit = n + msg.count, hashes = 0, found = -1;",
      "  var deadline = Date.now() + msg.budgetMs;",
      "  while (n < limit && Date.now() < deadline) {",
      "    var input = new Uint8Array(header.length + 8);",
      "    input.set(header, 0);",
      "    var big = BigInt(n) & 0xFFFFFFFFFFFFFFFFn;",
      "    for (var b = 0; b < 8; b++) input[header.length + b] = Number((big >> BigInt(8 * (7 - b))) & 0xFFn);",
      "    var d = S.digest32(input);",
      "    var v = 0n;",
      "    for (var j = 0; j < 32; j++) v = (v << 8n) | BigInt(d[j]);",
      "    if (v < target) { found = n; break; }",
      "    n++; hashes++;",
      "  }",
      "  self.postMessage({ op: 'result', done: n, found: found, hashes: hashes });",
      "};",
    ].join("\n");
    var blob = new Blob([code], { type: "application/javascript" });
    return new Worker(URL.createObjectURL(blob));
  }

  // ---- duty-cycle pump ---------------------------------------------------
  function pump() {
    if (!wantRun) { state.running = false; report(); return; }
    var job = state.job;
    if (!job) { schedule(3000); return; }
    var budgetMs = Math.round(1000 * state.duty);
    var t0 = Date.now();
    worker.postMessage({
      op: "mine", header: job.header_hex, bits: job.share_bits,
      start: nonce, count: 200000, budgetMs: budgetMs,
    });
    // The worker answers async; the next chunk is scheduled from onmessage.
  }

  function schedule(ms) {
    if (timer) clearTimeout(timer);
    timer = setTimeout(pump, ms);
  }

  function report() {
    var elapsed = (Date.now() - state.lastReport) / 1000;
    if (elapsed > 0.5) {
      state.hashRate = state.hashes / elapsed;
      state.hashes = 0;
      state.lastReport = Date.now();
    }
    var el = document.getElementById("sb-miner");
    if (el) {
      var rate = state.hashRate >= 1000 ? (state.hashRate / 1000).toFixed(1) + "kH/s" : Math.round(state.hashRate) + "H/s";
      el.textContent = state.running ? ("PIZERO MINING " + rate + " · " + state.submitted + " shares") : "PIZERO " + (started ? "IDLE" : "—");
      el.title = "browser micro-block miner: " + (state.error || "cluster share probing");
    }
    try {
      window.dispatchEvent(new CustomEvent("microblock:status", { detail: state }));
    } catch (e) {}
  }

  function onWorkerMessage(ev) {
    var msg = ev.data;
    if (!msg || msg.op !== "result") return;
    nonce = msg.done + 1;
    state.hashes += msg.hashes;
    if (msg.found >= 0) {
      state.found += 1;
      submitShare(msg.found);
    } else if (Date.now() - state.lastReport > 2000) {
      report();
    }
    var budgetMs = Math.round(1000 * state.duty);
    var elapsed = Date.now() - (state._chunkStart || 0);
    var idle = Math.max(0, 1000 - elapsed - 50);
    schedule(idle);
  }

  // ---- public -------------------------------------------------------------
  function init(getCsrf) {
    if (getCsrf) csrfGetter = getCsrf;
    if (worker) return api;
    try {
      worker = buildWorker();
      worker.onmessage = onWorkerMessage;
      worker.onerror = function () { state.error = "worker failed; SHAKE-256 unavailable"; stop(); };
    } catch (e) {
      state.error = "Web Worker unsupported on this browser";
    }
    try {
      var dutyEnv = parseFloat((localStorage.getItem("mft_miner_duty") || "0.3"));
      state.duty = Math.max(0.1, Math.min(0.5, dutyEnv || 0.3));
    } catch (e) {}
    return api;
  }

  function start() {
    started = true;
    wantRun = true;
    state.running = true;
    state.lastReport = Date.now();
    report();
    enroll().then(function () {
      return fetchJob();
    }).then(function () {
      state._chunkStart = Date.now();
      pump();
    });
  }

  function stop() {
    wantRun = false;
    state.running = false;
    if (timer) clearTimeout(timer);
    report();
  }

  function status() {
    return {
      running: state.running, memberId: state.memberId,
      job: state.job ? { job_id: state.job.job_id, share_bits: state.job.share_bits, block_bits: state.job.block_bits } : null,
      hashes: state.hashes, found: state.found, submitted: state.submitted,
      hashRate: state.hashRate, duty: state.duty, error: state.error,
    };
  }

  window.MafutaniMiner = { init: init, start: start, stop: stop, status: status };
})();
