/* Mafutani CTA SPA. Zero deps: fetch + EventSource + hash router. */
"use strict";
(function () {
  var csrfToken = null;
  var state = { me: null, quotes: {}, sse: null };

  // No instrument name is hardcoded anywhere in the UI, and no page
  // auto-picks one either: a page with no explicit symbol asks for one
  // instead of silently opening on whatever is most liquid. The only
  // persistent default is a symbol the OPERATOR explicitly typed or
  // selected (mafutani_chosen_symbol), which is the user's own choice,
  // not a hardcode.
  function defaultSymbol() {
    var chosen = null;
    try { chosen = localStorage.getItem("mafutani_chosen_symbol"); } catch (e) {}
    return chosen || "";
  }

  function rememberSymbol(sym) {
    // Explicit user choice only: called from input handlers, never from
    // page render paths.
    if (!sym) return;
    try {
      localStorage.setItem("mafutani_chosen_symbol",
                           String(sym).trim().toUpperCase());
    } catch (e) {}
  }

  function applyTheme(name) {
    if (!name || name === "terminal") {
      document.documentElement.removeAttribute("data-theme");
    } else {
      document.documentElement.setAttribute("data-theme", name);
    }
  }
  try { applyTheme(localStorage.getItem("mafutani_theme") || "terminal"); } catch (e) {}

  // ---- Toast notifications ----
  function toast(msg, type) {
    type = type || "info";
    var container = document.getElementById("toast-container");
    if (!container) {
      container = document.createElement("div");
      container.id = "toast-container";
      container.className = "toast-container";
      document.body.appendChild(container);
    }
    var el = document.createElement("div");
    el.className = "toast " + type;
    el.textContent = msg;
    el.addEventListener("click", function () { removeToast(el); });
    container.appendChild(el);
    setTimeout(function () { removeToast(el); }, 4000);
  }
  function removeToast(el) {
    if (!el.parentNode) return;
    el.classList.add("removing");
    setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 300);
  }

  // Fetch wrapper: JSON in/out, CSRF header on mutating requests.
  function api(method, path, body) {
    var headers = { "Content-Type": "application/json", "Accept": "application/json" };
    if (csrfToken) { headers["X-CSRF"] = csrfToken; headers["X-CSRF-Token"] = csrfToken; }
    // Token-based auth fallback (for proxied/browser contexts where cookies may be blocked)
    try {
      var st = localStorage.getItem("mafutani_session");
      if (st) headers["X-Session"] = st;
    } catch (e) {}
    var opts = { method: method, headers: headers, credentials: "include" };
    if (body !== undefined) opts.body = JSON.stringify(body);
    // Hard timeout: a hung upstream must surface as an error, never a
    // frozen page. 20s covers even the screener on a loaded edge node.
    var ctrl = new AbortController();
    var timer = setTimeout(function () { ctrl.abort(); }, 20000);
    opts.signal = ctrl.signal;
    return fetch(path, opts).then(function (r) {
      clearTimeout(timer);
      var ct = r.headers.get("Content-Type") || "";
      var parse = ct.indexOf("application/json") >= 0 ? r.json() : r.text();
      return parse.then(function (data) {
        if (!r.ok) {
          if (r.status === 401 && path.indexOf("/api/auth/") !== 0 &&
              path !== "/api/me/entitlements") {
            // session expired/revoked mid-use: drop state, route to login once
            state.me = null; csrfToken = null;
            try {
              if ((location.hash || "") !== "#/login") {
                location.hash = "#/login";
                if (typeof router === "function") router();
              }
            } catch (e) { /* never break error path */ }
          }
          var msg = (data && data.error) || r.statusText || ("HTTP " + r.status);
          if (r.status === 401 && path.indexOf("/api/auth/") !== 0) {
            msg += " — please log in again";
          }
          var e = new Error(msg); e.status = r.status; e.data = data;
          clearTimeout(timer);
          throw e;
        }
        return data;
      });
    }, function (err) {
      clearTimeout(timer);
      throw err;
    });
  }

  // Human name: explicit display name when set, otherwise the email local
  // part with separators turned into words (kawal.sun -> Kawal Sun).
  function displayName(me) {
    var u = (me && me.user) || me || {};
    if (u.display_name) return u.display_name;
    var local = String(u.email || "").split("@")[0] || "";
    local = local.replace(/[._-]+/g, " ").trim();
    if (!local) return "user";
    return local.replace(/\b\w/g, function (c) { return c.toUpperCase(); });
  }

  // UX telemetry. Journaled server-side for operators; rate-limited per event
  // so a broken render loop cannot flood the ledger.
  var uxLast = {};
  function ux(event, detail, note) {
    try {
      var now = Date.now();
      if (uxLast[event] && now - uxLast[event] < 1500) return;
      uxLast[event] = now;
      detail = detail || {};
      api("POST", "/api/ux/event", {
        event: event, page: location.hash || "", symbol: detail.symbol || "",
        detail: detail, note: note || ""
      }).catch(function () { /* telemetry must never break UX */ });
    } catch (e) { /* ignore */ }
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  // Format a number for display.
  //
  // With a flat 2-decimal default, a 0.001 BTC position rendered as
  // "0.00" and the whole portfolio read as empty -- 39 real positions
  // were on screen and every one looked like zero. Quantities span
  // many orders of magnitude (0.0005 ETH to 40,000,000 BTC), so the
  // decimal count has to follow the magnitude rather than be fixed.
  // An explicit `d` still wins, for prices where 2dp is the contract.
  function num(x, d) {
    if (x == null || x === "" || !isFinite(x)) return "—";
    var n = Number(x);
    if (d != null) return n.toFixed(d);
    var a = Math.abs(n);
    if (a === 0) return "0.00";
    if (a < 0.00001) return n.toFixed(8);
    if (a < 0.01) return n.toFixed(6);
    if (a < 1) return n.toFixed(4);
    if (a < 1000) return n.toFixed(2);
    return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  function view() { return document.getElementById("view"); }
  function showErr(e) {
    return '<p class="error">' + esc((e && e.message) || "request failed") + "</p>";
  }

  function refreshMe() {
    return api("GET", "/api/me/entitlements").then(function (me) {
      state.me = me;
      var badge = document.getElementById("tier-badge");
      if (badge) badge.textContent = me && me.tier ? me.tier : "";
      var nameEl = document.getElementById("user-name");
      if (nameEl) nameEl.textContent = me ? displayName(me) : "";
      var sbTier = document.getElementById("sb-tier");
      if (sbTier) sbTier.textContent = (me && me.tier ? me.tier : "—").toUpperCase();
      if (me && (me.csrf_token || me.csrf)) csrfToken = me.csrf_token || me.csrf;
      if (me) {
        try {
          if (window.OpenTerminal && window.OpenTerminal.refresh) window.OpenTerminal.refresh();
        } catch (e) { /* tape is decorative */ }
      }
      return me;
    }).catch(function () { state.me = null; return null; });
  }

  // ---- SSE ticker -------------------------------------------------------
  function sseDot(alive) {
    var d = document.getElementById("sb-dot");
    if (d) d.classList.toggle("dead", !alive);
  }
  // flash helper: compare with previous tick, wrap in flash span
  function flashSym(sym, last) {
    var prev = state.quotes[sym];
    var pl = prev ? (prev.last != null ? prev.last : prev.ask) : null;
    if (pl == null || last == null || pl === last) return "";
    return last > pl ? "flash-up" : "flash-down";
  }
  function tickBadge(q) {
    var last = q.last != null ? q.last : q.ask;
    var cls = flashSym(q.symbol, last);
    // Honest provenance: synthetic/simulated quotes are marked inline
    // so a simulated tape can never be mistaken for a market one.
    var sim = (q.source === "synthetic" || q.venue === "sim")
      ? " <span class='sim-mark' title='synthetic/simulated'>·sim</span>" : "";
    return "<span class='badge " + cls + "'>" + esc(q.symbol) + " " + num(last) + sim + "</span>";
  }
  function startSSE(onTick) {
    stopSSE();
    // The tick stream (edge daemon: WebSocket /stream, SSE fallback) is
    // the high-frequency path. Hosted/Netlify builds have no local daemon
    // and degrade to the /api/quotes polling below, which stays exactly
    // as it was. Pages call startSSE(fn) and get ticks from either path.
    var detach = null;
    var tsApi = null;
    if (window.TickStream && window.TickStream.init) {
      tsApi = window.TickStream.init();
      state.ts = tsApi;
      if (tsApi && tsApi.onTick) {
        detach = tsApi.onTick(function (ev) {
          var q = ev.tick;
          if (!q || !q.symbol) return;
          var prev = state.quotes[q.symbol] || null;
          state.quotes[q.symbol] = q;
          onTick && onTick(q, tickBadge(q), prev);
        });
      }
    }
    // Netlify cannot hold an SSE connection open indefinitely, so the quote
    // feed is polled. The function name is kept because every page calls it.
    function poll() {
      api("GET", "/api/quotes").then(function (msg) {
        var batch = (msg && msg.quotes) || [];
        for (var i = 0; i < batch.length; i++) {
          var q = batch[i];
          if (!q || !q.symbol) continue;
          var prev = state.quotes[q.symbol] || null;
          state.quotes[q.symbol] = q;
          onTick && onTick(q, tickBadge(q), prev);
        }
        sseDot(true);
        try {
          var t = document.getElementById("ticker");
          var stale = t && t.querySelector(".stale");
          if (stale) stale.remove();
        } catch (e) { /* ticker optional */ }
        renderTape();
      }).catch(function () {
        sseDot(false);
        var el = document.getElementById("ticker");
        if (el && !el.querySelector(".stale")) {
          var s = document.createElement("span");
          s.className = "stale";
          s.textContent = "feed reconnecting…";
          el.appendChild(s);
        }
      });
    }
    poll();  // immediate first paint
    var timer = setInterval(function () {
      // Poll only when the live stream is not delivering: DEGRADED
      // (no daemon), or the stream went quiet mid-session.
      var live = false;
      try {
        var m = tsApi && tsApi.status ? tsApi.status().mode : null;
        live = (m === "LIVE" || m === "REPLAY" || m === "SIM");
      } catch (e) { /* treat as not-live */ }
      if (!live) poll();
    }, 10000);
    state.sse = { close: function () {
      clearInterval(timer);
      if (detach) { try { detach(); } catch (e) {} }
    } };
  }
  function stopSSE() {
    if (state.sse) { try { state.sse.close(); } catch (e) {} state.sse = null; }
  }

  // Page-scoped intervals. router() clears them so leaving a page cannot
  // leave a background fetch loop running forever.
  function pageEvery(fn, ms) {
    state.pageTimers = state.pageTimers || [];
    state.pageTimers.push(setInterval(fn, ms));
  }
  function stopPageTimers() {
    (state.pageTimers || []).forEach(function (t) { clearInterval(t); });
    state.pageTimers = [];
  }

  // ---- tape -------------------------------------------------------------
  // The top tape is populated from the same quote stream as every other
  // ticker. Without this it sat on "connecting tape…" forever: the CSS
  // animation was running, but on a single static line.
  function renderTape() {
    var track = document.getElementById("tape-track");
    if (!track) return;
    var keys = Object.keys(state.quotes);
    if (!keys.length) return; // keep the connecting message until first tick
    var items = keys.map(function (s) {
      var q = state.quotes[s];
      var last = q.last != null ? q.last : q.ask;
      return "<span class='tape-item'><b>" + esc(s) + "</b> " + num(last) +
        "</span><span class='tape-sep'>///</span>";
    }).join("");
    // The animation translates to -50%, so the track must contain the
    // items twice for the loop to be seamless rather than jumping.
    track.innerHTML = items + items;
  }

  // ---- pages -------------------------------------------------------------
  function pageLogin() {
    // A native (no-JS) form submit redirects back here with the reason in
    // the fragment, so surface it instead of silently re-rendering.
    try {
      var h = (location.hash || "");
      var m = h.match(/[?&]e=([^&]+)/);
      if (m) {
        var el = document.getElementById("login-error");
        if (el) el.textContent = decodeURIComponent(m[1].replace(/\+/g, " "));
        history.replaceState(null, "", "#/login");
      }
    } catch (e) { /* never break the login page */ }
    document.getElementById("login-section").style.display = "";
    view().innerHTML = "<p>Please log in (or sign up) to continue. New users default to Free tier.</p>";
  }
  function hideLogin() {
    document.getElementById("login-section").style.display = "none";
  }

  function pageDashboard() {
    hideLogin();
    view().innerHTML = "<h2>Dashboard</h2><div id='ticker'></div>" +
      "<p class='kpi-l' id='dash-updated'>loading…</p>" +
      "<div class='cards' id='dash-kpis'></div>" +
      "<div class='card' id='dash-ai'><h3>AI desk brief</h3>" +
      "<p class='kpi-l'>Portfolio + movers, generated by the Neon AI Gateway.</p>" +
      "<button type='button' id='dash-ai-btn'>Generate brief</button>" +
      "<div id='dash-ai-out' style='margin-top:8px'></div></div>" +
      "<h3>Positions</h3><div id='dash-pos'></div>" +
      "<h3>All assets</h3><div id='dash-assets'></div>" +
      "<h3>Recent orders</h3><div id='dash-ord'></div>" +
      "<p class='kpi-l' id='dash-risk'></p>";

    var assetsMounted = false;

    var briefBtn = document.getElementById("dash-ai-btn");
    if (briefBtn) briefBtn.onclick = function () {
      var out = document.getElementById("dash-ai-out");
      briefBtn.disabled = true;
      out.innerHTML = "<p class='kpi-l'>building desk brief…</p>";
      api("POST", "/api/ai/brief", {})
        .then(function (r) {
          out.innerHTML = "<div class='why'>" + esc(r.text || "").replace(/\n/g, "<br>") +
            "</div><p class='kpi-l'>model " + esc(r.model) + "</p>";
        })
        .catch(function (e) { out.innerHTML = showErr(e); })
        .then(function () { briefBtn.disabled = false; });
    };

    function load() {
      return Promise.all([
        api("GET", "/api/portfolio"),
        api("GET", "/api/orders?limit=5").catch(function () { return { orders: [] }; }),
        api("GET", "/api/risk").catch(function () { return {}; })
      ]).then(function (res) {
        var p = res[0] || {}, poss = p.positions || [], sum = p.summary || {};
        var tot = sum.total_pnl, totCls = tot > 0 ? "up" : (tot < 0 ? "down" : "");
        var cash = p.cash != null ? +p.cash : 0;
        var k = document.getElementById("dash-kpis");
        if (!k) return;
        k.innerHTML =
          "<div class='card kpi'><h3>Cash Balance</h3><div class='kpi-v'>" + num(cash) +
          "</div><div class='kpi-l'>" + esc(p.email || p.tier || "paper") + " account</div></div>" +
          "<div class='card kpi'><h3>Total P&amp;L</h3><div class='kpi-v " + totCls + "'>" +
          (tot > 0 ? "+" : "") + num(tot) + "</div><div class='kpi-l'>real " + num(sum.realized_pnl) +
          " / unreal " + num(sum.unrealized_pnl) +
          (sum.return_pct == null ? "" : " · " + num(sum.return_pct, 4) + "%") + "</div></div>" +
          "<div class='card kpi'><h3>Equity</h3><div class='kpi-v'>" + num(p.equity != null ? p.equity : cash) +
          "</div><div class='kpi-l'>securities " + num(p.market_value_securities) + " · CommCoin " + num(p.commcoin && p.commcoin.value_usd) + "</div></div>" +
          "<div class='card kpi'><h3>CommCoin Wallet</h3><div class='kpi-v'>" +
          (p.commcoin && p.commcoin.available ? num(p.commcoin.balance_mft, 4) + " " + esc(p.commcoin.coin_symbol || "MFT") : "—") +
          "</div><div class='kpi-l'>" +
          (p.commcoin && p.commcoin.available
            ? (p.commcoin.value_usd != null
                ? "value " + num(p.commcoin.value_usd) + " @ $" + num(p.commcoin.market_price_usd, 4)
                : "no market price · excluded from equity")
            : esc((p.commcoin && p.commcoin.reason) || "chain not connected")) +
          "</div></div>" +
          "<div class='card kpi'><h3>Open positions</h3><div class='kpi-v'>" + poss.length +
          "</div><div class='kpi-l'>across " + poss.filter(function (x) { return +x.qty !== 0; }).length +
          " live</div></div>";
        var posEl = document.getElementById("dash-pos");
        if (posEl) posEl.innerHTML = positionRows(poss, {
          showRealized: true,
          mode: p.live_trading_enabled ? "LIVE" : "paper",
          empty: "no open positions — the book is flat"
        });
        var ords = res[1].orders || res[1].rows || [];
        var ordEl = document.getElementById("dash-ord");
        if (ordEl) ordEl.innerHTML = ords.length ? "<table><tr><th>ID</th><th>Side</th><th>Qty</th><th>Symbol</th><th>Status</th><th>Mode</th></tr>" +
          ords.map(function (o) {
            return "<tr><td>" + esc(o.id) + "</td><td>" + esc(o.side) + "</td><td>" + num(o.qty) +
              "</td><td>" + esc(o.symbol) + "</td><td>" + esc(o.status) + "</td><td>" + esc(o.mode) + "</td></tr>";
          }).join("") + "</table>" : "<p class='kpi-l'>no orders yet</p>";
        var lim = res[2] || {};
        var riskEl = document.getElementById("dash-risk");
        if (riskEl) riskEl.innerHTML = "risk: maxQty " + esc(lim.max_position_qty) + " · maxNotional " +
          esc(lim.max_notional) + " · maxDailyLoss " + esc(lim.max_daily_loss) +
          (lim.kill_switch ? " · <span class='neg'>KILL-SWITCH ON</span>" : "");
        var upd = document.getElementById("dash-updated");
        if (upd) upd.textContent = "updated " + new Date().toISOString().slice(11, 19) + "Z · refreshes every 15s";
        if (!assetsMounted) {
          assetsMounted = true;
          mountAssets("dash-assets");
        }
      }).catch(function (e) {
        var k = document.getElementById("dash-kpis");
        if (k) k.innerHTML = showErr(e);
      });
    }

    load();
    pageEvery(load, 15000);
    startSSE(function () { renderTape(); });
  }

  // ---- shared render helpers -------------------------------------------
  function fmtTs(ts) {
    if (ts == null || !ts) return "—";
    try { return new Date(ts * 1000).toISOString().slice(0, 16).replace("T", " "); }
    catch (e) { return String(ts); }
  }
  // signed qty -> LONG/SHORT/FLAT chip (shorting is fully supported)
  function sideChip(q) {
    var v = +(q || 0);
    if (v > 0) return "<span class='chip ch-long'>LONG</span>";
    if (v < 0) return "<span class='chip ch-short'>SHORT</span>";
    return "<span class='chip ch-flat'>FLAT</span>";
  }
  function renderNews(el, nd) {
    if (!el) return;
    var items = (nd && nd.items) || [];
    if (!items.length) {
      el.innerHTML = "<span class='kpi-l'>no headlines" +
        (nd && nd.stale ? " (feed unreachable — will retry)" : "") + "</span>";
      return;
    }
    el.innerHTML = items.map(function (a) {
      return "<div class='news-item'><a href='" + esc(a.link) + "' target='_blank' rel='noopener'>" +
        esc(a.title) + "</a><div class='news-meta'>" + esc(a.source || "") + " · " +
        esc(fmtTs(a.ts)) + "</div></div>";
    }).join("") + (nd && nd.stale ? "<p class='kpi-l'>feed stale — showing cache</p>" : "");
  }

  function pageMarkets() {
    hideLogin();
    view().innerHTML = "<h2>Global Markets</h2>" +
      "<div class='kpi-l' id='mk-sub'>loading market config…</div>" +
      "<div id='mk-regions'></div><div id='mk-venues'></div>" +
      "<h3>Consolidation bases</h3>" +
      "<p class='kpi-l'>Ports, airports, docks, SEZs, dry ports and logistics hubs. Informational context only — not legal title, registry, or operating status.</p>" +
      "<div class='row' id='mk-base-filter'></div><div id='mk-bases'></div>";
    api("GET", "/api/markets").then(function (d) {
      var regions = d.regions || [];
      var venues = d.venues || [];
      document.getElementById("mk-sub").innerHTML =
        "Config: <code>" + esc(d.config_path || "core/markets.py") + "</code> · " +
        "<span class='dim'>" + regions.length + " regions · " + venues.length + " venues tracked · sessions in UTC</span>";
      document.getElementById("mk-regions").innerHTML = regions.map(function (r) {
        var s = r.open_utc, e = r.close_utc;
        function hh(v) {
          var h = Math.floor(v), m = Math.round((v - h) * 60);
          return (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m;
        }
        return "<div class='card'><h4>" + esc(r.name) +
          " <span class='tag'>" + esc(r.code) + "</span> " +
          "<span class='tag " + (r.open ? "pos" : "dim") + "'>" +
          (r.open ? "session open" : "session closed") + "</span></h4>" +
          "<p class='kpi-l'>" + esc(r.tz) + " · " + hh(s) + "–" + hh(e) + " UTC</p>" +
          "<p class='kpi-l'>" + (r.venues_tracked || 0) + " venues tracked · " +
          (r.asset_classes || []).map(esc).join(" · ") + "</p></div>";
      }).join("");
      var byRegion = {};
      venues.forEach(function (v) {
        var k = v.region || "unassigned";
        (byRegion[k] = byRegion[k] || []).push(v);
      });
      document.getElementById("mk-venues").innerHTML = Object.keys(byRegion).sort().map(function (k) {
        return "<h3>" + esc(k) + "</h3><table><tr><th>Venue</th><th>Name</th>" +
          "<th>Assets</th><th>Ccy</th><th>Session</th></tr>" +
          byRegion[k].map(function (v) {
            return "<tr><td><b>" + esc(v.code) + "</b></td><td>" + esc(v.name) + "</td>" +
              "<td>" + (v.asset_classes || []).map(esc).join(", ") + "</td>" +
              "<td>" + esc(v.currency) + "</td><td>" + esc(v.tz) + "</td></tr>";
          }).join("") + "</table>";
      }).join("");
      loadBases("all");
    }).catch(function (e) {
      document.getElementById("mk-sub").textContent = "market config failed: " + e.message;
    });

    function loadBases(filter) {
      var host = document.getElementById("mk-bases");
      if (!host) return;
      host.innerHTML = "<p class='kpi-l'>loading bases…</p>";
      api("GET", "/api/bases" + (filter && filter !== "all" ? "?type=" + encodeURIComponent(filter) : ""))
        .then(function (d) {
          var list = d.bases || [];
          var f = document.getElementById("mk-base-filter");
          if (f && !f.dataset.ready) {
            f.dataset.ready = "1";
            var types = ["all"].concat(Object.keys(d.types || {}).sort());
            f.innerHTML = types.map(function (t) {
              return "<button type='button' data-base-filter='" + esc(t) + "'" +
                (t === "all" ? " class='primary'" : "") + ">" + esc(t) + "</button>";
            }).join("");
            f.querySelectorAll("[data-base-filter]").forEach(function (b) {
              b.onclick = function () {
                f.querySelectorAll("[data-base-filter]").forEach(function (x) { x.className = ""; });
                b.className = "primary";
                loadBases(b.getAttribute("data-base-filter"));
              };
            });
          }
          if (!list.length) { host.innerHTML = "<p class='kpi-l'>no bases match this filter</p>"; return; }
          var byRegion = {};
          list.forEach(function (b) { (byRegion[b.region] = byRegion[b.region] || []).push(b); });
          host.innerHTML = Object.keys(byRegion).sort().map(function (region) {
            return "<h4>" + esc(region) + " · " + byRegion[region].length + " bases</h4>" +
              "<div class='cards'>" + byRegion[region].map(function (b) {
                var syms = (b.related_symbols || []).map(function (sym) {
                  return "<a class='tag' href='#/analysis/" + encodeURIComponent(sym) + "'>" + esc(sym) + "</a>";
                }).join(" ");
                return "<div class='card base-card'><div class='row spb'><b>" + esc(b.name) + "</b>" +
                  "<span class='tag'>" + esc(b.type) + "</span></div>" +
                  "<p class='kpi-l'>" + esc(b.city) + ", " + esc(b.country) + " · " +
                  Number(b.lat).toFixed(3) + ", " + Number(b.lon).toFixed(3) + "</p>" +
                  (b.operator ? "<p class='kpi-l'>operator: " + esc(b.operator) + "</p>" : "") +
                  (b.notes ? "<p class='dim'>" + esc(b.notes) + "</p>" : "") +
                  (syms ? "<p class='kpi-l'>linked: " + syms + "</p>" : "") + "</div>";
              }).join("") + "</div>";
          }).join("");
        })
        .catch(function (e) { host.innerHTML = showErr(e); });
    }
  }

  // ---- arbitrage --------------------------------------------------------
  //
  // One page, three asset classes, four models. The classes behave
  // differently enough that a single flat table would misrepresent at
  // least one of them:
  //
  //  - cross-venue (crypto only) has two real books, so its edge is
  //    directly executable in principle.
  //  - fx_cross prices a *consistent* identity, so a non-zero result is
  //    usually an artefact rather than money.
  //  - spread (commodity) is a ratio against history, not a locked
  //    relationship -- a wide spread is a regime, not a free lunch.
  //
  // So each row states its own basis, and unpriceable rows render as an
  // explicit "no data" rather than a 0.00 edge, which would read as
  // "we checked and there is nothing".
  function edgeCell(r) {
    var e = r.edge_bps;
    if (e == null) return "<td class='dim'>—</td>";
    var cls = e > 0 ? "pos" : (e < 0 ? "neg" : "dim");
    return "<td class='" + cls + "'>" + (e > 0 ? "+" : "") + num(e, 2) + "</td>";
  }
  function arbLabel(r) {
    if (r.model === "cross_venue") {
      if (!r.sell_venue) {
        return esc(r.symbol) + " <span class='dim'>(no second venue)</span>";
      }
      return esc(r.symbol) + " <span class='dim'>" + esc(r.buy_venue) +
        " → " + esc(r.sell_venue) + "</span>";
    }
    if (r.model === "triangular") {
      return "<span class='dim'>cycle</span> " +
        esc((r.symbols || []).join(" → "));
    }
    if (r.model === "fx_cross") {
      return esc(r.direct_symbol) + " <span class='dim'>vs</span> " +
        esc(r.cross_symbol);
    }
    return esc(r.label || (r.a_symbol + " / " + r.b_symbol));
  }
  function arbBasis(r) {
    var bits = [];
    if (r.gross_bps != null) bits.push("gross " + num(r.gross_bps, 1));
    if (r.cost_bps != null) bits.push("fees " + num(r.cost_bps, 1));
    if (r.z_score != null) bits.push("z " + num(r.z_score, 2) + "σ");
    if (r.profit_factor != null) bits.push("factor " + r.profit_factor);
    if (r.max_size != null) bits.push("size " + num(r.max_size, 4));
    else if (r.notional != null) bits.push("notional " + num(r.notional, 2));
    if (r.direction) bits.push(esc(r.direction));
    return bits.join(" · ");
  }
  function pageArbitrage() {
    hideLogin();
    view().innerHTML = "<h2>Arbitrage</h2>" +
      "<div class='kpi-l' id='arb-sub'>Cross-venue, triangular, FX cross and " +
      "commodity spread — every edge net of two legs of taker fees.</div>" +
      "<div class='row' id='arb-controls'>" +
      "<label>Asset class <select id='arb-class'>" +
      "<option value='all'>All</option><option value='crypto'>Crypto</option>" +
      "<option value='fx'>Currency (FX)</option>" +
      "<option value='commodity'>Commodity</option></select></label>" +
      "<label>Min edge bps <input id='arb-min' type='number' step='0.5' " +
      "placeholder='0' style='width:8em'></label>" +
      "<label>Size cap <input id='arb-size' type='number' step='0.01' " +
      "placeholder='optional' style='width:9em'></label>" +
      "<button id='arb-go' type='button'>Scan</button>" +
      "<button id='arb-auto' type='button'>Auto</button></div>" +
      "<div id='arb-out'></div>";
    var auto = null;
    function load() {
      var cls = document.getElementById("arb-class").value;
      var parts = ["asset_class=" + encodeURIComponent(cls)];
      var minv = document.getElementById("arb-min").value.trim();
      if (minv) parts.push("min_edge_bps=" + encodeURIComponent(minv));
      var sz = document.getElementById("arb-size").value.trim();
      if (sz) parts.push("size=" + encodeURIComponent(sz));
      var out = document.getElementById("arb-out");
      out.innerHTML = "<span class='kpi-l'>scanning venue books…</span>";
      api("GET", "/api/arbitrage?" + parts.join("&"))
        .then(function (d) { render(d); })
        .catch(function (e) {
          if (e && e.status === 403) {
            out.innerHTML = "<div class='card'><h4>Arbitrage is a Pro feature</h4>" +
              "<p class='kpi-l'>The scanner reveals which venues this deployment " +
              "watches and what each is quoting at the same moment. Upgrade to Pro " +
              "to use it.</p></div>";
            return;
          }
          out.innerHTML = showErr(e);
        });
    }
    function render(d) {
      var rows = d.opportunities || [];
      var priced = d.profitable_count || 0;
      var sub = document.getElementById("arb-sub");
      var counts = d.models || {};
      sub.innerHTML = "Scanned " + (d.scanned || 0) + " observations · " +
        (d.priced_count || 0) + " priceable · <b>" + priced +
        "</b> net-positive after fees · " +
        Object.keys(counts).map(function (k) {
          return esc(k) + " " + counts[k];
        }).join(" · ");
      if (!rows.length) {
        document.getElementById("arb-out").innerHTML =
          "<div class='card'><h4>No venues reachable</h4>" +
          "<p class='kpi-l'>The scanner polls the venues listed below directly " +
          "on each scan (cached for 15s), so this means every one of them failed " +
          "or returned nothing — not that no opportunity exists.</p></div>";
        return;
      }
      var order = { cross_venue: 0, triangular: 1, fx_cross: 2, spread: 3 };
      var sorted = rows.slice().sort(function (a, b) {
        var ao = order[a.model], bo = order[b.model];
        if (ao !== bo) return ao - bo;
        return (b.edge_bps || -1e9) - (a.edge_bps || -1e9);
      });
      var body = sorted.map(function (r) {
        return "<tr class='" + (r.edge_bps > 0 ? "" : "clean-row") + "'>" +
          "<td>" + arbLabel(r) + "</td>" +
          "<td><span class='tag'>" + esc(r.model) + "</span></td>" +
          edgeCell(r) + "<td class='dim'>" + arbBasis(r) + "</td>" +
          "<td class='kpi-l'>" + esc(r.reason || "") + "</td></tr>";
      }).join("");
      var attr = d.attribution || {};
      // Shown above the venue table because it qualifies the headline count.
      // A "2 net-positive" that is really one venue quoting oddly is the same
      // bug as the count, with a summary on top -- see README on
      // Flowerday et al. (2026).
      var attrBlock = "";
      if (attr.priced) {
        attrBlock = "<div class='card" +
          (attr.fragile ? " danger-card" : "") + "'><h4>Venue attribution</h4>" +
          "<p class='kpi-l'>Each gap recomputed with one venue removed. " +
          "<b>" + attr.fragile + " fragile</b> of " + attr.priced +
          " priced — collapse when a single venue is dropped, so that is one " +
          "venue's book rather than a market dislocation." +
          (attr.untested ? " " + attr.untested + " untested (fewer than 3 venues)." : "") +
          "</p></div>";
      }
      var venues = (d.venues || []).map(function (v) {
        return "<tr><td><b>" + esc(v.venue) + "</b></td><td>" +
          num(v.fee_bps, 1) + "</td><td>" + esc(v.asset_class || "") + "</td>" +
          "<td class='kpi-l'>" + ((v.symbols || []).map(esc).join(" ") ||
            (v.synthetic ? "generated only" : "—")) + "</td></tr>";
      }).join("");
      document.getElementById("arb-out").innerHTML =
        "<table><tr><th>Instrument</th><th>Model</th><th>Edge bps</th>" +
        "<th>Basis</th><th>Why</th></tr>" + body + "</table>" +
        "<div class='card'><h4>Venue cost model</h4>" +
        "<p class='kpi-l'>Every edge above is gross minus the taker fees of " +
        "both legs. A leg priced off a generated book is never reported as an " +
        "executable edge — only as a ratio with its own history.</p>" +
        "<table><tr><th>Venue</th><th>Taker bps</th><th>Class</th><th>Instruments</th></tr>" +
        (venues || "<tr><td colspan='4' class='dim'>none</td></tr>") + "</table>" +
        "</div>" + attrBlock + "<p class='kpi-l'>" + esc(d.disclaimer || "") + "</p>";
    }
    document.getElementById("arb-go").onclick = load;
    // Auto-refresh only while this page is mounted. An interval that
    // survives navigation keeps polling a hidden endpoint, and on a
    // Pro tier that is a real request rate for a page nobody is reading.
    document.getElementById("arb-auto").onclick = function () {
      if (auto) {
        clearInterval(auto); auto = null;
        this.textContent = "Auto"; return;
      }
      this.textContent = "Stop";
      load();
      auto = setInterval(load, 30000);
    };
    window.addEventListener("hashchange", function stop() {
      if (auto) { clearInterval(auto); auto = null; }
      window.removeEventListener("hashchange", stop);
    });
    load();
  }

  function pageSecurity() {
    hideLogin();
    view().innerHTML = "<h2>Security</h2>" +
      "<div id='sec-body' class='kpi-l'>loading…</div>";
    function render(st) {
      document.getElementById("sec-body").innerHTML =
        "<div class='card'><h4>Two-factor authentication</h4>" +
        "<p class='kpi-l'>Status: " +
        (st.enabled ? "<b class='pos'>enabled</b>" : "<b>not enabled</b>") +
        " · " + (st.recovery_left || 0) + " recovery codes remaining</p>" +
        "<div class='row' id='sec-actions'></div></div>" +
        "<div class='card'><h4>Login protection</h4>" +
        "<p class='kpi-l'>Failed logins are throttled per email and per IP with exponential " +
        "lockout; every attempt is written to the audit log. Sessions expire after 24h.</p></div>";
      var act = document.getElementById("sec-actions");
      if (st.enabled) {
        act.innerHTML =
          "<label>Code <input id='sec-code' inputmode='numeric' maxlength='9' style='width:12em'></label>" +
          "<button type='button' id='sec-disable'>Disable 2FA</button>";
        document.getElementById("sec-disable").onclick = function () {
          var c = document.getElementById("sec-code").value.trim();
          api("POST", "/api/auth/2fa/disable", { code: c })
            .then(function () { load(); })
            .catch(function (e) { alert(e.message); });
        };
      } else {
        act.innerHTML = "<button type='button' id='sec-setup'>Set up 2FA</button>";
        document.getElementById("sec-setup").onclick = function () {
          api("POST", "/api/auth/2fa/setup", {}).then(function (d) {
            act.innerHTML =
              "<p class='kpi-l'>Add this secret to your authenticator app, then confirm:</p>" +
              "<p><code id='sec-secret'>" + esc(d.secret) + "</code></p>" +
              "<label>Code <input id='sec-code' inputmode='numeric' maxlength='6' style='width:10em'></label>" +
              "<button type='button' id='sec-enable'>Enable</button>";
            document.getElementById("sec-enable").onclick = function () {
              var c = document.getElementById("sec-code").value.trim();
              api("POST", "/api/auth/2fa/enable", { code: c }).then(function (r) {
                var codes = r.recovery_codes || [];
                act.innerHTML = "<p class='pos'>2FA enabled. Save your recovery codes:</p>" +
                  "<p><code>" + codes.map(esc).join("  ") + "</code></p>";
              }).catch(function (e) { alert(e.message); });
            };
          }).catch(function (e) { alert(e.message); });
        };
      }
    }
    function load() {
      api("GET", "/api/auth/2fa").then(render).catch(function (e) {
        document.getElementById("sec-body").textContent = "failed: " + e.message;
      });
    }
    load();
  }

  function pageNews() {
    hideLogin();
    view().innerHTML = "<h2>News</h2><div class='row'>" +
      "<label>Symbol (blank = market) <input id='n-sym' placeholder='AAPL'></label>" +
      "<button id='n-go' type='button'>Load</button></div><div id='n-out'></div>";
    function load() {
      var s = document.getElementById("n-sym").value.trim();
      var out = document.getElementById("n-out");
      out.innerHTML = "<span class='kpi-l'>loading…</span>";
      var qs = s ? "?symbol=" + encodeURIComponent(s) + "&limit=25" : "?limit=25";
      api("GET", "/api/news" + qs)
        .then(function (nd) { renderNews(out, nd); })
        .catch(function (e) { out.innerHTML = showErr(e); });
    }
    document.getElementById("n-go").onclick = load;
    load();
  }

  // ---- CFTC Commitments of Traders -------------------------------------
  //
  // Positioning, not price. Every screen here leads with the report date
  // and its age: the CFTC publishes on the Friday after the Tuesday it
  // measures, so a number read today describes a market as it stood nine
  // days ago. Rendering a COT figure next to a live quote with no date on
  // it is how a stale weekly snapshot gets read as a live signal.

  // The Analysis-page overlay. It states plainly that this is not a
  // decision input, because it currently is not one: the score, bias and
  // trend on the same page are computed without reading it, and there are
  // tests pinning that. Saying so in the UI keeps the panel honest about
  // what it is rather than implying a weight it does not carry.
  function renderCotOverlay(c) {
    if (!c || typeof c !== "object") return "";
    var head = "<h4>COT positioning" +
      "<span class='cot-tag'>context only</span></h4>";
    if (!c.available) {
      return "<div class='card'>" + head +
        "<p class='kpi-l'>" + esc(c.reason || "not available") + "</p></div>";
    }
    var band = c.band || "—";
    var pct = c.percentile;
    var rows = (c.categories || []).map(function (x) {
      return "<tr><td>" + esc(x.category) + "</td><td>" + esc(x.net) + "</td>" +
        "<td>" + (x.percentile == null ? "—" : num(x.percentile, 1)) + "</td>" +
        "<td>" + (x.cot_index == null ? "—" : num(x.cot_index, 1)) + "</td>" +
        "<td><span class='badge " + cotTone(x.crowding) + "'>" +
        esc(x.crowding || "—") + "</span></td></tr>";
    }).join("");
    return "<div class='card'>" + head +
      "<div class='cot-stale'><b>" + esc(c.age_days) + " days old</b> · " +
      "positions as of " + esc(c.report_date) + " · published " +
      esc(c.report) + "</div>" +
      "<p><span class='badge " + cotTone(band) + "'>" + esc(band) + "</span>" +
      (pct == null ? "" : " " + cotGauge(pct)) + "</p>" +
      "<p class='kpi-l'>net " + esc(c.net) + " · wk chg " +
      esc(c.weekly_change) + " · index " +
      (c.cot_index == null ? "—" : num(c.cot_index, 1)) +
      " · " + esc(c.window_years) + "y window</p>" +
      (rows ? "<table><tr><th>Category</th><th>Net</th><th>Pctile</th>" +
        "<th>Index</th><th>Read</th></tr>" + rows + "</table>" : "") +
      "<p class='kpi-l'>" + esc(c.market || "") +
      " · not a decision input — weekly and lagged, and the score above " +
      "is computed without it</p></div>";
  }

  var COT_REPORTS = [
    ["disagg_comb", "Disaggregated · futures+options"],
    ["disagg_fut",  "Disaggregated · futures only"],
    ["tff_comb",    "Financial (TFF) · futures+options"],
    ["tff_fut",     "Financial (TFF) · futures only"],
    ["legacy_fut",  "Legacy · futures only"],
    ["legacy_comb", "Legacy · futures+options"],
    ["cit",         "Commodity Index Trader supplement"]
  ];
  var cotState = { report: "disagg_comb", contract: null, weeks: 156 };

  function cotReportOptions() {
    return COT_REPORTS.map(function (r) {
      return "<option value='" + esc(r[0]) + "'" +
        (r[0] === cotState.report ? " selected" : "") + ">" +
        esc(r[1]) + "</option>";
    }).join("");
  }
  // Band colouring. Neutral is the *absence* of an extreme, so it renders
  // in the plain text colour rather than as a positive signal -- only the
  // two crowded bands get emphasis.
  function cotTone(band) {
    if (band === "crowded-long") return "tone-long";
    if (band === "crowded-short") return "tone-short";
    if (band === "extended-long") return "tone-long-soft";
    if (band === "extended-short") return "tone-short-soft";
    return "tone-flat";
  }
  function cotNum(x, dp) {
    if (x === null || x === undefined) return "—";
    var n = Number(x);
    return isFinite(n) ? esc(n.toFixed(dp === undefined ? 2 : dp)) : "—";
  }
  // A gauge from 0-100 percentile. Rendered as a bar with the extremes
  // marked, so "where in the range" is legible without reading the number.
  function cotGauge(p) {
    if (p === null || p === undefined) {
      return "<div class='cot-gauge cot-none'><span>no history</span></div>";
    }
    var w = Math.max(0, Math.min(100, Number(p)));
    return "<div class='cot-gauge'><div class='cot-bar'>" +
      "<div class='cot-fill' style='width:" + w + "%'></div></div>" +
      "<span class='cot-pct'>" + cotNum(w, 1) + "</span></div>";
  }
  function cotStaleNote(st) {
    if (!st) return "";
    return "<div class='cot-stale'><b>" + esc(st.age_days) +
      " days old</b> · " + esc(st.note || "") + "</div>";
  }
  function renderCotList(out, d) {
    var rows = d.markets || [];
    if (!rows.length) {
      out.innerHTML = "<p class='dim'>No contracts stored for this report. " +
        "Run <code>python3 scripts/ingest_cot.py weekly</code> first.</p>";
      return;
    }
    var stored = (d.stored || []).map(function (s) {
      return esc(s.report) + ": " + (s.rows || 0).toLocaleString();
    }).join(" · ");
    out.innerHTML = "<p class='kpi-l'>" + rows.length + " contracts · newest " +
      esc(d.newest || "—") + "</p>" +
      (stored ? "<p class='kpi-l'>stored: " + stored + "</p>" : "") +
      "<input id='cot-q' placeholder='filter e.g. gold, WTI, corn…' " +
      "style='max-width:340px;margin:8px 0'>" +
      "<div style='max-height:460px;overflow:auto'><table><tr><th>Market</th>" +
      "<th>Code</th></tr>" + rows.map(function (m) {
        return "<tr class='clickable' data-code='" + esc(m.contract_code) +
          "'><td>" + esc(m.market) + "</td><td>" + esc(m.contract_code) +
          "</td></tr>";
      }).join("") + "</table></div><div id='cot-detail'></div>";
    var q = document.getElementById("cot-q");
    q.oninput = function () {
      var t = q.value.trim().toUpperCase();
      out.querySelectorAll("tr[data-code]").forEach(function (tr) {
        tr.style.display = (!t || tr.textContent.toUpperCase().indexOf(t) >= 0)
          ? "" : "none";
      });
    };
    out.querySelectorAll("tr[data-code]").forEach(function (tr) {
      tr.onclick = function () { loadCotContract(tr.getAttribute("data-code")); };
    });
    if (cotState.contract) loadCotContract(cotState.contract);
  }
  function renderCotDetail(el, a) {
    var cats = a.categories || [];
    var cons = a.consensus;
    var body = cats.map(function (c) {
      return "<tr><td>" + esc(c.category) + "</td>" +
        "<td>" + esc(c.net) + "</td>" +
        "<td>" + cotNum(c.percentile, 1) + "</td>" +
        "<td>" + cotNum(c.cot_index, 1) + "</td>" +
        "<td>" + cotNum(c.zscore, 2) + "</td>" +
        "<td>" + esc(c.weekly_change) + "</td>" +
        "<td>" + cotNum(c.pct_of_open_interest, 2) + "%</td>" +
        "<td><span class='badge " + cotTone(c.crowding) + "'>" +
        esc(c.crowding || "—") + "</span></td>" +
        "<td>" + cotGauge(c.percentile) + "</td></tr>";
    }).join("");
    var header = cons
      ? "<div class='sig sig-verdict " + cotTone(cons.band) + "'>" +
        "<div class='sig-label'>" + esc(cons.band) + "</div>" +
        "<div class='sig-body'><div class='metrics'>" +
        "<div class='kv'><span>consensus percentile</span><b>" +
        cotNum(cons.percentile, 1) + "</b></div>" +
        "<div class='kv'><span>cot index</span><b>" +
        cotNum(cons.cot_index, 1) + "</b></div>" +
        "<div class='kv'><span>z-score</span><b>" +
        cotNum(cons.zscore, 2) + "</b></div>" +
        "<div class='kv'><span>observations</span><b>" +
        esc(cons.observations) + "</b></div>" +
        "</div></div></div>"
      : "<p class='dim'>Not enough history in this report to rank positioning. " +
        "Backfill with <code>scripts/ingest_cot.py history</code>.</p>";
    el.innerHTML =
      "<h3>" + esc(a.market) + "</h3>" +
      "<p class='kpi-l'>" + esc(a.contract_code) + " · " + esc(a.family) +
      " · " + esc(a.basis) + " · " + esc(a.window_years) + "-year window</p>" +
      cotStaleNote(a.staleness) + header +
      (cats.length
        ? "<table><tr><th>Category</th><th>Net</th><th>Pctile</th><th>Index</th>" +
          "<th>Z</th><th>Wk chg</th><th>% OI</th><th>Read</th><th></th></tr>" +
          body + "</table>"
        : "") +
      "<p class='kpi-l'>net = long − short. Percentile and index are against " +
      "this contract's own trailing " + esc(a.window_years) + " years; they are " +
      "not comparable between contracts.</p>" +
      "<div id='cot-hist'></div>";
    // The chart category has to come from the report itself: 'm_money'
    // exists only in the disaggregated family, and hardcoding it drew an
    // empty chart on legacy, TFF and CIT with no error anywhere.
    var chartCat = (cats[0] && cats[0].category) || "";
    if (chartCat) loadCotHistory(a.contract_code, chartCat);
  }
  function loadCotHistory(code, category) {
    var el = document.getElementById("cot-hist");
    if (!el || !category) return;
    api("GET", "/api/cot/history?contract=" + encodeURIComponent(code) +
        "&report=" + encodeURIComponent(cotState.report) +
        "&category=" + encodeURIComponent(category) + "&limit=260")
      .then(function (h) {
      var s = h.series || [];
      if (s.length < 2) { el.innerHTML = ""; return; }
      el.innerHTML = "<h4>" + esc(category) + " net · " + s.length +
        " weeks</h4>" +
        "<canvas class='chart' id='cot-cv'></canvas>";
      try {
        drawCotNet(document.getElementById("cot-cv"), s);
      } catch (e) { /* chart optional */ }
    }).catch(function () { el.innerHTML = ""; });
  }
  // Net position over time. Zero is drawn explicitly because "which side
  // of flat" is the entire content of this chart.
  function drawCotNet(canvas, series) {
    var ctx = canvas.getContext("2d");
    var dpr = window.devicePixelRatio || 1;
    var w = canvas.clientWidth || 600, h = 180;
    canvas.width = w * dpr; canvas.height = h * dpr;
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);
    var vals = series.map(function (p) { return p.net; });
    var lo = Math.min.apply(null, vals), hi = Math.max.apply(null, vals);
    if (lo === hi) { hi = lo + 1; }
    var pad = 6;
    var padL = pad, padR = pad, padT = pad, padB = pad;
    function X(i) { return padL + (w - padL - padR) * i / (series.length - 1); }
    function Y(v) { return padT + (h - padT - padB) * (1 - (v - lo) / (hi - lo)); }
    if (lo < 0 && hi > 0) {
      ctx.strokeStyle = "#5a6478"; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(padL, Y(0)); ctx.lineTo(w - padR, Y(0));
      ctx.stroke();
    }
    ctx.strokeStyle = "#41c7ff"; ctx.lineWidth = 1.5;
    ctx.beginPath();
    series.forEach(function (p, i) {
      if (i === 0) ctx.moveTo(X(i), Y(p.net)); else ctx.lineTo(X(i), Y(p.net));
    });
    ctx.stroke();
    ctx.fillStyle = "#8a93a6"; ctx.font = "10px ui-monospace, monospace";
    ctx.fillText(series[0].date, padL, h - 1);
    var last = series[series.length - 1].date;
    ctx.fillText(last, w - padR - ctx.measureText(last).width, h - 1);
  }
  function loadCotContract(code) {
    cotState.contract = code;
    var el = document.getElementById("cot-detail");
    if (!el) return;
    el.innerHTML = "<p class='dim'>loading " + esc(code) + "…</p>";
    api("GET", "/api/cot/contract?contract=" + encodeURIComponent(code) +
        "&report=" + encodeURIComponent(cotState.report) +
        "&weeks=" + encodeURIComponent(cotState.weeks))
      .then(function (a) { renderCotDetail(el, a); })
      .catch(function (e) { el.innerHTML = showErr(e); });
  }
  function pageCot() {
    hideLogin();
    view().innerHTML = "<h2>Commitments of Traders</h2>" +
      "<p class='kpi-l'>CFTC weekly positioning. Positions held as of each " +
      "Tuesday, published the following Friday — this is not a price feed " +
      "and does not update daily.</p>" +
      "<div class='row'><label>Report <select id='cot-rep'>" +
      cotReportOptions() + "</select></label>" +
      "<label>Window <select id='cot-wk'>" +
      "<option value='52'>1 year</option>" +
      "<option value='104'>2 years</option>" +
      "<option value='156' selected>3 years</option>" +
      "<option value='260'>5 years</option></select></label>" +
      "<button id='cot-go' type='button'>Load</button></div>" +
      "<div id='cot-out'></div>";
    document.getElementById("cot-rep").onchange = function () {
      cotState.report = this.value; cotState.contract = null;
      load();
    };
    document.getElementById("cot-wk").onchange = function () {
      cotState.weeks = parseInt(this.value, 10) || 156;
      if (cotState.contract) loadCotContract(cotState.contract);
    };
    document.getElementById("cot-go").onclick = load;
    load();
    function load() {
      var out = document.getElementById("cot-out");
      out.innerHTML = "<span class='kpi-l'>loading…</span>";
      api("GET", "/api/cot?limit=400&report=" +
          encodeURIComponent(cotState.report))
        .then(function (d) { renderCotList(out, d); })
        .catch(function (e) { out.innerHTML = showErr(e); });
    }
  }

  function pageHeatmap() {
    hideLogin();
    view().innerHTML = "<h2>Heatmap</h2><div class='kpi-l' id='hm-sub'>loading…</div>" +
      "<canvas class='heat' id='hm'></canvas><div id='herr'></div>";
    api("GET", "/api/screener").then(function (d) {
      var list = d.results || d.rows || [];
      var items = list.map(function (r) {
        var pct = Number(r.change_pct) || 0;
        // Compress the range so a 0.1% mover is still a visible tile, while
        // larger moves remain larger. Sign is carried by colour, not size.
        return { label: r.symbol, value: Math.sqrt(Math.abs(pct)) + 0.35, pct: pct };
      });
      document.getElementById("hm-sub").textContent = items.length +
        " symbols · size = absolute session move · green = up · red = down · click tile for chart";
      try {
        treemap(document.getElementById("hm"), items, function (it) {
          location.hash = "#/chart/" + encodeURIComponent(it.label);
        });
      } catch (e) { document.getElementById("herr").innerHTML = showErr(e); }
    }).catch(function (e) { document.getElementById("herr").innerHTML = showErr(e); });
  }

  function pageScreener() {
    hideLogin();
    view().innerHTML = "<h2>Screener</h2><div class='row'>" +
      "<label>Min vol <input id='f-vol' type='number' value='0'></label>" +
      "<label>Max spread bps <input id='f-spread' type='number' value='100'></label>" +
      "<label>Exchange <select id='f-ex'><option value=''>all</option></select></label>" +
      "<label>Asset <select id='f-asset'><option value=''>all</option>" +
      "<option>crypto</option><option>equity</option><option>fx</option><option>commodity</option><option>commodity_etf</option><option>index</option><option>future</option></select></label>" +
      "<label>Region <select id='f-region'><option value=''>all</option>" +
      "<option value='AMER'>Americas</option><option value='EUROPE'>Europe</option>" +
      "<option value='MEA'>Middle East &amp; Africa</option>" +
      "<option value='APAC'>Asia-Pacific</option><option value='GLOBAL'>Global</option></select></label>" +
      "<button id='f-go' type='button'>Run</button></div>" +
      "<div class='kpi-l'>click a column to sort · sparklines = last 30 closes · ◉ = anomaly flagged</div><div id='out'></div>";
    var cache = [], sortKey = "score", sortDir = -1;
    function val(r, k) {
      if (k === "chg") {
        var c = r.closes || [];
        if (c.length > 1 && c[0]) return (c[c.length - 1] - c[0]) / c[0] * 100;
        return null;
      }
      if (k === "spread") return r.spread_bps != null ? r.spread_bps : r.spread;
      if (k === "rsi") return r.rsi14;
      if (k === "trend") return { up: 1, down: -1, flat: 0 }[r.trend] != null ? { up: 1, down: -1, flat: 0 }[r.trend] : 0;
      if (k === "anom") return r.anomaly_score != null ? r.anomaly_score : 0;
      return r[k];
    }
    function draw() {
      var list = cache.slice().sort(function (a, b) {
        var x = val(a, sortKey), y = val(b, sortKey);
        x = (x == null ? -Infinity : x); y = (y == null ? -Infinity : y);
        return (x < y ? -1 : (x > y ? 1 : 0)) * sortDir;
      });
      function th(k, label) {
        var arrow = sortKey === k ? (sortDir === 1 ? " ▲" : " ▼") : "";
        return "<th class='sortable' data-sort='" + k + "'>" + label + arrow + "</th>";
      }
      document.getElementById("out").innerHTML = "<table><tr>" + th("symbol", "Symbol") +
        th("asset_type", "Asset") + th("last", "Last") + th("chg", "Chg%") +
        th("rsi", "RSI") + th("trend", "Trend") + th("score", "Score") +
        th("volume", "Vol") + th("spread", "Spread") + th("anom", "Anom") +
        "<th>Trend</th></tr>" +
        list.map(function (r, i) {
          var c = val(r, "chg");
          var t = { up: "▲", down: "▼", flat: "—" }[r.trend] || "—";
          var sc = r.score;
          var an = r.anomaly_score || 0;
          var why = esc(r.summary || r.reason || "");
          var tip = "'title='" + why + "'";
          return "<tr><td><a href='#/chart/" + esc(r.symbol) + "' " + tip + ">" + esc(r.symbol) +
            "</a> <a class='alnk' href='#/analysis/" + esc(r.symbol) + "' title='analysis'>⟁</a></td>" +
            "<td class='dim'>" + esc(r.asset_type) + "</td><td>" + num(r.last) + "</td><td class='" +
            (c > 0 ? "pos" : (c < 0 ? "neg" : "")) + "'>" +
            (c == null ? "—" : (c >= 0 ? "+" : "") + c.toFixed(2) + "%") + "</td><td>" +
            (r.rsi14 == null ? "—" : r.rsi14) + "</td><td class='" +
            (r.trend === "up" ? "pos" : (r.trend === "down" ? "neg" : "dim")) + "'>" + t + "</td><td>" +
            "<b class='" + (sc >= 60 ? "pos" : (sc < 40 ? "neg" : "")) + "'>" + num(sc, 1) + "</b></td><td>" +
            num(r.volume, 0) + "</td><td>" + num(val(r, "spread"), 1) + "</td><td>" +
            (an > 0 ? "<span class='badge-anom' title='" + esc((r.anomalies || []).map(function (a) { return a.message; }).join(" · ")) + "'>◉" + (an >= 10 ? " " + an : "") + "</span>" : "—") +
            "</td><td><canvas class='spark' data-spark='" + i + "'></canvas></td></tr>";
        }).join("") + "</table><p class='kpi-l'>" + list.length + " symbol(s) match</p>";
      view().querySelectorAll("th.sortable").forEach(function (h) {
        h.onclick = function () {
          var k = h.getAttribute("data-sort");
          if (sortKey === k) sortDir *= -1;
          else { sortKey = k; sortDir = (k === "symbol" || k === "asset_type") ? 1 : -1; }
          draw();
        };
      });
      try {
        view().querySelectorAll("canvas[data-spark]").forEach(function (cv) {
          var r = list[parseInt(cv.getAttribute("data-spark"), 10)];
          if (r && typeof sparkline === "function") sparkline(cv, r.closes || []);
        });
      } catch (e) { /* sparklines optional */ }
    }
    function run() {
      var q = "/api/screener?min_vol=" + encodeURIComponent(document.getElementById("f-vol").value || 0) +
        "&max_spread_bps=" + encodeURIComponent(document.getElementById("f-spread").value || 100) +
        "&exchange=" + encodeURIComponent(document.getElementById("f-ex").value || "") +
        "&asset_type=" + encodeURIComponent(document.getElementById("f-asset").value || "") +
        "&region=" + encodeURIComponent(document.getElementById("f-region").value || "");
      document.getElementById("out").innerHTML = "<span class='kpi-l'>scanning…</span>";
      api("GET", q).then(function (rows) {
        cache = rows.rows || rows.results || rows.symbols || rows || [];
        draw();
      }).catch(function (e) { document.getElementById("out").innerHTML = showErr(e); });
    }
    api("GET", "/api/exchanges").then(function (d) {
      var sel = document.getElementById("f-ex");
      (d.exchanges || []).forEach(function (x) {
        var o = document.createElement("option");
        o.value = x.code; o.textContent = x.code + (x.name ? " — " + x.name : "");
        sel.appendChild(o);
      });
    }).catch(function () { /* filter optional */ });
    document.getElementById("f-go").onclick = run;
    run();
  }

  // ---- Analysis: sweep the whole universe -------------------------------
  //
  // Analysis could analyse any one symbol but had no way to answer "how
  // does everything look right now", which is the question a screener
  // is really for. The per-symbol endpoint is one request per symbol;
  // /api/screener returns the same analysis fields for the whole
  // universe in one request, so the sweep costs one round trip instead
  // of 39.
  function renderAnalysisAll(d) {
    var rows = (d && (d.results || d.rows)) || [];
    if (!rows.length) {
      document.getElementById("an-out").innerHTML =
        "<p class='muted'>nothing to analyse</p>";
      return;
    }
    function th(k, label) {
      return "<th class='sortable as-th' data-an-sort='" + k + "'>" +
        esc(label) + "</th>";
    }
    function cell(r, k) {
      var v = r[k];
      if (v == null || v === "") return "<td class='dim'>—</td>";
      if (k === "bias") {
        return "<td class='" + (v === "long" ? "pos" : (v === "short" ? "neg" : "dim")) +
          "'>" + esc(v) + "</td>";
      }
      if (k === "anomaly_score") {
        return "<td><b class='" + (Number(v) >= 8 ? "neg" : "") + "'>" +
          num(v, 1) + "</b></td>";
      }
      if (typeof v === "number") {
        return "<td>" + num(v, Math.abs(v) < 10 ? 3 : 2) + "</td>";
      }
      return "<td>" + esc(v) + "</td>";
    }
    var html = "<div class='kpi-l'>" + rows.length +
      " instruments analysed · sorted by score · click a row for the full read</div>" +
      "<table class='an-all'><tr>" +
      th("symbol", "Symbol") + th("score", "Score") + th("bias", "Bias") +
      th("regime", "Regime") + th("rsi14", "RSI") + th("trend", "Trend") +
      th("trend_strength", "Strength") + th("momentum_pct", "Mom%") +
      th("vol_ann_pct", "Vol%") + th("spread_bps", "Spread") +
      th("anomaly_score", "Anom") + th("tf_verdict", "TF") + "</tr>" +
      rows.map(function (r) {
        return "<tr><td><a href='#/analysis/" + encodeURIComponent(r.symbol) +
          "'>" + esc(r.symbol) + "</a> <span class='dim'>" +
          esc(r.name || "") + "</span></td>" +
          cell(r, "score") + cell(r, "bias") + cell(r, "regime") +
          cell(r, "rsi14") + cell(r, "trend") + cell(r, "trend_strength") +
          cell(r, "momentum_pct") + cell(r, "vol_ann_pct") +
          cell(r, "spread_bps") + cell(r, "anomaly_score") +
          cell(r, "tf_verdict") + "</tr>";
      }).join("") + "</table>";
    var out = document.getElementById("an-out");
    out.innerHTML = html;
    var st = { sort: "score", asc: false };
    function resort() {
      var k = st.sort;
      rows.sort(function (a, b) {
        var x = a[k], y = b[k];
        if (k === "symbol") {
          return String(x || "").localeCompare(String(y || "")) * (st.asc ? 1 : -1);
        }
        x = (x == null || !isFinite(x)) ? -Infinity : Number(x);
        y = (y == null || !isFinite(y)) ? -Infinity : Number(y);
        return (x - y) * (st.asc ? 1 : -1);
      });
      renderRows();
    }
    function renderRows() {
      out.innerHTML = "<div class='kpi-l'>" + rows.length +
        " instruments analysed · sorted by " + esc(st.sort) + "</div>" +
        "<table class='an-all'><tr>" +
        th("symbol", "Symbol") + th("score", "Score") + th("bias", "Bias") +
        th("regime", "Regime") + th("rsi14", "RSI") + th("trend", "Trend") +
        th("trend_strength", "Strength") + th("momentum_pct", "Mom%") +
        th("vol_ann_pct", "Vol%") + th("spread_bps", "Spread") +
        th("anomaly_score", "Anom") + th("tf_verdict", "TF") + "</tr>" +
        rows.map(function (r) {
          return "<tr><td><a href='#/analysis/" + encodeURIComponent(r.symbol) +
            "'>" + esc(r.symbol) + "</a> <span class='dim'>" +
            esc(r.name || "") + "</span></td>" +
            cell(r, "score") + cell(r, "bias") + cell(r, "regime") +
            cell(r, "rsi14") + cell(r, "trend") + cell(r, "trend_strength") +
            cell(r, "momentum_pct") + cell(r, "vol_ann_pct") +
            cell(r, "spread_bps") + cell(r, "anomaly_score") +
            cell(r, "tf_verdict") + "</tr>";
        }).join("") + "</table>";
      Array.prototype.forEach.call(out.querySelectorAll("[data-an-sort]"),
        function (el) {
          el.onclick = function () {
            var k = el.getAttribute("data-an-sort");
            if (st.sort === k) st.asc = !st.asc; else { st.sort = k; st.asc = false; }
            resort();
          };
        });
    }
    renderRows();
  }

  // ---- Analysis: chart the symbol under review --------------------------
  //
  // Analysis produced a wall of numbers with no price context, so a
  // reading of "RSI 71, trend strong" had nothing to be checked against.
  // The chart goes above the analysis output for that reason.
  function mountAnalysisChart(sym) {
    var host = document.getElementById("an-chart");
    if (!host || !sym) return;
    host.innerHTML = "<div class='kpi-l'>loading chart…</div>" +
      "<canvas class='chart' id='an-cv'></canvas>" +
      "<canvas class='rsi' id='an-rsi' style='margin-top:8px'></canvas>" +
      "<div id='an-cerr'></div>";
    api("GET", "/api/history?symbol=" + encodeURIComponent(sym) +
        "&tf=1m&years=1&limit=240").then(function (d) {
      var rows = d.candles || d.rows || [];
      if (!rows.length) {
        host.innerHTML = "<p class='muted'>no stored candles for " +
          esc(sym) + "</p>";
        return;
      }
      var closes = rows.map(clOf);
      try {
        drawCandles(document.getElementById("an-cv"), rows,
                    emaArr(closes, 9), emaArr(closes, 21), vwapArr(rows),
                    { title: sym });
      } catch (e) {
        var ce = document.getElementById("an-cerr");
        if (ce) ce.innerHTML = showErr(e);
      }
      try { drawRSI(document.getElementById("an-rsi"), rows); }
      catch (e) { /* rsi optional */ }
      var first = closes[0], last = closes[closes.length - 1];
      var hi = -Infinity, lo = Infinity;
      rows.forEach(function (c) {
        var h = c.h != null ? c.h : c.high;
        var l = c.l != null ? c.l : c.low;
        if (h != null && h > hi) hi = h;
        if (l != null && l < lo) lo = l;
      });
      var st = document.createElement("div");
      st.className = "kpi-l";
      st.textContent = "n=" + rows.length + " · last=" + num(last) +
        " · chg=" + (first ? ((last - first) / first * 100).toFixed(2) : "—") +
        "% · range " + num(lo) + "–" + num(hi);
      host.insertBefore(st, host.firstChild);
    }).catch(function (e) {
      host.innerHTML = showErr(e);
    });
  }

  function pageAnalysis(sym) {
    hideLogin();
    if (!sym) { sym = ""; }
    view().innerHTML = "<h2>Analysis</h2><div class='row'>" +
      "<label>Symbol <select id='an-sym'><option value=''>— pick —</option></select></label>" +
      "<button id='an-go' type='button'>Analyse</button>" +
      "<button id='an-all' type='button'>Analyse all</button>" +
      "<input id='an-q' placeholder='filter' autocomplete='off' " +
      "spellcheck='false' size='10'>" +
      "</div><div id='an-universe' class='card'><p class='kpi-l'>loading universe analytics…</p></div>" +
      "<div id='an-chart'></div><div id='an-out'></div>";
    api("GET", "/api/universe").then(function (u) {
      var host = document.getElementById("an-universe");
      if (!host) return;
      var b = u.breadth || {};
      var cls = (u.classes || []).map(function (c) {
        return "<tr><td>" + esc(c.asset_type) + "</td><td>" + esc(c.count) + "</td><td>" + esc(c.up) +
          "</td><td>" + esc(c.down) + "</td><td class='" + ((c.avg_change_pct || 0) >= 0 ? "pos" : "neg") + "'>" +
          (c.avg_change_pct == null ? "—" : (c.avg_change_pct >= 0 ? "+" : "") + num(c.avg_change_pct, 2) + "%") +
          "</td><td>" + (c.avg_rsi == null ? "—" : num(c.avg_rsi, 1)) + "</td></tr>";
      }).join("");
      var movers = (u.gainers || []).slice(0, 5).concat((u.losers || []).slice(0, 5));
      var moverRows = movers.map(function (r) {
        return "<tr><td>" + esc(r.symbol) + "</td><td>" + num(r.last) + "</td><td class='" +
          ((r.change_pct || 0) >= 0 ? "pos" : "neg") + "'>" +
          (r.change_pct == null ? "—" : (r.change_pct >= 0 ? "+" : "") + num(r.change_pct, 2) + "%") +
          "</td><td>" + esc(r.trend || "—") + "</td><td>" + (r.rsi14 == null ? "—" : num(r.rsi14, 1)) +
          "</td><td>" + esc(r.asset_type) + "</td></tr>";
      }).join("");
      var cov = u.coverage || {};
      var regRows = (u.regions || []).map(function (r) {
        return "<tr><td>" + esc(r.region) + "</td><td>" + esc(r.count) + "</td><td>" + esc(r.up) +
          "</td><td>" + esc(r.down) + "</td><td class='" + ((r.avg_change_pct || 0) >= 0 ? "pos" : "neg") + "'>" +
          (r.avg_change_pct == null ? "—" : (r.avg_change_pct >= 0 ? "+" : "") + num(r.avg_change_pct, 2) + "%") + "</td></tr>";
      }).join("");
      var allRows = (u.instruments || []).map(function (r) {
        return "<tr><td>" + esc(r.symbol) + "</td><td>" + esc(r.asset_type) + "</td><td>" + esc(r.region) +
          "</td><td>" + num(r.last) + "</td><td class='" + ((r.change_pct || 0) >= 0 ? "pos" : "neg") + "'>" +
          (r.change_pct == null ? "—" : (r.change_pct >= 0 ? "+" : "") + num(r.change_pct, 2) + "%") +
          "</td><td>" + (r.rsi14 == null ? "—" : num(r.rsi14, 1)) + "</td><td>" + esc(r.trend) +
          "</td><td>" + (r.above_ema21 ? "yes" : "no") + "</td><td>" + esc(r.last_date || "") + "</td></tr>";
      }).join("");
      host.innerHTML = "<h3>Universe overview</h3>" +
        "<p class='kpi-l'>" + esc(u.scanned) + " instruments · regime <b>" + esc(u.regime) +
        "</b> · coverage " + esc(cov.with_data) + "/" + esc(cov.instruments) +
        " · bars through " + esc(cov.latest_last_bar || "—") + " · " + esc(cov.source || "") + "</p>" +
        (cov.partial_last_bar ? "<p class='warn' style='padding:6px 8px;border:1px solid #b45309;background:#1f1300'>" + esc(cov.note) + "</p>" : "<p class='kpi-l'>" + esc(cov.note || "") + "</p>") +
        "<div class='cards'>" +
        "<div class='card kpi'><h3>Breadth</h3><div class='kpi-v'><span class='pos'>" + esc(b.up) +
        "</span> / <span class='neg'>" + esc(b.down) + "</span></div><div class='kpi-l'>up / down · " +
        esc(b.flat) + " flat</div></div>" +
        "<div class='card kpi'><h3>Avg change</h3><div class='kpi-v " + ((b.avg_change_pct || 0) >= 0 ? "pos" : "neg") + "'>" +
        (b.avg_change_pct == null ? "—" : (b.avg_change_pct >= 0 ? "+" : "") + num(b.avg_change_pct, 2) + "%") +
        "</div><div class='kpi-l'>median " + (b.median_change_pct == null ? "—" : num(b.median_change_pct, 2) + "%") +
        " · dispersion " + (b.dispersion_pct == null ? "—" : num(b.dispersion_pct, 2) + "%") + "</div></div>" +
        "<div class='card kpi'><h3>RSI</h3><div class='kpi-v'>" + (b.avg_rsi == null ? "—" : num(b.avg_rsi, 1)) +
        "</div><div class='kpi-l'>" + esc(b.overbought) + " overbought · " + esc(b.oversold) + " oversold</div></div>" +
        "<div class='card kpi'><h3>Trend</h3><div class='kpi-v'>" + esc(b.above_ema21) + " / " + esc(u.scanned) +
        "</div><div class='kpi-l'>above EMA21 · avg vol " + (b.avg_vol_pct == null ? "—" : num(b.avg_vol_pct, 1) + "%") + "</div></div>" +
        "</div>" +
        "<div class='grid2'>" +
        "<div><h4>By asset class</h4><table><thead><tr><th>Class</th><th>N</th><th>Up</th><th>Down</th><th>Avg chg</th><th>Avg RSI</th></tr></thead><tbody>" + cls + "</tbody></table></div>" +
        "<div><h4>By region</h4><table><thead><tr><th>Region</th><th>N</th><th>Up</th><th>Down</th><th>Avg chg</th></tr></thead><tbody>" + regRows + "</tbody></table></div>" +
        "</div>" +
        "<div class='grid2'>" +
        "<div><h4>Movers</h4><table><thead><tr><th>Symbol</th><th>Last</th><th>Day</th><th>Trend</th><th>RSI</th><th>Class</th></tr></thead><tbody>" + moverRows + "</tbody></table></div>" +
        "<div><h4>Coverage</h4><div class='card'><div class='kv'><span>instruments</span><b>" + esc(cov.instruments) + "</b></div>" +
        "<div class='kv'><span>with data</span><b>" + esc(cov.with_data) + "</b></div>" +
        "<div class='kv'><span>missing</span><b>" + esc(cov.missing_data) + "</b></div>" +
        "<div class='kv'><span>earliest last bar</span><b>" + esc(cov.earliest_last_bar || "—") + "</b></div>" +
        "<div class='kv'><span>latest last bar</span><b>" + esc(cov.latest_last_bar || "—") + "</b></div>" +
        "<div class='kv'><span>window</span><b>" + esc(cov.bars_window) + " daily bars</b></div></div></div>" +
        "</div>" +
        "<details style='margin-top:8px'><summary class='kpi-l'>All instruments (" + (u.instruments || []).length + ")</summary>" +
        "<table><thead><tr><th>Symbol</th><th>Class</th><th>Region</th><th>Last</th><th>Day</th><th>RSI</th><th>Trend</th><th>Above EMA21</th><th>Last bar</th></tr></thead><tbody>" + allRows + "</tbody></table></details>";
    }).catch(function (e) {
      var host = document.getElementById("an-universe");
      if (host) host.innerHTML = showErr(e);
    });
    // Sweep the universe: one request instead of one per symbol.
    document.getElementById("an-all").onclick = function () {
      var out = document.getElementById("an-out");
      out.innerHTML = "<p class='muted'>analysing universe…</p>";
      api("GET", "/api/screener?limit=200").then(renderAnalysisAll)
        .catch(function (e) { out.innerHTML = showErr(e); });
    };
    var anq = document.getElementById("an-q");
    if (anq) {
      anq.oninput = function () {
        var v = anq.value.trim().toUpperCase();
        var rows = document.querySelectorAll("#an-out tbody tr, #an-out table tr");
        Array.prototype.forEach.call(rows, function (tr) {
          if (tr.querySelector("th")) return;
          tr.style.display = (!v || (tr.textContent || "").toUpperCase().indexOf(v) >= 0)
            ? "" : "none";
        });
      };
    }
    api("GET", "/api/symbols").then(function (d) {
      var sel = document.getElementById("an-sym");
      (d.symbols || []).forEach(function (s) {
        var o = document.createElement("option");
        o.value = s.symbol;
        o.textContent = s.symbol + (s.name ? " — " + s.name : "");
        if (sym && s.symbol === sym) o.selected = true;
        sel.appendChild(o);
      });
    }).catch(function () {});
    document.getElementById("an-go").onclick = function () {
      var v = document.getElementById("an-sym").value;
      if (v) location.hash = "#/analysis/" + encodeURIComponent(v);
    };
    if (sym) {
      mountAnalysisChart(sym);
      api("GET", "/api/analysis?symbol=" + encodeURIComponent(sym)).then(function (d) {
        renderAnalysis(d);
      }).catch(function (e) { document.getElementById("an-out").innerHTML = showErr(e); });
    } else {
      document.getElementById("an-out").innerHTML = "<p class='kpi-l'>pick a symbol to open the intelligence report</p>";
    }
  }

  function anBadge(a) {
    var sev = (a && a.severity) || "low";
    var cls = sev === "high" ? "an-high" : (sev === "medium" ? "an-med" : "an-low");
    return "<span class='" + cls + "'>" + esc((a.kind || "flag").toUpperCase()) + "</span>" +
      " <span class='dim'>" + esc(a.message || "") + "</span>";
  }

  function renderAnalysis(d) {
    var a = d.analysis || {}, s = d.symbol || {}, ex = d.exchange || {}, rc = d.research;
    var biasCls = a.bias === "long" ? "pos" : (a.bias === "short" ? "neg" : "dim");
    var kpi = function (k, v, cls) {
      return "<div class='kpi'><span class='kpi-v " + (cls || "") + "'>" + v + "</span><span class='kpi-k'>" + k + "</span></div>";
    };
    var tfl = (a.timeframes || []).map(function (t) {
      return esc(t[0]) + ":<b class='" + (t[1] === "up" ? "pos" : (t[1] === "down" ? "neg" : "dim")) + "'>" + esc(t[1]) + "</b>";
    }).join(" · ") || "—";
    document.getElementById("an-out").innerHTML =
      "<div class='card'><div class='row spb'>" +
      "<h3>" + esc(s.symbol) + " <span class='dim'>" + esc(s.name || "") + "</span></h3>" +
      "<div class='chip-row'>" +
        ["asset " + esc(s.asset_type), esc(s.exchange), esc(s.currency), esc(s.sector || s.asset_type)]
          .filter(Boolean).map(function (c) { return "<span class='chip'>" + c + "</span>"; }).join("") +
      "</div></div>" +
      "<div class='kpi-l'>" + kpi("Bias", esc(a.bias || "flat").toUpperCase(), biasCls) +
        kpi("Score", num(a.score, 1)) + kpi("Last", num(a.last)) +
        kpi("RSI(14)", a.rsi14 == null ? "—" : a.rsi14) +
        kpi("Trend", esc(a.trend || "—"), a.trend === "up" ? "pos" : (a.trend === "down" ? "neg" : "")) +
        kpi("Momentum", a.momentum_pct == null ? "—" : (a.momentum_pct >= 0 ? "+" : "") + num(a.momentum_pct, 2) + "%",
            a.momentum_pct > 0 ? "pos" : (a.momentum_pct < 0 ? "neg" : "")) +
        kpi("Vol (ann)", a.vol_ann_pct == null ? "—" : num(a.vol_ann_pct, 1) + "%") +
        kpi("ATR", a.atr_pct == null ? "—" : num(a.atr_pct, 2) + "%") +
        kpi("Spread", a.spread_bps == null ? "—" : num(a.spread_bps, 1) + "bp") +
        kpi("Anomaly", a.anomaly_score == null ? "—" : num(a.anomaly_score, 1),
            a.anomaly_score >= 15 ? "neg" : "") +
        kpi("Anomalies", (a.anomalies || []).length) + "</div>" +
      "<p class='why'>" + esc(a.reason || a.summary || "") + "</p></div>" +
      "<div class='grid2'>" +
      "<div class='card'><h4>Regime intelligence</h4>" +
        "<p class='dim'>" + esc(a.regime_description || "") + "</p>" +
        "<p><b>Multi-timeframe</b> <span class='dim'>" + esc(a.tf_verdict || "") + "</span></p>" +
        "<p class='kpi-l'>" + tfl + "</p>" +
        (a.leverage ? "<p><b>Leverage note</b> <span class='dim'>" + esc(a.leverage.contract_note || "") + "</span></p>" +
          "<p class='kpi-l'>notional/lot " + num(a.leverage.notional_per_lot) + " · " +
          "tick value/lot " + num(a.leverage.tick_value_per_lot, 4) + "</p>" : "") +
        "</div>" +
      "<div class='card'><h4>Anomaly scan</h4>" +
        ((a.anomalies || []).length ? a.anomalies.map(anBadge).join("<br>") :
          "<p class='kpi-l'>no anomalies — quiet tape</p>") +
        "</div>" +
      renderCotOverlay(a.cot) +
      (rc ? "<div class='card'><h4>Commodity research · " + esc(rc.class || "") + "</h4>" +
        (rc.drivers || []).map(function (dr) { return "<p>◆ <span class='dim'>" + esc(dr) + "</span></p>"; }).join("") +
        "</div>" : "") +
      (ex.code ? "<div class='card'><h4>Venue · " + esc(ex.name || ex.code) + "</h4>" +
        "<p class='kpi-l'>" + esc(ex.code) + " · " + esc(ex.type) + " · " + esc(ex.region || "") + " · " + esc(ex.tz || "") + "</p>" +
        "<p class='dim'>" + esc(ex.notes || "") + "</p>" +
        "</div>" : "") +
      "</div>" +
      "<p class='kpi-l'><a href='#/chart/" + esc(s.symbol) + "'>chart</a> · " +
        "<a href='#/screener'>screener</a> · trade live in <a href='#/scalp-live'>scalp live</a></p>" +
      "<div class='card'><h4>AI analyst</h4>" +
      "<p class='kpi-l'>Runs on the Neon AI Gateway using only the figures above.</p>" +
      "<button type='button' id='an-ai-btn'>Generate brief</button>" +
      "<div id='an-ai-out' style='margin-top:8px'></div></div>";
    var aiBtn = document.getElementById("an-ai-btn");
    if (aiBtn) aiBtn.onclick = function () {
      var out = document.getElementById("an-ai-out");
      aiBtn.disabled = true;
      out.innerHTML = "<p class='kpi-l'>analysing…</p>";
      api("POST", "/api/ai/analysis", { symbol: s.symbol })
        .then(function (r) {
          out.innerHTML = "<div class='why'>" + esc(r.text || "(no text returned)").replace(/\n/g, "<br>") +
            "</div><p class='kpi-l'>model " + esc(r.model) + "</p>";
        })
        .catch(function (e) { out.innerHTML = showErr(e); })
        .then(function () { aiBtn.disabled = false; });
    };
  }

  function pageAnomalies() {
    hideLogin();
    view().innerHTML = "<h2>Anomaly Radar</h2>" +
      "<div class='row'><button type='button' class='primary' id='anm-scan'>Run scan — all instruments</button>" +
      "<span class='kpi-l' id='anm-ts'></span></div>" +
      "<div class='kpi-l' id='anm-sub'>scanning…</div>" +
      "<div id='anm-kinds' class='kpi-l'></div>" +
      "<label style='display:inline-block;margin:8px 0'><input type='checkbox' id='anm-all' style='width:auto'> flagged only (hide clean tape)</label>" +
      "<div id='anm-out'></div>";
    function load() {
      var flaggedOnly = document.getElementById("anm-all") && document.getElementById("anm-all").checked;
      var scanBtn = document.getElementById("anm-scan");
      if (scanBtn) scanBtn.disabled = true;
      document.getElementById("anm-out").innerHTML = "<p class='kpi-l'>scanning all instruments…</p>";
      api("GET", "/api/anomalies?scan=1").then(function (d) {
        if (scanBtn) scanBtn.disabled = false;
        var tsEl = document.getElementById("anm-ts");
        if (tsEl) tsEl.textContent = "last scan " + new Date().toISOString().slice(11, 19) + "Z";
        var all = d.results || [];
        var list = all.filter(function (r) {
          return !flaggedOnly || (Number(r.anomaly_score) || 0) > 0;
        });
        var bySev = d.by_severity || {};
        var kinds = d.kinds || {};
        document.getElementById("anm-sub").innerHTML =
          "<span class='kpi'><b>" + (d.scanned == null ? "—" : d.scanned) + "</b> instruments scanned</span>" +
          "<span class='kpi'><b class='" + (d.flagged ? "neg" : "") + "'>" + (d.flagged == null ? "—" : d.flagged) + "</b> flagged</span>" +
          "<span class='kpi'><b class='pos'>" + (d.clean == null ? "—" : d.clean) + "</b> clean</span>" +
          "<span class='kpi'><b>" + (bySev.high || 0) + "</b> high</span>" +
          "<span class='kpi'><b>" + (bySev.medium || 0) + "</b> medium</span>" +
          "<span class='kpi'><b>" + (bySev.low || 0) + "</b> low</span>" +
          "<span class='dim'>statistical scans: price z-score · range vs ATR · volume z · EWMA vol regime · spread stress · level breaks</span>";
        var kindKeys = Object.keys(kinds).sort(function (a, b) { return kinds[b] - kinds[a]; });
        document.getElementById("anm-kinds").innerHTML = kindKeys.length ?
          kindKeys.map(function (k) { return "<span class='tag'>" + esc(k) + " ×" + kinds[k] + "</span>"; }).join("") : "";
        document.getElementById("anm-out").innerHTML = list.length ? "<table><tr>" +
          "<th>Symbol</th><th>Asset</th><th>Last</th><th>Score</th><th>Bias</th><th>Regime</th><th>Anom</th><th>Events</th></tr>" +
          list.map(function (r) {
            var flag = (r.anomaly_score || 0) >= 1;
            var al = (r.anomalies || []).slice(0, 3);
            return "<tr class='" + (flag ? "" : "clean-row") + "'><td><a href='#/analysis/" + esc(r.symbol) + "'>" + esc(r.symbol) + "</a>" +
              " <span class='dim'>" + esc(r.name || "") + "</span></td>" +
              "<td class='dim'>" + esc(r.asset_type) + "</td><td>" + num(r.last) + "</td><td>" + num(r.score, 1) +
              "</td><td class='" + (r.bias === "long" ? "pos" : (r.bias === "short" ? "neg" : "dim")) + "'>" + esc(r.bias || "flat") +
              "</td><td class='dim'>" + esc(r.regime || "—") + "</td><td><b class='" + ((r.anomaly_score || 0) >= 20 ? "neg" : "") + "'>" +
              num(r.anomaly_score, 1) + "</b></td><td>" + (al.length ? al.map(anBadge).join("<br>") : "<span class='dim'>—</span>") + "</td></tr>";
          }).join("") + "</table>" :
          "<p class='kpi-l'>no anomalies — quiet tape across the universe</p>";
      }).catch(function (e) {
        if (scanBtn) scanBtn.disabled = false;
        document.getElementById("anm-out").innerHTML = showErr(e);
      });
    }
    var box = document.getElementById("anm-all");
    if (box) box.addEventListener("change", load);
    var scanBtn = document.getElementById("anm-scan");
    if (scanBtn) scanBtn.addEventListener("click", load);
    load();
  }

  function emaArr(vals, period) {
    var k = 2 / (period + 1), out = [], prev = null;
    vals.forEach(function (v, i) {
      if (v == null || !isFinite(v)) { out.push(null); return; }
      prev = (prev == null) ? v : v * k + prev * (1 - k);
      out.push(i + 1 >= period ? prev : null);
    });
    return out;
  }
  function vwapArr(candles) {
    var cumPV = 0, cumV = 0;
    return candles.map(function (c) {
      var h = c.h != null ? c.h : c.high, l = c.l != null ? c.l : c.low,
          cl = c.c != null ? c.c : c.close, v = c.v != null ? c.v : (c.volume || 0);
      cumPV += ((h + l + cl) / 3) * v; cumV += v;
      return cumV > 0 ? cumPV / cumV : null;
    });
  }
  function clOf(c) { return c.c != null ? c.c : c.close; }
  function volOf(c) { return c.v != null ? c.v : (c.volume || 0); }

  function pageChart(sym) {
    hideLogin();
    sym = (sym || defaultSymbol() || "").trim().toUpperCase();
    // Resolve the instrument against the LIVE quote feed before drawing
    // anything: a chosen/deep-linked symbol with no real feed falls back
    // to the picker (never an empty chart). state.quotes is empty on a
    // fresh page load, so this must go through the network, not memory.
    api("GET", "/api/quotes").then(function (r) {
      var live = ((r && r.quotes) || []).map(function (q) { return q.symbol; });
      if (sym && live.length && live.indexOf(sym) < 0) sym = "";
      if (!sym) { chartAskForSymbol(); return; }
      chartRender(sym);
    }).catch(function () {
      if (!sym) { chartAskForSymbol(); return; }
      chartRender(sym);
    });
  }

  function chartAskForSymbol() {
      // No default instrument exists yet (fresh device, no quote feed):
      // ask for one. Nothing here hardcodes a symbol.
      view().innerHTML = "<h2>Chart</h2>" +
        "<p class='kpi-l'>Choose an instrument (no hardcoded default):</p>" +
        "<div class='row'><input id='chart-sym-pick' list='chart-sym-list' " +
        "autocomplete='off' spellcheck='false' placeholder='SYMBOL' size='12'>" +
        "<datalist id='chart-sym-list'></datalist>" +
        "<button type='button' id='chart-sym-go' class='primary'>Open chart</button></div>";
      // Offer only instruments with REAL live data (the quotes endpoint
      // is provenance-gated on live nodes), so the picker cannot lead
      // to an empty chart. Fall back to the full catalog only when the
      // quote feed is unavailable.
      api("GET", "/api/quotes").then(function (r) {
        var syms = (r && r.quotes) || [];
        var list = syms.map(function (q) { return q.symbol; });
        if (!list.length) {
          return api("GET", "/api/symbols").then(function (d) {
            return ((d && (d.symbols || d.items)) || []).map(function (s) {
              return typeof s === "string" ? s : (s.symbol || s.name);
            });
          });
        }
        return list;
      }).then(function (syms) {
        var dl = document.getElementById("chart-sym-list");
        if (!dl) return;
        dl.innerHTML = (syms || []).map(function (s) {
          return s ? "<option value='" + esc(s) + "'></option>" : "";
        }).join("");
      }).catch(function () {});
      var go = function () {
        var v = (document.getElementById("chart-sym-pick") || {}).value;
        var s = (v || "").trim().toUpperCase();
        if (s) {
          rememberSymbol(s);  // explicit operator choice
          location.hash = "#/chart/" + encodeURIComponent(s);
        }
      };
      var b = document.getElementById("chart-sym-go");
      if (b) b.onclick = go;
      var inp = document.getElementById("chart-sym-pick");
      if (inp) inp.onkeydown = function (e) { if (e.key === "Enter") go(); };
  }

  function chartRender(sym) {
    view().innerHTML = "<h2>Chart " + esc(sym) + "</h2><div id='ticker'></div>" +
      "<div id='qp' class='quote-grid'></div>" +
      "<div id='cstats' class='kpi-l'>loading…</div>" +
      "<div id='c-regime' class='kpi-l'></div>" +
      "<div id='c-pos' class='kpi-l'></div>" +
      "<div class='row'><label><input type='checkbox' id='ov-e9' checked style='width:auto'> EMA9</label>" +
      "<label><input type='checkbox' id='ov-e21' checked style='width:auto'> EMA21</label>" +
      "<label><input type='checkbox' id='ov-vw' checked style='width:auto'> VWAP</label>" +
      "<label><input type='checkbox' id='ov-bb' style='width:auto'> Bollinger(20)</label>" +
      "<label><input type='checkbox' id='ov-rsi' checked style='width:auto'> RSI(14)</label>" +
      "<label><input type='checkbox' id='ov-vol' checked style='width:auto'> Volume</label>" +
      "<label><input type='checkbox' id='ov-macd' checked style='width:auto'> MACD</label>" +
      "<label><input type='checkbox' id='ov-atr' style='width:auto'> ATR</label>" +
      "<label><input type='checkbox' id='ov-dd' style='width:auto'> Drawdown</label>" +
      "<label>TF <select id='c-tf'><option value='1m'>1m</option>" +
      "<option value='1h'>1h</option>" +
      "<option value='1d'>1d</option>" +
      "<option value='1y'>1y</option>" +
      "<option value='5y'>5y</option>" +
      "<option value='10y'>10y</option>" +
      "<option value='15y'>15y</option>" +
      "<option value='20y'>20y</option>" +
      "<option value='25y'>25y</option>" +
      "<option value='30y'>30y</option></select></label>" +
      "<label>Limit <input id='c-lim' type='number' value='200' style='width:90px'></label>" +
      "<button id='c-go' type='button'>Reload</button>" +
      "<button type='button' id='c-inf'>30y inference</button></div>" +
      "<div id='c-inf-out' class='kpi-l' style='display:none'></div>" +
      "<canvas class='chart' id='c-inf-cv' style='display:none;height:220px'></canvas>" +
      "<canvas class='chart' id='cv'></canvas>" +
      "<canvas class='rsi' id='rsi' style='margin-top:8px'></canvas>" +
      "<canvas class='rsi' id='vol' style='margin-top:8px'></canvas>" +
      "<canvas class='rsi' id='macd' style='margin-top:8px'></canvas>" +
      "<canvas class='rsi' id='atr' style='margin-top:8px'></canvas>" +
      "<canvas class='rsi' id='dd' style='margin-top:8px'></canvas>" +
      "<div id='cerr'></div><h3>News — " + esc(sym) + "</h3><div id='cnews' class='kpi-l'>loading…</div>";
    var closes = [], vols = [], raw = [], reg = null, posCtx = null;

    // Position + cost line under the chart.
    //
    // The cost figure is the point of the panel. A signal that looks good
    // on a chart is not a trade until it clears the round trip, and a
    // dislocation of a few bps against a ~70 bps round trip is not a small
    // edge -- it is a reason not to trade. Showing gross without the cost
    // beside it invites exactly the mistake the significance engine exists
    // to prevent.
    function posCaption(c) {
      if (!c) return "";
      var bits = [];
      var p = c.position;
      if (p && p.qty) {
        var side = p.qty >= 0 ? "LONG" : "SHORT";
        var pnl = c.unrealized_pnl;
        bits.push(side + " " + num(Math.abs(p.qty), 4) + " @ " +
          num(p.avg_price));
        bits.push("unrealised " +
          (pnl == null ? "—" : ((pnl >= 0 ? "+" : "") + num(pnl) + " " +
            (c.currency || ""))).trim());
      } else {
        bits.push("flat");
      }
      if (c.round_trip_cost_bps != null) {
        bits.push("round-trip cost " + num(c.round_trip_cost_bps, 1) + " bps");
      }
      return "<span class='dim'>" + esc(bits.join(" · ")) + "</span>";
    }
    // Caption under the regime strip. It reports the *basis*, because a
    // threshold drawn from a fallback constant and one estimated from this
    // instrument's own history mean very different things, and a chart that
    // looked identical either way would hide which one it was showing.
    function regCaption(c) {
      if (!c || !c.series || !c.series.length) return "";
      var r = c.regime || {};
      var rs = c.resolution || {};
      var flagged = c.series.filter(function (x) { return x.anomaly; }).length;
      var state = r.basis === "estimated"
        ? "cuts p95/p05 = " + (r.expansion || 0).toFixed(2) + " / " +
          (r.compression || 0).toFixed(2) + " (estimated)"
        : "cuts " + (r.expansion || 0).toFixed(2) + " / " +
          (r.compression || 0).toFixed(2) + " (FALLBACK constants)";
      // State the interval the bar-counted windows were counted in. On a
      // daily chart a "60-bar window" is a quarter, not an hour, and the
      // reader cannot work that out from the picture.
      var win = "";
      if (rs.regime_window_bars != null) {
        win = " · " + (rs.label || c.tf || "") + " bars, " +
          rs.regime_window_bars + "-bar window";
        if (rs.ewma_half_life_hours != null) {
          var hl = rs.ewma_half_life_hours;
          win += " · vol half-life " +
            (hl >= 48 ? (hl / 24).toFixed(0) + "d" : hl.toFixed(1) + "h");
        }
      }
      return "<span class='dim'>regime strip: red = expansion, blue = " +
        "compression · " + esc(state) + esc(win) + " · spike cut " +
        (c.cut_z || 0).toFixed(2) + " sigma · " + flagged +
        " flagged bar(s)" +
        (c.kurtosis != null ? " · kurtosis " + (c.kurtosis).toFixed(2) : "") +
        "</span>";
    }
    function bbArr(vals, period) {
      var up = [], dn = [], i;
      for (i = 0; i < vals.length; i++) {
        if (i + 1 < period) { up.push(null); dn.push(null); continue; }
        var w = vals.slice(i + 1 - period, i + 1);
        var m = w.reduce(function (a, b) { return a + b; }, 0) / period;
        var sd = Math.sqrt(w.reduce(function (a, b) { return a + (b - m) * (b - m); }, 0) / period);
        up.push(m + 2 * sd); dn.push(m - 2 * sd);
      }
      return { up: up, dn: dn };
    }
    function render() {
      var e9 = document.getElementById("ov-e9").checked ? emaArr(closes, 9) : null;
      var e21 = document.getElementById("ov-e21").checked ? emaArr(closes, 21) : null;
      var vw = document.getElementById("ov-vw").checked ? vwapArr(raw) : null;
      var bands = [];
      if (document.getElementById("ov-bb").checked) {
        var bb = bbArr(closes, 20);
        bands = [{ data: bb.up, color: "#8b949e" }, { data: bb.dn, color: "#8b949e" }];
      }
      try {
        drawCandles(document.getElementById("cv"), raw, e9, e21, vw,
          { title: sym, bands: bands, regime: reg, position: posCtx });
        function panel(id, on, fn) {
          var el = document.getElementById(id);
          if (!el) return;
          if (!on) { el.style.display = "none"; return; }
          el.style.display = "";
          try { fn(el); } catch (e) { /* panel optional */ }
        }
        panel("rsi", document.getElementById("ov-rsi").checked, function (el) { drawRSI(el, raw); });
        panel("vol", document.getElementById("ov-vol").checked, function (el) { drawVolume(el, raw); });
        panel("macd", document.getElementById("ov-macd").checked, function (el) { drawMACD(el, closes); });
        panel("atr", document.getElementById("ov-atr").checked, function (el) { drawATR(el, raw); });
        panel("dd", document.getElementById("ov-dd").checked, function (el) { drawDrawdown(el, closes); });
      } catch (e) { document.getElementById("cerr").innerHTML = showErr(e); }
    }
    function load() {
      var lim = document.getElementById("c-lim").value || 200;
      var tf = (document.getElementById("c-tf") || {}).value || "1m";
      document.getElementById("cstats").textContent = "loading…";
      // Long horizons (1y..30y) read the tiered long-memory store --
      // the same endpoint every node serves -- instead of the chart
      // candle endpoint.
      var mYears = /^(\d+)y$/.exec(tf);
      if (mYears) {
        api("GET", "/api/history?symbol=" + encodeURIComponent(sym) +
            "&years=" + encodeURIComponent(mYears[1]) + "&tf=auto")
          .then(function (data) {
            raw = data.candles || [];
            closes = raw.map(clOf); vols = raw.map(volOf);
            var used = data.tier_used || "1d";
            if (!raw.length) {
              document.getElementById("cstats").textContent =
                "no " + mYears[1] + "y history for " + sym +
                " (long memory builds from the live tick stream; " +
                "operator backfill adds older real data)";
              render(); return;
            }
            var first = closes[0], last = closes[closes.length - 1];
            var hi = Math.max.apply(null, raw.map(function (c) { return c.h != null ? c.h : c.high; }));
            var lo = Math.min.apply(null, raw.map(function (c) { return c.l != null ? c.l : c.low; }));
            var chg = last - first, pct = first ? chg / first * 100 : 0;
            document.getElementById("cstats").innerHTML =
              "long memory · " + esc(mYears[1]) + "y window · tier=" + esc(used) +
              " · n=" + raw.length +
              " · window≈" + esc(String(data.window_years || "?")) + "y" +
              " · last=" + num(last) + " · chg=" + (chg >= 0 ? "+" : "") + num(chg) +
              " (" + (pct >= 0 ? "+" : "") + pct.toFixed(2) + "%) · range " + num(lo) + "–" + num(hi);
            render();
          })
          .catch(function (e) {
            document.getElementById("cerr").innerHTML = showErr(e);
          });
        return;
      }
      // All chart resolutions (1m/1h/1d) read the REAL tiered long
      // memory of the live tick stream via /api/history -- never the
      // synthetic candle tables. On the hosted deployment this proxies
      // to the edge node, so the chart shows exactly the bars the live
      // feed produced (and nothing when the edge is offline).
      var yearsByTf = { "1m": 1, "1h": 1, "1d": 5 };
      var years = yearsByTf[tf] || 1;
      api("GET", "/api/history?symbol=" + encodeURIComponent(sym) +
          "&tf=" + encodeURIComponent(tf) +
          "&years=" + encodeURIComponent(years) +
          "&limit=" + encodeURIComponent(lim))
        .then(function (data) {
          raw = data.candles || [];
          closes = raw.map(clOf); vols = raw.map(volOf);
          if (!raw.length) {
            document.getElementById("cstats").textContent =
              "no " + tf + " bars for " + sym +
              " in the live stream's long memory yet";
            render(); return;
          }
          var used = data.tier_used || tf;
          var first = closes[0], last = closes[closes.length - 1];
          var hi = Math.max.apply(null, raw.map(function (c) { return c.h != null ? c.h : c.high; }));
          var lo = Math.min.apply(null, raw.map(function (c) { return c.l != null ? c.l : c.low; }));
          var chg = last - first, pct = first ? chg / first * 100 : 0;
          var avgV = vols.reduce(function (a, b) { return a + b; }, 0) / vols.length;
          document.getElementById("cstats").innerHTML = "tf=" + esc(used) +
            " · n=" + raw.length +
            " · last=" + num(last) + " · chg=" + (chg >= 0 ? "+" : "") + num(chg) +
            " (" + (pct >= 0 ? "+" : "") + pct.toFixed(2) + "%) · range " + num(lo) + "–" + num(hi) +
            " · avgVol=" + num(avgV, 0);
          // Position + round-trip cost. Independent of resolution: the entry
      // price and the cost figure are properties of the position, not of
      // the bar interval, so this runs for 1m and 1d alike.
      api("GET", "/api/chart_position?symbol=" + encodeURIComponent(sym))
        .then(function (c) {
          if (used !== tf) return;      // a slower response lost the race
          posCtx = (c && c.position) ? c : null;
          var host = document.getElementById("c-pos");
          if (host) host.innerHTML = posCaption(c);
          render();
        })
        .catch(function () {
          posCtx = null;
          var h = document.getElementById("c-pos");
          if (h) h.innerHTML = "";
        });

      // Regime + anomaly context, at whatever resolution is on screen.
      //
      // This previously refused tf=1d outright, on the reasoning that a
      // 60-bar regime window meant "one hour" and would become "three
      // months". That ambiguity was real but the refusal was the wrong
      // response: the window is a bar count and means 60 bars of whatever
      // is loaded, which is a legitimate question at either resolution.
      //
      // The engine now reports the interval it counted in -- the windows,
      // and the EWMA half-life in both bars and wall-clock -- so the
      // caption states the basis instead of the panel deciding for the
      // reader which question is being asked.
      api("GET", "/api/chart_context?symbol=" + encodeURIComponent(sym) +
          "&tf=" + encodeURIComponent(used) +
          "&limit=" + encodeURIComponent(lim))
        .then(function (c) {
          if (used !== tf) return;      // a slower response lost the race
          reg = (c && c.series && c.series.length) ? c : null;
          var host = document.getElementById("c-regime");
          if (host) host.innerHTML = reg ? regCaption(reg) : "";
          render();
        })
        .catch(function () {
          reg = null;
          var h2 = document.getElementById("c-regime");
          if (h2) h2.innerHTML = "";
        });

      var q0 = raw[0];
      var o0 = q0.o != null ? q0.o : q0.open;
      var totV = vols.reduce(function (a, b) { return a + b; }, 0);
      document.getElementById("qp").innerHTML =
        "<div class='quote-cell'><div class='k'>Last</div><div class='v' id='qp-last'>" + num(last) + "</div></div>" +
        "<div class='quote-cell'><div class='k'>Chg%</div><div class='v " + (pct >= 0 ? "up" : "down") + "'>" +
        (pct >= 0 ? "+" : "") + pct.toFixed(2) + "%</div></div>" +
        "<div class='quote-cell'><div class='k'>Open</div><div class='v'>" + num(o0) + "</div></div>" +
        "<div class='quote-cell'><div class='k'>High</div><div class='v'>" + num(hi) + "</div></div>" +
            "<div class='quote-cell'><div class='k'>Low</div><div class='v'>" + num(lo) + "</div></div>" +
            "<div class='quote-cell'><div class='k'>Volume</div><div class='v'>" + num(totV, 0) + "</div></div>" +
            "<div class='quote-cell'><div class='k'>Candles</div><div class='v'>" + raw.length + "</div></div>";
          render();
          api("GET", "/api/news?symbol=" + encodeURIComponent(sym) + "&limit=8")
            .then(function (nd) { renderNews(document.getElementById("cnews"), nd); })
            .catch(function () {
              document.getElementById("cnews").textContent = "news unavailable";
            });
        }).catch(function (e) { document.getElementById("cerr").innerHTML = showErr(e); });
    }
    ["ov-e9", "ov-e21", "ov-vw", "ov-bb", "ov-rsi", "ov-vol", "ov-macd", "ov-atr", "ov-dd"].forEach(function (id) {
      document.getElementById(id).onchange = render;
    });
    document.getElementById("c-go").onclick = load;
    // 30-year forward inference from the node's own long memory. The
    // result is a statistical projection (inference), never a forecast.
    document.getElementById("c-inf").onclick = function () {
      var out = document.getElementById("c-inf-out");
      var cv = document.getElementById("c-inf-cv");
      out.style.display = "";
      out.textContent = "running 30-year inference over the node's history…";
      api("GET", "/api/inference/longterm?symbol=" + encodeURIComponent(sym) +
          "&horizon_years=30")
        .then(function (p) {
          if (typeof drawInference !== "function") {
            out.textContent = "inference chart module missing";
            return;
          }
          drawInference(cv, p);
          cv.style.display = "";
          var term = p.terminal || {};
          var pctFn = function (v) { return num(v, 2); };
          out.innerHTML =
            "30-year inference · method: " + esc(p.method) +
            " · history " + esc(String(p.history_years)) + "y (" + p.history_bars + " bars)" +
            " · hist vol " + esc(String((p.annualized_vol_hist * 100).toFixed(1))) + "%/y" +
            " · terminal p5 " + pctFn(term.p5) + " / p50 " + pctFn(term.p50) +
            " / p95 " + pctFn(term.p95) +
            " · <span class='sim-mark'>" + esc(p.disclaimer) + "</span>";
        })
        .catch(function (e) {
          out.textContent = "inference unavailable: " + e.message;
          cv.style.display = "none";
        });
    };
    load();
    startSSE(function (q, html, prev) {
      if (q.symbol !== sym) return;
      var t = document.getElementById("ticker");
      if (t) t.innerHTML = "<span class='badge'>" + esc(sym) + " bid " + num(q.bid) +
        " ask " + num(q.ask) + " last " + num(q.last != null ? q.last : q.ask) + "</span>";
      var qp = document.getElementById("qp-last");
      if (qp) {
        var last = q.last != null ? q.last : q.ask;
        var pl = prev ? (prev.last != null ? prev.last : prev.ask) : null;
        qp.textContent = num(last);
        qp.className = "v" + ((pl != null && last != null && last !== pl) ? (last > pl ? " up" : " down") : "");
      }
    });
  }

  // The method list is NOT duplicated here. It is rendered entirely from
  // GET /api/strategies, which merges the engine's canonical metadata
  // (real param defaults, mode, description) with the DB row. A local
  // copy is what previously drifted: it advertised hand-tuned defaults
  // under wrong names (window/zscore instead of period/entry_z) and
  // labelled stub methods as wired.

  function pageScalpLab() {
    hideLogin();
    var lastSymbol = defaultSymbol();

    // The preview and backtest endpoints both key off a symbol. Without
    // one in the request every button returned "strategy and symbol
    // required", so the symbol is chosen once here and shared by all
    // cards rather than retyped per strategy.
    view().innerHTML = "<h2>Scalp Lab</h2>" +
      "<p class='page-purpose'><b>Research.</b> Ask each method what it would signal on stored candles. Nothing here places an order &mdash; use Scalp Live to trade.</p>" +
      "<div class='card lab-bar'>" +
      "<label>Symbol " +
      "<input id='lab-sym' list='lab-sym-list' value='" + esc(lastSymbol) + "' " +
      "autocomplete='off' spellcheck='false' size='10'>" +
      "<datalist id='lab-sym-list'></datalist></label>" +
      "<span id='lab-quote' class='lab-quote' aria-live='polite'>—</span>" +
      "<button type='button' id='lab-refresh'>Refresh quote</button>" +
      "</div>" +
      "<p class='muted'>Every card previews the same symbol against the stored " +
      "daily candles and the latest quote, using the same engine the " +
      "backtester uses — so a preview cannot disagree with the research.</p>" +
      "<div id='lab-cards'><p class='muted'>loading methods…</p></div>";

    var symInput = document.getElementById("lab-sym");
    var quoteOut = document.getElementById("lab-quote");
    var cardsOut = document.getElementById("lab-cards");

    function symbol() {
      return (symInput && symInput.value ? symInput.value : "").trim().toUpperCase();
    }

    // Parse params, and *say so* when the JSON is bad. The old code
    // swallowed a parse error and silently sent {}, so a typo looked
    // like a strategy that ignored its settings.
    function paramsFor(name) {
      var el = view().querySelector("input[data-params-for='" + name + "']");
      var hint = view().querySelector("p[data-hint-for='" + name + "']");
      var raw = el && el.value ? el.value.trim() : "";
      if (!raw) { if (hint) hint.textContent = ""; return {}; }
      try {
        var v = JSON.parse(raw);
        if (v === null || typeof v !== "object" || Array.isArray(v)) {
          throw new Error("params must be a JSON object");
        }
        if (hint) hint.textContent = "";
        return v;
      } catch (e) {
        if (hint) {
          hint.innerHTML = "<span class='error'>bad params JSON: " +
            esc(e.message) + "</span>";
        }
        return null;
      }
    }

    function setOut(name, html) {
      var out = view().querySelector("div[data-out='" + name + "']");
      if (out) out.innerHTML = html;
    }

    // Render a signal as a decision, not a JSON blob.
    function renderSignal(r) {
      if (r.stub) {
        return "<p class='muted'>This method has no live logic yet — the " +
          "tier badge marks the upgrade path, not a working strategy.</p>";
      }
      var sig = String(r.signal || "flat").toLowerCase();
      var cls = sig === "buy" ? "sig-buy" : (sig === "sell" ? "sig-sell" : "sig-flat");
      var label = sig === "buy" ? "BUY" : (sig === "sell" ? "SELL" : "FLAT");
      var rows = "";
      function kv(k, v) {
        if (v == null || v === "") return "";
        return "<div class='kv'><span>" + esc(k) + "</span><b>" + esc(v) + "</b></div>";
      }
      rows += kv("reason", r.reason);
      if (r.qty != null) rows += kv("qty", r.qty);
      if (r.last != null) rows += kv("last", num(r.last, 2));
      if (r.bid != null && r.ask != null) {
        rows += kv("bid / ask", num(r.bid, 2) + " / " + num(r.ask, 2));
      }
      if (r.spread_bps != null) rows += kv("spread", r.spread_bps + " bps");
      rows += kv("bars", r.bars);
      if (r.source && r.source !== "engine") rows += kv("source", r.source);
      return "<div class='sig " + cls + "'><span class='sig-label'>" + label +
        "</span><div class='sig-body'>" +
        (rows || "<span class='muted'>no detail</span>") + "</div></div>";
    }

    // Metric keys come from engines/backtest.py: trades, wins, win_rate,
    // pf, maxDD, sharpe, cagr, avg_hold. Guessed names here rendered an
    // almost-empty panel, so the labels are pinned to that exact set.
    function renderMetrics(m, equity) {
      m = m || {};
      var parts = [];
      function add(k, v, d) {
        if (v == null || (typeof v === "number" && !isFinite(v))) return;
        parts.push("<div class='kv'><span>" + esc(k) + "</span><b>" +
          esc(num(v, d)) + "</b></div>");
      }
      add("trades", m.trades, 0);
      add("wins", m.wins, 0);
      add("win rate", m.win_rate == null ? null : (m.win_rate * 100), 1);
      add("profit factor", m.pf, 2);
      add("sharpe", m.sharpe, 2);
      add("max drawdown", m.maxDD == null ? null : (m.maxDD * 100), 2);
      add("cagr", m.cagr == null ? null : (m.cagr * 100), 2);
      add("avg hold", m.avg_hold, 0);
      // Net change comes off the equity curve, which is the only place
      // the realised P&L actually lands.
      if (Array.isArray(equity) && equity.length > 1) {
        var first = Number(equity[0]), last = Number(equity[equity.length - 1]);
        if (isFinite(first) && isFinite(last) && first !== 0) {
          add("net return", ((last - first) / Math.abs(first)) * 100, 2);
        }
      }
      if (!parts.length) {
        return "<p class='muted'>Backtest ran but returned no metrics.</p>";
      }
      return "<div class='metrics'>" + parts.join("") + "</div>";
    }

    function updateQuote() {
      var s = symbol();
      if (!quoteOut) return;
      if (!s) { quoteOut.textContent = "—"; return; }
      quoteOut.textContent = "loading…";
      api("GET", "/api/quote?symbol=" + encodeURIComponent(s))
        .then(function (q) {
          if (!quoteOut) return;
          if (!q || q.last == null) {
            quoteOut.innerHTML = "<span class='error'>no quote for " + esc(s) + "</span>";
            return;
          }
          var txt = num(q.last, 2);
          if (q.bid != null && q.ask != null) {
            txt += "  bid " + num(q.bid, 2) + " / ask " + num(q.ask, 2);
          }
          if (q.spread_bps != null) txt += "  (" + q.spread_bps + " bps)";
          quoteOut.textContent = txt;
        })
        .catch(function (e) {
          if (quoteOut) quoteOut.innerHTML = showErr(e);
        });
    }

    function wireCard(name) {
      view().querySelectorAll("button[data-preview='" + name + "']").forEach(function (b) {
        b.onclick = function () {
          var sym = symbol();
          if (!sym) { setOut(name, "<p class='error'>enter a symbol</p>"); return; }
          var params = paramsFor(name);
          if (params === null) return;             // hint already explains
          b.disabled = true;
          setOut(name, "<p class='muted'>computing…</p>");
          api("POST", "/api/signals/preview",
              { strategy: name, symbol: sym, params: params })
            .then(function (r) { setOut(name, renderSignal(r)); })
            .catch(function (e) { setOut(name, showErr(e)); })
            .then(function () { b.disabled = false; });
        };
      });
      view().querySelectorAll("button[data-run='" + name + "']").forEach(function (b) {
        b.onclick = function () {
          var sym = symbol();
          if (!sym) { setOut(name, "<p class='error'>enter a symbol</p>"); return; }
          var params = paramsFor(name);
          if (params === null) return;
          b.disabled = true;
          setOut(name, "<p class='muted'>backtesting stored candles…</p>");
          api("POST", "/api/backtests",
              { strategy: name, symbol: sym, params: params })
            .then(function (r) {
              var id = r.id != null ? r.id : (r.backtest && r.backtest.id);
              setOut(name, renderMetrics(r.metrics, r.equity) +
                "<p class='muted'>saved — <a href='#/backtests'>Backtests" +
                (id ? " #" + esc(id) : "") + "</a></p>");
            })
            .catch(function (e) { setOut(name, showErr(e)); })
            .then(function () { b.disabled = false; });
        };
      });
      view().querySelectorAll("button[data-ai='" + name + "']").forEach(function (b) {
        b.onclick = function () {
          var sym = symbol();
          if (!sym) { setOut(name, "<p class='error'>enter a symbol</p>"); return; }
          var params = paramsFor(name);
          if (params === null) return;
          b.disabled = true;
          setOut(name, "<p class='muted'>asking the AI reviewer…</p>");
          api("POST", "/api/ai/strategy", { strategy: name, symbol: sym, params: params })
            .then(function (r) {
              setOut(name, "<div class='why'>" + esc(r.text || "(no text returned)").replace(/\n/g, "<br>") +
                "</div><p class='kpi-l'>model " + esc(r.model) + " · verdict " +
                esc((r.backtest && r.backtest.significance && r.backtest.significance.verdict) || "unproven") + "</p>");
            })
            .catch(function (e) { setOut(name, showErr(e)); })
            .then(function () { b.disabled = false; });
        };
      });
    }

    api("GET", "/api/strategies")
      .then(function (r) {
        var items = (r && r.strategies) || [];
        if (!items.length) {
          cardsOut.innerHTML = "<p class='error'>no strategies configured</p>";
          return;
        }
        cardsOut.innerHTML = "<div class='cards'>" + items.map(function (m) {
          var stub = String(m.mode || "") === "stub";
          var ok = m.allowed !== false;
          var name = String(m.name || "");
          return "<div class='card lab-card" + (ok ? "" : " locked") + "'>" +
            "<h3>" + esc(m.display_name || name) + "</h3>" +
            "<span class='badge " + (stub ? "stub" : "wired") + "'>" +
            (stub ? "no logic yet" : "wired") + "</span> " +
            "<span class='badge'>" + esc(m.tier_required || "Free") + "+</span>" +
            (m.description ? "<p class='muted'>" + esc(m.description) + "</p>" : "") +
            (ok ? "" : "<p class='error'>Upgrade required for your tier.</p>") +
            "<label class='lab-params'>params " +
            "<input data-params-for='" + esc(name) + "' " +
            "value='" + esc(JSON.stringify(m.params || {})) + "' " +
            "spellcheck='false' autocomplete='off'></label>" +
            "<p class='lab-hint' data-hint-for='" + esc(name) + "'></p>" +
            "<div class='row'>" +
            "<button type='button' class='primary' data-preview='" + esc(name) + "'" +
            (ok ? "" : " disabled") + ">Preview signal</button>" +
            "<button type='button' data-run='" + esc(name) + "'" +
            (ok ? "" : " disabled") + ">Run backtest</button>" +
            "<button type='button' data-ai='" + esc(name) + "'" +
            (ok ? "" : " disabled") + ">AI review</button></div>" +
            "<div data-out='" + esc(name) + "' aria-live='polite'></div></div>";
        }).join("") + "</div>";
        items.forEach(function (m) { wireCard(String(m.name || "")); });
      })
      .catch(function (e) {
        cardsOut.innerHTML = showErr(e);
      });

    if (symInput) {
      symInput.oninput = function () { rememberSymbol(symbol()); updateQuote(); };
      symInput.onkeydown = function (e) { if (e.key === "Enter") updateQuote(); };
    }
    var refreshBtn = document.getElementById("lab-refresh");
    if (refreshBtn) refreshBtn.onclick = updateQuote;
    updateQuote();

    api("GET", "/api/symbols")
      .then(function (r) {
        var dl = document.getElementById("lab-sym-list");
        var items = (r && (r.symbols || r.items)) || [];
        if (!dl) return;
        dl.innerHTML = items.map(function (s) {
          var sym = typeof s === "string" ? s : (s.symbol || s.name);
          return sym ? "<option value='" + esc(sym) + "'></option>" : "";
        }).join("");
      })
      .catch(function () { /* autocomplete is optional */ });
  }

  // The instrument Scalp Live opens on when no deep link names one is
  // the operator's last-used symbol, else the most liquid instrument in
  // the live quote feed (defaultSymbol()). No symbol name is hardcoded.

  // pageScalpLive(symbol, side)
  //
  // `symbol` and `side` arrive from a deep link, e.g. the Buy link on a
  // position row (#/scalp-live/BTCUSD/buy). Arriving with a side armed
  // does NOT place an order: it pre-fills the ticket and highlights the
  // matching button, because a navigation link that fires a trade on
  // arrival is how an operator ends up buying something they only meant
  // to look at.
  function pageScalpLive(presetSymbol, presetSide, presetQty) {
    hideLogin();
    var armedSide = (presetSide === "buy" || presetSide === "sell")
      ? presetSide : null;
    var preset = (presetSymbol || "").trim().toUpperCase();
    // No deep link: open on the dynamic default, never a hardcoded name.
    if (!preset) preset = defaultSymbol();
    // A trading ticket needs the market and the book in front of the
    // operator: what it costs right now, what they already hold, and
    // what a click will actually do. The previous ticket sent the
    // symbol, qty and an auto-set confirm:true with no price, no
    // position context and no second look at a live order.
    view().innerHTML = "<h2>Scalp Live</h2>" +
      "<p class='page-purpose'><b>Execution.</b> Live price, live chart and the order ticket for the symbol below. Paper unless you switch to live and confirm.</p>" +
      "<div id='ticker'></div>" +
      "<div class='lab-bar card'>" +
      "<label>Symbol " +
      "<input id='t-sym' list='t-sym-list' value='" + esc(preset) + "'" +
      " autocomplete='off' spellcheck='false' size='10'>" +
      "<datalist id='t-sym-list'></datalist></label>" +
      "<span id='t-price' class='lab-quote' aria-live='polite'>—</span>" +
      "<span id='t-cash' class='badge' title='cash balance'>cash —</span>" +
      "<span id='t-live' class='badge'>—</span>" +
      "<button type='button' id='t-refresh-mkt'>Reload chart</button>" +
      "</div>" +
      "<div class='card live-chart-card'>" +
      "<div id='t-mkt' class='quote-grid'></div>" +
      "<div class='row live-chart-ctl'>" +
      "<label>Range " +
      "<select id='t-bars'><option value='90'>90</option>" +
      "<option value='180' selected>180</option>" +
      "<option value='360'>360</option></select></label>" +
      "<label><input type='checkbox' id='t-ov-e9' checked style='width:auto'> EMA9</label>" +
      "<label><input type='checkbox' id='t-ov-e21' checked style='width:auto'> EMA21</label>" +
      "<label><input type='checkbox' id='t-ov-vw' checked style='width:auto'> VWAP</label>" +
      "<span id='t-cstats' class='kpi-l'>loading chart…</span>" +
      "</div>" +
      "<canvas class='chart' id='t-cv'></canvas>" +
      "<div id='t-cerr'></div>" +
      "</div>" +
      "<div class='grid2'>" +
      "<div class='card'><h3>Ticket</h3>" +
      "<div class='kv'><span>position</span><b id='t-pos'>no position</b></div>" +
      "<label>Qty <input id='t-qty' type='number' value='1' min='0' step='any'></label>" +
      "<label>Order type <select id='t-type'>" +
      "<option value='market'>market</option>" +
      "<option value='limit'>limit</option>" +
      "<option value='stop'>stop</option></select></label>" +
      "<label id='t-pricewrap' hidden>Limit price " +
      "<input id='t-price-in' type='number' step='any'></label>" +
      "<label>Mode <select id='t-mode'>" +
      "<option value='paper'>paper</option>" +
      "<option value='live'>live</option></select></label>" +
      "<p id='t-est' class='lab-hint'></p>" +
      "<div class='row'>" +
      "<button class='buy' id='t-buy' type='button'>Buy</button>" +
      "<button class='sell' id='t-sell' type='button'>Sell</button>" +
      "<button class='danger' id='t-flat' type='button'>Flatten all</button>" +
      "</div>" +
      "<div id='t-out' aria-live='polite'></div></div>" +

      "<div class='card'><h3>Position</h3><div id='t-hold'>—</div>" +
      "<div class='row'><button id='t-refresh' type='button'>Refresh</button></div>" +
      "<h3>Positions</h3><div id='t-positions' class='muted'>loading…</div>" +
      "<h3>Recent fills</h3><div id='t-fills' class='muted'>—</div>" +
      "</div></div>" +
      "<div id='t-confirm-host'></div>";

    var symEl = document.getElementById("t-sym");
    var qtyEl = document.getElementById("t-qty");
    var typeEl = document.getElementById("t-type");
    var priceWrap = document.getElementById("t-pricewrap");
    var priceIn = document.getElementById("t-price-in");
    var modeEl = document.getElementById("t-mode");
    var priceOut = document.getElementById("t-price");
    var cashOut = document.getElementById("t-cash");
    var liveOut = document.getElementById("t-live");
    var posOut = document.getElementById("t-pos");
    var estOut = document.getElementById("t-est");
    var outHost = document.getElementById("t-out");
    function out(html) { if (outHost) outHost.innerHTML = html; }
    var posHost = document.getElementById("t-positions");
    var fillHost = document.getElementById("t-fills");
    var holdOut = document.getElementById("t-hold");
    var confirmHost = document.getElementById("t-confirm-host");

    var lastBook = null;      // latest quote for the ticket symbol
    var lastTf = "1m";        // resolution the API actually served
    var portfolio = null;     // last /api/portfolio payload
    var posEnteredAt = null;  // when the current position was opened

    function symbol() {
      return (symEl && symEl.value ? symEl.value : "").trim().toUpperCase();
    }
    function qty() {
      var v = parseFloat(qtyEl && qtyEl.value);
      return isFinite(v) ? v : NaN;
    }
    function pos() {
      if (!portfolio || !symbol()) return null;
      var s = symbol();
      var list = portfolio.positions || [];
      for (var i = 0; i < list.length; i++) {
        if (String(list[i].symbol).toUpperCase() === s &&
            parseFloat(list[i].qty) !== 0) return list[i];
      }
      return null;
    }
    function mid() {
      if (lastBook) {
        if (lastBook.bid != null && lastBook.ask != null) {
          var m = (Number(lastBook.bid) + Number(lastBook.ask)) / 2;
          if (isFinite(m) && m > 0) return m;
        }
        if (lastBook.last != null && Number(lastBook.last) > 0) return Number(lastBook.last);
      }
      var p = pos();
      if (p && p.last) return Number(p.last);
      return null;
    }

    function renderPosition() {
      var p = pos();
      if (!p) {
        posOut.textContent = "no position";
        posOut.className = "";
        holdOut.innerHTML = "<span class='muted'>flat in " + esc(symbol() || "—") + "</span>";
        return;
      }
      var q = Number(p.qty) || 0;
      var avg = Number(p.avg_price) || 0;
      var last = Number(p.last != null ? p.last : mid()) || avg;
      var unreal = (last - avg) * q;
      var pct = avg ? ((last - avg) / Math.abs(avg)) * 100 : 0;
      posOut.innerHTML = (q > 0 ? "LONG " : "SHORT ") + num(Math.abs(q), 4) +
        " @ " + num(avg, 2) + " <span class='" + (unreal >= 0 ? "pos" : "neg") +
        "'>" + (unreal >= 0 ? "+" : "") + num(unreal, 2) + " (" +
        (pct >= 0 ? "+" : "") + num(pct, 2) + "%)</span>";
      var held = posEnteredAt
        ? Math.floor((Date.now() - posEnteredAt) / 1000) : null;
      holdOut.innerHTML = "<div class='kv'><span>qty</span><b>" +
        num(Math.abs(q), 4) + "</b></div>" +
        "<div class='kv'><span>avg</span><b>" + num(avg, 2) + "</b></div>" +
        "<div class='kv'><span>last</span><b>" + num(last, 2) + "</b></div>" +
        "<div class='kv'><span>unrealized</span><b class='" +
        (unreal >= 0 ? "pos' " : "neg' ") + ">" +
        (unreal >= 0 ? "+" : "") + num(unreal, 2) + "</b></div>" +
        (held != null ? "<div class='kv'><span>held</span><b>" + held + "s</b></div>" : "") +
        (p.realized_pnl ? "<div class='kv'><span>realized</span><b>" +
          num(p.realized_pnl, 2) + "</b></div>" : "");
    }

    function renderEstimate() {
      var s = symbol();
      var q = qty();
      if (!s) { estOut.textContent = ""; return; }
      if (!isFinite(q) || q <= 0) {
        estOut.innerHTML = "<span class='error'>qty must be greater than 0</span>";
        return;
      }
      var m = mid();
      if (m == null) { estOut.textContent = ""; return; }
      var notional = m * q;
      var bits = ["≈ " + num(notional, 2) + " notional"];
      if (typeEl.value === "limit" && priceIn.value) {
        bits.push("limit " + num(Number(priceIn.value), 2));
      }
      if (modeEl.value === "paper") {
        if (portfolio && portfolio.cash != null) {
          var cash = Number(portfolio.cash);
          if (notional > cash) {
            estOut.innerHTML = "<span class='error'>exceeds cash " +
              num(cash, 2) + "</span>";
            return;
          }
          bits.push("cash after ≈ " + num(cash - notional, 2));
        }
      } else {
        bits.push("LIVE — real order");
      }
      var p = pos();
      if (p && Number(p.qty) < 0 && !bits.length) bits.push("would open long");
      estOut.textContent = bits.join(" · ");
    }

    function renderPositions() {
      if (!portfolio) return;
      var list = portfolio.positions || [];
      if (!list.length) {
        posHost.innerHTML = "<span class='muted'>no open positions</span>";
        return;
      }
      posHost.innerHTML = "<table><tr><th>symbol</th><th>qty</th><th>avg</th>" +
        "<th>last</th><th>unreal</th><th></th></tr>" + list.map(function (p) {
          var q = Number(p.qty) || 0;
          var u = Number(p.unrealized_pnl) || 0;
          return "<tr><td>" + esc(p.symbol) + "</td><td class='" +
            (q >= 0 ? "pos' " : "neg' ") + ">" + (q >= 0 ? "+" : "") +
            num(q, 4) + "</td><td>" + num(p.avg_price, 2) + "</td><td>" +
            num(p.last, 2) + "</td><td class='" + (u >= 0 ? "pos" : "neg") +
            "'>" + (u >= 0 ? "+" : "") + num(u, 2) + "</td>" +
            "<td><button type='button' data-close='" + esc(p.symbol) + "'>Close</button></td></tr>";
        }).join("") + "</table>";
      Array.prototype.forEach.call(
        posHost.querySelectorAll("button[data-close]"), function (b) {
          b.onclick = function () {
            var sym = b.getAttribute("data-close");
            var p = (portfolio.positions || []).filter(function (x) {
              return x.symbol === sym;
            })[0];
            if (!p) return;
            closePosition(p);
          };
        });
    }

    function renderFills() {
      if (!portfolio) return;
      var f = portfolio.fills || [];
      if (!f.length) { fillHost.innerHTML = "<span class='muted'>no fills yet</span>"; return; }
      fillHost.innerHTML = "<table><tr><th>symbol</th><th>side</th><th>qty</th>" +
        "<th>price</th></tr>" + f.slice(0, 12).map(function (x) {
          return "<tr><td>" + esc(x.symbol) + "</td><td class='" +
            (x.side === "buy" ? "pos" : "neg") + "'>" + esc(x.side) +
            "</td><td>" + num(x.qty, 4) + "</td><td>" + num(x.price, 2) + "</td></tr>";
        }).join("") + "</table>";
    }

    function loadPortfolio() {
      return api("GET", "/api/portfolio").then(function (p) {
        var hadPos = !!(portfolio && (portfolio.positions || []).length);
        portfolio = p;
        cashOut.textContent = "cash " + num(p.cash, 2);
        var canLive = !!p.live_trading_enabled;
        var paperOk = p.paper_enabled !== false;
        liveOut.textContent = canLive ? "live enabled" :
          ("live disabled" + (p.live_reason ? " — " + p.live_reason : ""));
        liveOut.className = "badge " + (canLive ? "wired" : "locked");
        var paperOpt = modeEl.querySelector("option[value='paper']");
        if (!paperOk && paperOpt) paperOpt.remove();
        if (!canLive) {
          // Keep the option visible but say why it is closed, instead of
          // offering a mode that will 403 on submit.
          var opt = modeEl.querySelector("option[value='live']");
          if (opt) {
            opt.disabled = true;
            opt.textContent = "live (unavailable)";
          }
        }
        if (canLive) {
          if (!paperOk) modeEl.value = "live";
        } else if (paperOk) {
          modeEl.value = "paper";
        } else {
          modeEl.value = "live";
          var buyBtn = document.getElementById("t-buy");
          var sellBtn = document.getElementById("t-sell");
          if (buyBtn) buyBtn.disabled = true;
          if (sellBtn) sellBtn.disabled = true;
          out("<p class='error'>LIVE ONLY — the MT5 venue is not connected. " +
              "Orders are disabled until MT5_BRIDGE_URL is configured.</p>");
        }
        var nowPos = (portfolio.positions || []).length;
        if (!hadPos && nowPos) posEnteredAt = Date.now();
        if (!nowPos) posEnteredAt = null;
        renderPosition();
        renderPositions();
        renderFills();
        renderEstimate();
        return p;
      }).catch(function (e) {
        posHost.innerHTML = showErr(e);
        throw e;
      });
    }

    // Live orders get a real second look. The old code set
    // confirm:true itself, which made the server's live gate a no-op:
    // one click fired a real order.
    function confirmOrder(side, payload) {
      var m = mid();
      confirmHost.innerHTML = "<div class='card danger-card'>" +
        "<h3>Confirm LIVE " + esc(side.toUpperCase()) + "</h3>" +
        "<div class='kv'><span>symbol</span><b>" + esc(payload.symbol) + "</b></div>" +
        "<div class='kv'><span>qty</span><b>" + num(payload.qty, 4) + "</b></div>" +
        "<div class='kv'><span>type</span><b>" + esc(payload.type) + "</b></div>" +
        (m != null ? "<div class='kv'><span>ref price</span><b>" + num(m, 2) +
          "</b></div>" : "") +
        "<p class='error'>This sends a real order. It cannot be undone here.</p>" +
        "<div class='row'><button type='button' class='danger' id='t-go'>" +
        "Yes, send it</button>" +
        "<button type='button' id='t-cancel'>Cancel</button></div></div>";
      document.getElementById("t-go").onclick = function () {
        confirmHost.innerHTML = "";
        // The API requires {confirm: true} on every live order, and this
        // button *is* the user's consent. Without setting it here the
        // request went out exactly as the user built it -- no confirm --
        // and the server refused it with 403, so clicking "Yes, send it"
        // on a real order did nothing whatsoever.
        payload.confirm = true;
        send(payload);
      };
      document.getElementById("t-cancel").onclick = function () {
        confirmHost.innerHTML = "";
      };
      var card = confirmHost.querySelector(".danger-card");
      if (card) card.scrollIntoView({ block: "nearest" });
    }

    function renderOrderResult(r) {
      // The API echoes the order both nested and flat; read the nested
      // form first so this keeps working if the flat echo is dropped.
      var o = r.order || r;
      var f = r.fill || {};
      var side = o.side || r.side;
      var bits = ["<div class='sig sig-" +
        (side === "buy" ? "buy" : "sell") + "'><span class='sig-label'>" +
        (side === "buy" ? "BUY" : "SELL") + "</span><div class='sig-body'>" +
        "<div class='kv'><span>order</span><b>#" + esc(o.id != null ? o.id : "?") +
        "</b></div>" +
        "<div class='kv'><span>status</span><b>" + esc(o.status || "—") + "</b></div>" +
        "<div class='kv'><span>qty</span><b>" + num(o.qty, 4) + "</b></div>" +
        (f.price != null ? "<div class='kv'><span>fill</span><b>" +
          num(f.price, 2) + "</b></div>" : "") +
        (f.fee != null ? "<div class='kv'><span>fee</span><b>" +
          num(f.fee, 4) + "</b></div>" : "") +
        (f.cash_after != null ? "<div class='kv'><span>cash after</span><b>" +
          num(f.cash_after, 2) + "</b></div>" : "") +
        "</div></div>"];
      if (o.error) bits.push("<p class='error'>" + esc(o.error) + "</p>");
      return bits.join("");
    }

    function send(payload) {
      out("<p class='muted'>placing…</p>");
      var started = Date.now();
      ux("ticket_submit", { symbol: payload.symbol, side: payload.side, qty: payload.qty, type: payload.type, mode: payload.mode }, "ticket submit");
      api("POST", "/api/orders", payload)
        .then(function (r) {
          ux("ticket_result", { symbol: payload.symbol, side: payload.side, status: (r.order && r.order.status) || "", mode: payload.mode, ms: Date.now() - started }, "order accepted");
          out(renderOrderResult(r));
          return loadPortfolio();
        })
        .catch(function (e) {
          ux("ticket_error", { symbol: payload.symbol, side: payload.side, mode: payload.mode, message: e.message, status: e.status, ms: Date.now() - started }, "ticket rejected");
          out(showErr(e));
        });
    }

    function order(side) {
      var s = symbol();
      var q = qty();
      if (!s) { out("<p class='error'>symbol required</p>"); return; }
      if (!isFinite(q) || q <= 0) {
        out("<p class='error'>qty must be greater than 0</p>");
        return;
      }
      var payload = { symbol: s, side: side, type: typeEl.value, qty: q,
                      mode: modeEl.value };
      if (typeEl.value === "limit") {
        var lp = parseFloat(priceIn.value);
        if (!isFinite(lp) || lp <= 0) {
          out("<p class='error'>limit orders need a price</p>");
          return;
        }
        payload.price = lp;
      }
      // Warn before a sell that opens a short rather than closing a long.
      var p = pos();
      if (side === "sell" && !p) {
        out("<p class='muted'>no " + esc(s) + " position — this opens a SHORT</p>");
      }
      if (modeEl.value === "live") { confirmOrder(side, payload); return; }
      send(payload);
    }

    function closePosition(p) {
      var q = Number(p.qty) || 0;
      var side = q > 0 ? "sell" : "buy";
      var payload = { symbol: p.symbol, side: side, qty: Math.abs(q),
                      type: "market", mode: modeEl.value };
      if (modeEl.value === "live") { confirmOrder(side, payload); return; }
      out("<p class='muted'>closing " + esc(p.symbol) + "…</p>");
      api("POST", "/api/orders", payload)
        .then(function (r) {
          out(renderOrderResult(r));
          return loadPortfolio();
        })
        .catch(function (e) { out(showErr(e)); });
    }

    function flattenAll() {
      var list = (portfolio && portfolio.positions) || [];
      if (!list.length) { out("<p class='muted'>already flat</p>"); return; }
      var names = list.map(function (p) { return p.symbol; }).join(", ");
      out("<p class='muted'>flattening " + esc(names) + "…</p>");
      ux("ticket_flatten", { symbols: names, mode: modeEl.value }, "flatten all");
      api("POST", "/api/positions/flatten", { mode: modeEl.value })
        .then(function (r) {
          var bits = ["<div class='sig sig-flat'><span class='sig-label'>FLAT</span>" +
            "<div class='sig-body'><div class='kv'><span>closed</span><b>" +
            esc(r.count != null ? r.count : (r.closed || []).length) + "</b></div>" +
            "</div></div>"];
          // A partial flatten must be loud: anything still open is exposure.
          (r.rejected || []).forEach(function (x) {
            bits.push("<p class='error'>still open: " + esc(x.symbol) + " × " +
              num(x.qty, 4) + " — " + esc(x.reason) + " (" + esc(x.stage) + ")</p>");
          });
          out(bits.join(""));
          return loadPortfolio();
        })
        .catch(function (e) {
          // 409 = nothing closed, everything was refused. Show why.
          if (e.status === 409 && e.data && e.data.rejected) {
            out("<p class='error'>nothing closed — every position was refused:</p>" +
              e.data.rejected.map(function (x) {
                return "<p class='error'>" + esc(x.symbol) + " × " + num(x.qty, 4) +
                  " — " + esc(x.reason) + "</p>";
              }).join(""));
          } else {
            out(showErr(e));
          }
          loadPortfolio();
        });
    }

    document.getElementById("t-buy").onclick = function () { order("buy"); };
    document.getElementById("t-sell").onclick = function () { order("sell"); };
    document.getElementById("t-flat").onclick = flattenAll;
    document.getElementById("t-refresh").onclick = function () { loadPortfolio(); };

    function syncType() {
      priceWrap.hidden = typeEl.value !== "limit";
    }
    typeEl.onchange = function () { syncType(); renderEstimate(); };
    modeEl.onchange = renderEstimate;
    priceIn.oninput = renderEstimate;
    qtyEl.oninput = renderEstimate;
    symEl.oninput = function () {
      rememberSymbol(symbol());  // explicit operator choice
      lastBook = state.quotes[symbol()] || null;
      renderPrice();
      renderPosition();
      renderEstimate();
      loadChart();          // the chart follows the ticket's symbol
    };
    symEl.onkeydown = function (e) { if (e.key === "Enter") { e.preventDefault(); } };
    syncType();

    function renderPrice() {
      var q = lastBook || state.quotes[symbol()];
      if (!q) {
        priceOut.innerHTML = "<span class='stale'>no quote</span>";
        return;
      }
      var last = q.last != null ? q.last : q.ask;
      var txt = num(last, 2);
      if (q.bid != null && q.ask != null) {
        txt += "  " + num(q.bid, 2) + " × " + num(q.ask, 2);
      }
      if (q.chg_pct != null) {
        var c = Number(q.chg_pct);
        txt += "  " + (c >= 0 ? "+" : "") + num(c, 2) + "%";
      }
      priceOut.textContent = txt;
    }

    // -- live chart for the ticket symbol --------------------------------
    //
    // A ticket without a chart makes the operator trade on a number with
    // no context. This loads the same stored 1m tape the analysis page
    // uses and then extends the *last* candle from the SSE tick, so the
    // right-hand edge moves while you watch instead of the chart being
    // frozen until a manual reload.
    var raw = [], closes = [];
    var cvEl = document.getElementById("t-cv");
    var mktEl = document.getElementById("t-mkt");
    var cstatsEl = document.getElementById("t-cstats");
    var cerrEl = document.getElementById("t-cerr");
    var barsEl = document.getElementById("t-bars");
    var chartSym = null;

    function ovOn(id) {
      var el = document.getElementById(id);
      return !!(el && el.checked);
    }

    function renderChart() {
      if (!cvEl || !raw.length) return;
      try {
        drawCandles(cvEl, raw,
          ovOn("t-ov-e9") ? emaArr(closes, 9) : null,
          ovOn("t-ov-e21") ? emaArr(closes, 21) : null,
          ovOn("t-ov-vw") ? vwapArr(raw) : null,
          { title: chartSym || symbol() });
      } catch (e) {
        if (cerrEl) cerrEl.innerHTML = showErr(e);
      }
    }

    function renderMarketInfo() {
      if (!mktEl || !raw.length) return;
      var lastBar = raw[raw.length - 1] || {};
      var prevBar = raw.length > 1 ? raw[raw.length - 2] : null;
      var last = clOf(lastBar);
      var prevClose = prevBar ? clOf(prevBar) : null;
      if (!(last > 0)) return;
      var hi = lastBar.h != null ? lastBar.h : lastBar.high;
      var lo = lastBar.l != null ? lastBar.l : lastBar.low;
      var totV = lastBar.v != null ? lastBar.v : lastBar.volume;
      var chg = prevClose != null ? last - prevClose : 0;
      var pct = prevClose ? (chg / prevClose) * 100 : 0;
      var o0 = lastBar.o != null ? lastBar.o : lastBar.open;
      var b = lastBook || {};
      var spread = b.spread_bps;
      function cell(k, v, cls) {
        return "<div class='quote-cell'><div class='k'>" + esc(k) +
          "</div><div class='v " + (cls || "") + "'>" + v + "</div></div>";
      }
      mktEl.innerHTML =
        cell("Last", num(last)) +
        cell("Day", (pct >= 0 ? "+" : "") + num(pct) + "%",
             pct >= 0 ? "up" : "down") +
        cell("Bid", b.bid != null ? num(b.bid) : "—") +
        cell("Ask", b.ask != null ? num(b.ask) : "—") +
        cell("Spread", spread != null ? num(spread) + " bps" : "—") +
        cell("Open", o0 != null ? num(o0) : "—") +
        cell("High", hi != null ? num(hi) : "—") +
        cell("Low", lo != null ? num(lo) : "—") +
        cell("Volume", num(totV, 0));
      if (cstatsEl) {
        cstatsEl.textContent = "n=" + raw.length + " · last bar " + num(lo) +
          "–" + num(hi) + " · " + lastTf + " bars";
      }
    }

    function loadChart() {
      var s = symbol();
      if (!s) return;
      chartSym = s;
      if (cerrEl) cerrEl.innerHTML = "";
      if (cstatsEl) cstatsEl.textContent = "loading chart…";
      var lim = (barsEl && barsEl.value) || 180;
      api("GET", "/api/history?symbol=" + encodeURIComponent(s) +
          "&tf=1m&years=1&limit=" + encodeURIComponent(lim))
        .then(function (d) {
          var rows = d.candles || d.rows || [];
          if (chartSym !== symbol()) return;   // symbol changed mid-flight
          lastTf = d.tier_used || "1m";
          if (!rows.length) {
            raw = []; closes = [];
            if (cstatsEl) {
              cstatsEl.innerHTML = "<span class='error'>no stored candles for " +
                esc(s) + "</span>";
            }
            if (mktEl) mktEl.innerHTML = "";
            return;
          }
          raw = rows;
          closes = raw.map(clOf);
          renderChart();
          renderMarketInfo();
        })
        .catch(function (e) {
          if (cerrEl) cerrEl.innerHTML = showErr(e);
          if (cstatsEl) cstatsEl.textContent = "chart unavailable";
        });
    }

    // Fold an SSE tick into the last candle so the chart's right edge
    // tracks the market. Only the final bar is touched -- rewriting
    // history from a tick would be a lie about what was stored.
    function foldTick(q) {
      if (!raw.length || !q) return false;
      var px = q.last != null ? Number(q.last)
        : (q.ask != null ? Number(q.ask) : NaN);
      if (!isFinite(px) || px <= 0) return false;
      var last = raw[raw.length - 1];
      last.c = px;
      if (q.bid != null) last.o = Number(q.bid);
      else if (last.o == null) last.o = px;
      last.h = Math.max(last.h != null ? Number(last.h) : px, px,
                        q.bid != null ? Number(q.bid) : px,
                        q.ask != null ? Number(q.ask) : px);
      last.l = Math.min(last.l != null ? Number(last.l) : px, px,
                        q.bid != null ? Number(q.bid) : px,
                        q.ask != null ? Number(q.ask) : px);
      closes[closes.length - 1] = px;
      return true;
    }

    if (barsEl) barsEl.onchange = loadChart;
    ["t-ov-e9", "t-ov-e21", "t-ov-vw"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.onchange = renderChart;
    });
    var reloadBtn = document.getElementById("t-refresh-mkt");
    if (reloadBtn) reloadBtn.onclick = loadChart;
    loadChart();

    // SSE drives the live price and the unrealized P&L so the ticket
    // reflects the market without a refresh.
    startSSE(function (q) {
      if (String(q.symbol || "").toUpperCase() === symbol()) {
        lastBook = q;
        renderPrice();
        // Advance the chart's last bar and its market panel from the
        // same tick that moves the price, so the whole view stays live.
        if (foldTick(q)) {
          renderChart();
          renderMarketInfo();
        }
        if (portfolio) {
          // Re-price the local position view from the tick.
          var p = pos();
          if (p) {
            var last = Number(q.last != null ? q.last : q.ask);
            var avg = Number(p.avg_price) || 0;
            p.last = last;
            p.unrealized_pnl = (last - avg) * (Number(p.qty) || 0);
          }
          renderPosition();
          renderEstimate();
        }
      }
    });

    renderPrice();
    loadPortfolio().catch(function () { /* rendered in positions panel */ });
    setInterval(function () {
      if (posEnteredAt) renderPosition();   // advance the held timer
    }, 1000);

    // Pre-fill the size. An explicit ?qty= from the link wins; otherwise
    // use the size of the position being acted on, so "sell" means
    // "close this" rather than "sell 1 unit of a 0.003 position".
    if (presetQty != null && presetQty !== "" && isFinite(Number(presetQty))
        && Number(presetQty) > 0) {
      qtyEl.value = String(Number(presetQty));
    } else if (preset) {
      loadPortfolio().then(function () {
        var p = pos();
        if (p && Math.abs(Number(p.qty)) > 0) {
          qtyEl.value = String(Math.abs(Number(p.qty)));
          renderEstimate();
        }
      }).catch(function () { /* size stays 1 */ });
    }
    if (armedSide) {
      var btn = document.getElementById(armedSide === "buy" ? "t-buy" : "t-sell");
      if (btn) {
        btn.classList.add("armed");
        btn.setAttribute("aria-pressed", "true");
        out("<p class='muted'>" + esc(symbol()) + " " +
          esc(armedSide) + " armed — review the size, then click " +
          esc(armedSide === "buy" ? "Buy" : "Sell") + " to send it. " +
          "Nothing is sent until you do.</p>");
        try { btn.focus({ preventScroll: true }); btn.scrollIntoView({ block: "nearest" }); }
        catch (e) { btn.focus(); }
      }
    }

    api("GET", "/api/symbols")
      .then(function (r) {
        var dl = document.getElementById("t-sym-list");
        var items = (r && (r.symbols || r.items)) || [];
        if (!dl) return;
        dl.innerHTML = items.map(function (s) {
          var sym = typeof s === "string" ? s : (s.symbol || s.name);
          return sym ? "<option value='" + esc(sym) + "'></option>" : "";
        }).join("");
      })
      .catch(function () { /* autocomplete is optional */ });
  }

  function pageStream() {
    hideLogin();
    if (!window.MafutaniStream) {
      view().innerHTML = "<h2>Live Stream</h2><p class='error'>stream module failed to load</p>";
      return;
    }
    var api = window.MafutaniStream.render(view(), function () {
      return state.quotes;
    });
    // Every tick the stream hook sees (live or degraded polling) feeds
    // the board + the scroll; leaving the page detaches automatically.
    startSSE(function (q, badge, prev) {
      api.onTick(q, prev);
    });
    pageEvery(function () { api.tick(1000); }, 1000);
  }

  function pageBacktests() {
    hideLogin();
    view().innerHTML = "<h2>Backtests</h2><div class='card'><h3>Run</h3><div class='row'>" +
      // Strategy list is rendered from GET /api/strategies (the engine's
      // canonical catalogue), never from a hardcoded copy.
      "<select id='b-strat'><option value=''>loading strategies…</option></select>" +
      "<label>Symbol <input id='b-sym' list='b-sym-list' autocomplete='off' spellcheck='false' placeholder='SYMBOL' value='" + esc(defaultSymbol()) + "'></label>" +
      "<datalist id='b-sym-list'></datalist>" +
      "<button id='b-go' type='button'>Run backtest</button></div><div id='b-out'></div></div>" +
      "<h3>Results</h3><div id='b-list'></div><canvas class='chart' id='b-cv'></canvas>";
    api("GET", "/api/strategies").then(function (r) {
      var sel = document.getElementById("b-strat");
      var items = ((r && (r.strategies || r.items)) || []);
      if (!sel) return;
      sel.innerHTML = items.map(function (s) {
        var name = s.name || "";
        var label = s.display_name || name;
        return "<option value='" + esc(name) + "'>" + esc(label) + "</option>";
      }).join("") || "<option value=''>no strategies</option>";
    }).catch(function () {
      var sel = document.getElementById("b-strat");
      if (sel) sel.innerHTML = "<option value=''>strategies unavailable</option>";
    });
    api("GET", "/api/symbols").then(function (r) {
      var dl = document.getElementById("b-sym-list");
      if (!dl) return;
      dl.innerHTML = ((r && (r.symbols || r.items)) || []).map(function (s) {
        var sym = typeof s === "string" ? s : (s.symbol || s.name);
        return sym ? "<option value='" + esc(sym) + "'></option>" : "";
      }).join("");
    }).catch(function () {});
    document.getElementById("b-go").onclick = function () {
      var out = document.getElementById("b-out");
      var bsym = document.getElementById("b-sym");
      var symVal = (bsym.value || "").trim().toUpperCase();
      if (!symVal) { out.innerHTML = "<span class='error'>choose a symbol first (no hardcoded default)</span>"; return; }
      rememberSymbol(symVal);  // explicit operator choice
      out.textContent = "running…";
      api("POST", "/api/backtests", {
        strategy: document.getElementById("b-strat").value,
        symbol: symVal
      }).then(function (r) {
        var id = r.id != null ? r.id : (r.backtest && r.backtest.id);
        out.textContent = "created #" + id;
        if (id) loadOne(id);
      }).catch(function (e) { out.innerHTML = showErr(e); });
    };
    // The verdict classes line up with the strings
    // engines/significance.py emits. An unrecognised verdict is never
    // styled green: the whole point of the block is that "no edge after
    // costs" and "not evaluable" cannot be mistaken for approval.
    function verdictTone(v) {
      if (v === "edge likely real") return "edge";
      if (v === "edge plausible, unproven") return "maybe";
      return "none";
    }
    function renderVerdict(sig) {
      if (!sig || typeof sig !== "object") return "";
      var tone = verdictTone(sig.verdict);
      var num = function (x, dp) {
        return (x === null || x === undefined) ? "—" :
          esc(Number(x).toFixed(dp === undefined ? 3 : dp));
      };
      var kvs = [
        ["DSR (deflated)", num(sig.dsr)],
        ["PSR", num(sig.psr)],
        ["net Sharpe", num(sig.net_sharpe, 2)],
        ["expectancy", num(sig.expectancy_bps, 2) + " bps/trade"],
        ["trades", esc(sig.trades)],
        ["trials deflated for", esc(sig.n_trials)],
        ["modelled cost drag", num(sig.cost_drag_bps, 1) + " bps/trade"]
      ].map(function (kv) {
        return "<div class='kv'><span>" + esc(kv[0]) + "</span><b>" + kv[1] + "</b></div>";
      }).join("");
      var why = (sig.reasons || []).map(function (x) {
        return "<li>" + esc(x) + "</li>";
      }).join("");
      return "<div class='sig sig-verdict tone-" + tone + "'>" +
        "<div class='sig-label'>" + esc(String(sig.verdict || "unknown")) + "</div>" +
        "<div class='sig-body'><div class='metrics'>" + kvs + "</div>" +
        (why ? "<ul class='verdict-why'>" + why + "</ul>" : "") +
        "</div></div>";
    }
    // The window is a permission, not a promise: a symbol with 30 days of
    // stored history answers a 180-day request with 30 days. Saying so is
    // the difference between a short backtest and a backtest that looks
    // like a long one.
    function renderCoverage(cov) {
      if (!cov || typeof cov !== "object") return "";
      var cls = cov.short_of_window ? "cov-short" :
                (cov.truncated_by_cap ? "cov-capped" : "");
      var bits = [];
      bits.push("<div class='kv'><span>tape used</span><b>" +
        esc(cov.days) + " days (" + esc(cov.bars) + " bars)</b></div>");
      bits.push("<div class='kv'><span>window</span><b>" +
        esc(cov.requested_days) + " days</b></div>");
      if (cov.note) bits.push("<div class='kv'><span>note</span><b>" +
        esc(cov.note) + "</b></div>");
      return "<div class='coverage " + cls + "'><div class='metrics'>" +
        bits.join("") + "</div></div>";
    }
    function loadOne(id) {
      api("GET", "/api/backtests/" + encodeURIComponent(id)).then(function (r) {
        var m = r.metrics || r;
        var eq = r.equity || r.equity_curve || [];
        var title = "Backtest #" + esc(id) + " — " + esc(m.strategy || r.strategy || "?") +
          " on " + esc(m.symbol || r.symbol || "?") + " (" + esc(m.candles || "?") + " candles)";
        var sig = m.significance || null;
        var cov = m.coverage || null;
        // The verdict is a labelled panel, not a row in the metrics
        // table: it is the answer to "should I trade this?", and it has
        // to be the first thing read, not the 14th row of numbers.
        var skip = { significance: 1, coverage: 1 };
        var rows = Object.keys(m).filter(function (k) { return !skip[k]; })
          .map(function (k) {
          var v = m[k];
          var s = (v != null && typeof v === "object") ? JSON.stringify(v) : String(v);
          var cls = "";
          if (/^(win_rate|total_return|cagr)$/.test(k) && parseFloat(v) > 0) cls = " class='pos'";
          if (/^(max_drawdown|maxDD)$/.test(k) && parseFloat(v) < 0) cls = " class='neg'";
          return "<tr><td>" + esc(k) + "</td><td" + cls + ">" + esc(s) + "</td></tr>";
        }).join("");
        document.getElementById("b-list").innerHTML = "<h3>" + title + "</h3>" +
          renderVerdict(sig) +
          renderCoverage(cov) +
          (r.equity_downsampled
            ? "<p class='kpi-l'>equity curve strided to " + eq.length +
              " points; full run had more</p>"
            : "") +
          "<table><tr><th>Metric</th><th>Value</th></tr>" + rows + "</table>" +
          "<p class='kpi-l'>params: " + esc(JSON.stringify(r.params || m.params || {})) + "</p>";
        try {
          var cv = document.getElementById("b-cv");
          var pts = eq.map(function (p) { return { o: p, h: p, l: p, c: p }; });
          drawCandles(cv, pts.length ? pts : [{ o: 0, h: 1, l: 0, c: 1 }], null, null, null);
        } catch (e) { /* chart optional */ }
      }).catch(function (e) { document.getElementById("b-list").innerHTML = showErr(e); });
    }
  }

  // ---- all-assets browser ----------------------------------------------
  //
  // The Dashboard and Portfolio both showed positions and nothing else,
  // so with a flat book the operator had no way to reach the other 38
  // instruments from either page -- no price, no chart, no way to act.
  // "Positions" answers "what do I hold"; this answers "what can I
  // trade", and the two are different questions.
  //
  // Renders the whole enabled universe with a live price, the change
  // over the visible window, and the same chart/buy/sell actions the
  // position rows carry, so acting on an asset you do not hold is the
  // same two clicks as acting on one you do.
  var assetState = { rows: [], filter: "", type: "all", sort: "symbol",
                     asc: true, limit: 0 };

  function assetTypeOptions() {
    var seen = {};
    assetState.rows.forEach(function (r) {
      if (r.asset_type) seen[r.asset_type] = 1;
    });
    return Object.keys(seen).sort();
  }

  function assetFilterRows() {
    var f = (assetState.filter || "").trim().toUpperCase();
    var t = assetState.type || "all";
    var rows = assetState.rows.filter(function (r) {
      if (t !== "all" && r.asset_type !== t) return false;
      if (!f) return true;
      return String(r.symbol).toUpperCase().indexOf(f) >= 0 ||
             String(r.name || "").toUpperCase().indexOf(f) >= 0;
    });
    var dir = assetState.asc ? 1 : -1;
    var key = assetState.sort;
    rows.sort(function (a, b) {
      var x = a[key], y = b[key];
      if (key === "symbol" || key === "asset_type") {
        return String(x || "").localeCompare(String(y || "")) * dir;
      }
      x = (x == null || !isFinite(x)) ? -Infinity : Number(x);
      y = (y == null || !isFinite(y)) ? -Infinity : Number(y);
      return (x - y) * dir;
    });
    return rows;
  }

  function renderAssets() {
    var host = document.getElementById("as-out");
    if (!host) return;
    var rows = assetFilterRows();
    var shown = assetState.limit > 0 ? rows.slice(0, assetState.limit) : rows;
    var types = assetTypeOptions();
    var head = "<div class='row as-ctl'>" +
      "<input id='as-q' placeholder='filter symbol or name' value='" +
      esc(assetState.filter) + "' autocomplete='off' spellcheck='false'>" +
      "<select id='as-type'><option value='all'>all assets</option>" +
      types.map(function (t) {
        return "<option value='" + esc(t) + "'" +
          (assetState.type === t ? " selected" : "") + ">" + esc(t) +
          "</option>";
      }).join("") + "</select>" +
      "<span class='dim'>" + rows.length + " of " + assetState.rows.length +
      "</span>" +
      (assetState.limit && rows.length > assetState.limit
        ? "<button type='button' id='as-more'>show all</button>"
        : (assetState.limit
            ? "<button type='button' id='as-less'>show less</button>" : "")) +
      "</div>";

    if (!shown.length) {
      host.innerHTML = head +
        "<p class='muted'>no asset matches “" + esc(assetState.filter) +
        "”</p>";
      wireAssets();
      return;
    }
    function th(key, label) {
      var cls = assetState.sort === key ? " class='sorted" +
        (assetState.asc ? " asc" : " desc") + "'" : "";
      return "<th class='sortable as-th" + cls +
        "' data-as-sort='" + esc(key) + "'>" + esc(label) + "</th>";
    }
    host.innerHTML = head +
      "<table class='as-table'><tr>" +
      th("symbol", "Symbol") + th("asset_type", "Class") +
      th("last", "Last") + th("change_pct", "Chg%") +
      th("spread_bps", "Spread") + th("volume", "Volume") +
      "<th>Action</th></tr>" +
      shown.map(function (r) {
        var chg = r.change_pct;
        return "<tr>" +
          "<td><a href='#/chart/" + encodeURIComponent(r.symbol) + "'>" +
          esc(r.symbol) + "</a>" +
          (r.name ? " <span class='dim'>" + esc(r.name) + "</span>" : "") + "</td>" +
          "<td class='dim'>" + esc(r.asset_type || "") + "</td>" +
          "<td>" + num(r.last) + "</td>" +
          "<td class='" + (chg > 0 ? "pos" : (chg < 0 ? "neg" : "")) + "'>" +
          (chg == null ? "—" : (chg >= 0 ? "+" : "") + num(chg) + "%") + "</td>" +
          "<td>" + (r.spread_bps == null ? "—" : num(r.spread_bps)) + "</td>" +
          "<td>" + (r.volume == null ? "—" : num(r.volume, 0)) + "</td>" +
          "<td>" + positionActions(r.symbol, {}) + "</td>" +
          "</tr>";
      }).join("") + "</table>";
    wireAssets();
  }

  function wireAssets() {
    var q = document.getElementById("as-q");
    if (q) {
      q.oninput = function () {
        assetState.filter = q.value;
        assetState.limit = 25;
        renderAssets();
      };
    }
    var ty = document.getElementById("as-type");
    if (ty) {
      ty.onchange = function () {
        assetState.type = ty.value;
        assetState.limit = 25;
        renderAssets();
      };
    }
    Array.prototype.forEach.call(
      (view() || document).querySelectorAll("[data-as-sort]"), function (th) {
        th.onclick = function () {
          var k = th.getAttribute("data-as-sort");
          if (assetState.sort === k) assetState.asc = !assetState.asc;
          else { assetState.sort = k; assetState.asc = true; }
          renderAssets();
        };
      });
    var more = document.getElementById("as-more");
    if (more) more.onclick = function () { assetState.limit = 0; renderAssets(); };
    var less = document.getElementById("as-less");
    if (less) less.onclick = function () { assetState.limit = 25; renderAssets(); };
  }

  // Load the whole universe. One request for all symbols, not one per
  // symbol. /api/quotes carries only the fields this table shows;
  // /api/screener returned a 200-element closes array per symbol (208KB,
  // ~2.7s for 39 symbols) and the browser used none of it.
  function mountAssets(sectionId, opts) {
    opts = opts || {};
    var host = document.getElementById(sectionId);
    if (!host) return;
    host.innerHTML = "<div id='as-out'><p class='muted'>loading universe…</p></div>";
    assetState.limit = 25;
    api("GET", "/api/screener?limit=200").then(function (d) {
      var rows = d.results || d.rows || [];
      assetState.rows = rows.map(function (r) {
        return {
          symbol: r.symbol, name: r.name, asset_type: r.asset_type,
          exchange: r.exchange, last: r.last,
          change_pct: r.change_pct,
          prev_close: r.prev_close,
          spread_bps: r.spread_bps, volume: r.volume,
          anomaly_score: r.anomaly_score
        };
      }).filter(function (r) { return r.symbol; });
      renderAssets();
    }).catch(function (e) {
      var out = document.getElementById("as-out");
      if (out) out.innerHTML = showErr(e);
    });
  }

  // Position action links.
  //
  // Every position row carries three ways out of it: open the chart for
  // that instrument, or go straight to the ticket pre-loaded to buy or
  // sell it. On a screen with 30 open positions and a tape scrolling
  // underneath, retyping a symbol into a ticket is the slowest possible
  // path from "I want to act on this row" to "I am acting on it".
  //
  // The buy/sell links only *arm* the ticket -- see pageScalpLive. A
  // link that placed an order on navigation would be a trap.
  function positionActions(symbol, opts) {
    opts = opts || {};
    var s = esc(symbol);
    var sym = encodeURIComponent(symbol);
    var mode = opts.mode || "";
    var extra = opts.qty != null ? "?qty=" + encodeURIComponent(opts.qty) : "";
    // No "chart" chip here: the symbol in the row is already the chart
    // link, and a second identical link on the same row is just noise.
    return "<span class='pos-actions'>" +
      "<a class='pa buy' href='#/scalp-live/" + sym + "/buy" + extra +
      "' title='Buy " + s + "'>buy</a>" +
      "<a class='pa sell' href='#/scalp-live/" + sym + "/sell" + extra +
      "' title='Sell " + s + "'>sell</a>" +
      (mode ? "<span class='pa-mode'>" + esc(mode) + "</span>" : "") +
      "</span>";
  }

  // Standard position table used by Dashboard and Portfolio so the two
  // cannot drift apart again.
  function positionRows(list, opts) {
    opts = opts || {};
    list = list || [];
    if (!list.length) {
      return "<p class='muted'>" + esc(opts.empty || "no open positions") + "</p>";
    }
    return "<table class='pos-table'><tr><th>Symbol</th><th>Side</th><th>Qty</th>" +
      "<th>Avg</th><th>Last</th><th>Unreal</th>" +
      (opts.showRealized ? "<th>Realized</th>" : "") +
      "<th>Action</th></tr>" +
      list.map(function (p) {
        var q = Number(p.qty) || 0;
        var u = Number(p.unrealized_pnl) || 0;
        var last = p.last != null ? p.last : p.avg_price;
        return "<tr>" +
          "<td><a href='#/chart/" + encodeURIComponent(p.symbol) + "'>" +
          esc(p.symbol) + "</a>" +
          (p.name ? " <span class='dim'>" + esc(p.name) + "</span>" : "") + "</td>" +
          "<td>" + sideChip(q) + "</td>" +
          "<td>" + num(q) + "</td>" +
          "<td>" + num(p.avg_price) + "</td>" +
          "<td>" + num(last) + "</td>" +
          "<td class='" + (u > 0 ? "pos" : (u < 0 ? "neg" : "")) + "'>" +
          (u > 0 ? "+" : "") + num(u) + "</td>" +
          (opts.showRealized
            ? "<td>" + num(p.realized_pnl) + "</td>" : "") +
          "<td>" + positionActions(p.symbol, {
            qty: Math.abs(q) || null,
            mode: opts.mode
          }) + "</td>" +
          "</tr>";
      }).join("") + "</table>";
  }

  function pagePortfolio() {
    hideLogin();
    view().innerHTML = "<h2>Portfolio</h2><p class='kpi-l' id='pf-updated'>loading…</p><div id='out'>loading…</div>";
    function load() {
      Promise.all([
        api("GET", "/api/portfolio"),
        api("GET", "/api/orders?limit=25").catch(function () { return { orders: [] }; }),
        api("GET", "/api/risk").catch(function () { return {}; }),
        api("GET", "/api/cash/movements?limit=25").catch(function () { return { movements: [] }; }),
        api("GET", "/api/cash/config").catch(function () { return {}; })
      ]).then(function (res) {
        var p = res[0] || {}, sum = p.summary || {}, risk = res[2] || {};
        var cashRes = res[3] || {}, cashCfg = res[4] || {};
        var tot = sum.total_pnl, totCls = tot > 0 ? "up" : (tot < 0 ? "down" : "");
        var cash = p.cash != null ? +p.cash : 0;
        var equity = p.equity != null ? +p.equity : cash;
        var mv = sum.market_value_securities || 0;
        var comm = p.commcoin || {};
        var exposure = equity ? (mv / equity) * 100 : 0;
        var upd = document.getElementById("pf-updated");
        if (upd) upd.textContent = "updated " + new Date().toISOString().slice(11, 19) + "Z · " +
          (p.paper_enabled === false ? "LIVE-ONLY" : "paper") + " · " + (p.email || p.tier || "");

        var positions = p.positions || [];
        var alloc = positions.map(function (x) { return { label: x.symbol, v: +x.market_value || 0 }; })
          .filter(function (x) { return x.v > 0; })
          .sort(function (a, b) { return b.v - a.v; });
        var totalAlloc = cash + alloc.reduce(function (a, x) { return a + x.v; }, 0);
        function bar(v, color) {
          var pct = totalAlloc ? (v / totalAlloc) * 100 : 0;
          return "<div style='height:8px;background:var(--panel3);border-radius:2px;overflow:hidden;margin:2px 0'>" +
            "<div style='height:100%;width:" + Math.min(100, Math.max(0, pct)).toFixed(2) + "%;background:" + color + "'></div></div>";
        }
        var allocHtml = "<div class='card'><h3>Allocation</h3>" +
          "<div class='kv'><span>Cash</span><b>" + num(cash) + "</b></div>" + bar(cash, "var(--accent)") +
          alloc.map(function (x) {
            return "<div class='kv'><span>" + esc(x.label) + "</span><b>" + num(x.v) + "</b></div>" +
              bar(x.v, "var(--up)");
          }).join("") +
          "<p class='kpi-l'>securities " + num(mv) + " · CommCoin " + num(comm.value_usd) + "</p></div>";

        var riskHtml = "<div class='card'><h3>Risk &amp; venue</h3>" +
          "<div class='kv'><span>max notional</span><b>" + num(risk.max_notional) + "</b></div>" +
          "<div class='kv'><span>max position</span><b>" + num(risk.max_position_qty) + "</b></div>" +
          "<div class='kv'><span>max daily loss</span><b>" + num(risk.max_daily_loss) + "</b></div>" +
          "<div class='kv'><span>kill switch</span><b class='" + (risk.kill_switch ? "neg" : "pos") + "'>" +
          (risk.kill_switch ? "ON" : "off") + "</b></div>" +
          "<div class='kv'><span>venue</span><b>" + esc(p.live_venue || (p.live_trading_enabled ? "configured" : "offline")) +
          "</b></div><p class='kpi-l'>" + esc(p.live_reason || (p.live_trading_enabled ? "live execution enabled" : "")) + "</p></div>";

        var commHtml = "<div class='card'><h3>CommCoin</h3>" +
          "<div class='kpi-v'>" + (comm.value_usd != null ? num(comm.value_usd) : "—") + "</div>" +
          "<p class='kpi-l'>" + (comm.available
            ? num(comm.balance_mft, 4) + " " + esc(comm.coin_symbol || "MFT") +
              (comm.market_price_usd ? " @ $" + num(comm.market_price_usd, 4) : " · no market price configured (excluded from equity)")
            : esc(comm.reason || "chain service not connected")) + "</p></div>";

        var html = "<div class='row spb'><div class='row'>" +
          "<button type='button' id='pf-refresh'>Refresh</button>" +
          "<button type='button' id='pf-export'>Export snapshot</button>" +
          (!p.paper_enabled ? "<span class='kpi-l'>flatten is unavailable on live-only; use the venue ticket</span>"
            : "<button type='button' id='pf-flatten'>Flatten all (paper)</button>") +
          "</div><span class='kpi-l'>equity " + num(equity) + "</span></div>" +
          "<div class='cards'>" +
          "<div class='card kpi'><h3>Cash</h3><div class='kpi-v'>" + num(cash) + "</div><div class='kpi-l'>" + esc(p.display_name || p.email || p.tier || "") + "</div></div>" +
          "<div class='card kpi'><h3>Equity</h3><div class='kpi-v'>" + num(equity) + "</div><div class='kpi-l'>starting " + num(sum.starting_cash) + "</div></div>" +
          "<div class='card kpi'><h3>Total P&amp;L</h3><div class='kpi-v " + totCls + "'>" + (tot > 0 ? "+" : "") + num(tot) +
          "</div><div class='kpi-l'>" + (sum.return_pct == null ? "—" : num(sum.return_pct, 4) + "% return") + "</div></div>" +
          "<div class='card kpi'><h3>Exposure</h3><div class='kpi-v'>" + num(exposure, 1) + "%</div><div class='kpi-l'>securities " + num(mv) + "</div></div>" +
          "</div>" +
          "<div class='cards'>" +
          "<div class='card kpi'><h3>Realized</h3><div class='kpi-v'>" + num(sum.realized_pnl) + "</div><div class='kpi-l'>closed trades</div></div>" +
          "<div class='card kpi'><h3>Unrealized</h3><div class='kpi-v'>" + num(sum.unrealized_pnl) + "</div><div class='kpi-l'>open marks</div></div>" +
          "<div class='card kpi'><h3>Open positions</h3><div class='kpi-v'>" + positions.length + "</div><div class='kpi-l'>" +
          positions.filter(function (x) { return +x.qty !== 0; }).length + " live</div></div>" +
          "<div class='card kpi'><h3>CommCoin Wallet</h3><div class='kpi-v'>" +
          (comm.available ? num(comm.balance_mft, 4) + " " + esc(comm.coin_symbol || "MFT") : "—") +
          "</div><div class='kpi-l'>" +
          (comm.available
            ? (comm.value_usd != null ? "value " + num(comm.value_usd) + " @ $" + num(comm.market_price_usd, 4) : "no market price · excluded from equity")
            : esc(comm.reason || "chain not connected")) +
          "</div></div>" +
          "</div>" +
          "<div class='grid2'>" + allocHtml + riskHtml + "</div>" +
          commHtml +
          "<h3>Cash &amp; M-Pesa</h3><div class='grid2'>" +
          "<div class='card'><h3>Deposit via M-Pesa C2C</h3>" +
          "<p class='kpi-l'>Send to <b>" + (cashCfg.number ? esc(cashCfg.number) : "<i>not configured</i>") + "</b> (" + esc(cashCfg.name || "Mafutani") + "), then submit the transaction code. An admin confirms receipt before cash is credited.</p>" +
          "<div class='row'><label>Amount (KES) <input id='cash-amt' type='number' min='1' step='any'></label>" +
          "<label>M-Pesa code <input id='cash-ref' placeholder='e.g. SFE4X8K2LM'></label>" +
          "<button type='button' class='primary' id='cash-submit'>Submit deposit</button></div>" +
          "<div id='cash-out' class='kpi-l'></div></div>" +
          "<div class='card'><h3>Cash movements</h3><table><thead><tr><th>ID</th><th>Type</th><th>KES</th><th>USD</th><th>Ref</th><th>Status</th><th>Time</th><th>Action</th></tr></thead><tbody>" +
          (((cashRes.movements || []).map(function (m) {
            var adminAction = (p.tier === "Admin" && m.status === "pending")
              ? "<button type='button' class='mini' data-pf-cash-ok='" + esc(m.id) + "'>Confirm</button> " +
                "<button type='button' class='mini' data-pf-cash-no='" + esc(m.id) + "'>Reject</button>"
              : "—";
            return "<tr><td>" + esc(m.id) + "</td><td>" + esc(m.movement_type) + "</td><td>" + num(m.amount) + " " + esc(m.currency) +
              "</td><td>" + num(m.usd_amount) + "</td><td>" + esc(m.external_reference) + "</td><td class='" + (m.status === "confirmed" ? "pos" : (m.status === "rejected" ? "neg" : "dim")) +
              "'>" + esc(m.status) + "</td><td>" + esc(fmtTs(m.created_at)) + "</td><td>" + adminAction + "</td></tr>";
          }).join("") || "<tr><td colspan='8' class='dim'>no cash movements</td></tr>")) + "</tbody></table></div></div>" +
          "<h3>Positions</h3>" + positionRows(positions, {
            showRealized: true,
            mode: p.live_trading_enabled ? "LIVE" : (p.paper_enabled === false ? "LIVE-ONLY" : "paper"),
            empty: "no open positions — the book is flat"
          }) +
          "<h3>All assets</h3><div id='port-assets'></div>" +
          "<h3>Fills (latest 50)</h3><table><tr><th>ID</th><th>Order</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Price</th><th>Fee</th><th>Time</th></tr>" +
          ((p.fills || []).map(function (f) {
            return "<tr><td>" + esc(f.id) + "</td><td>" + esc(f.order_id) + "</td><td>" + esc(f.symbol) +
              "</td><td>" + esc(f.side) + "</td><td>" + num(f.qty) + "</td><td>" + num(f.price) +
              "</td><td>" + num(f.fee) + "</td><td>" + esc(fmtTs(f.ts)) + "</td></tr>";
          }).join("") || "<tr><td colspan='8' class='dim'>no fills</td></tr>") + "</table>" +
          "<h3>Recent orders</h3><table><tr><th>ID</th><th>Side</th><th>Qty</th><th>Symbol</th><th>Type</th><th>Status</th><th>Mode</th><th>Venue ID</th></tr>" +
          ((res[1].orders || res[1].rows || []).map(function (o) {
            return "<tr><td>" + esc(o.id) + "</td><td>" + esc(o.side) + "</td><td>" + num(o.qty) +
              "</td><td>" + esc(o.symbol) + "</td><td>" + esc(o.type || o.order_type) + "</td><td>" +
              esc(o.status) + "</td><td>" + esc(o.mode) + "</td><td>" + esc(o.venue_order_id || "—") + "</td></tr>";
          }).join("") || "<tr><td colspan='8' class='dim'>no orders</td></tr>") + "</table>";
        document.getElementById("out").innerHTML = html;
        mountAssets("port-assets");
        var rb = document.getElementById("pf-refresh");
        if (rb) rb.onclick = load;
        var ex = document.getElementById("pf-export");
        if (ex) ex.onclick = function () {
          var blob = new Blob([JSON.stringify({ generated_at: new Date().toISOString(), portfolio: p, risk: risk }, null, 2)], { type: "application/json" });
          var a = document.createElement("a");
          a.href = URL.createObjectURL(blob);
          a.download = "mafutani-portfolio.json";
          a.click();
          setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
        };
        view().querySelectorAll("[data-pf-cash-ok]").forEach(function (b) {
          b.onclick = function () {
            if (!confirm("Confirm M-Pesa receipt for movement #" + b.getAttribute("data-pf-cash-ok") + "?")) return;
            b.disabled = true;
            api("POST", "/api/admin/cash/" + encodeURIComponent(b.getAttribute("data-pf-cash-ok")) + "/confirm", {})
              .then(function () { load(); })
              .catch(function (e) { alert(e.message); b.disabled = false; });
          };
        });
        view().querySelectorAll("[data-pf-cash-no]").forEach(function (b) {
          b.onclick = function () {
            var note = prompt("Reason for rejecting this deposit?") || "";
            b.disabled = true;
            api("POST", "/api/admin/cash/" + encodeURIComponent(b.getAttribute("data-pf-cash-no")) + "/reject", { note: note })
              .then(function () { load(); })
              .catch(function (e) { alert(e.message); b.disabled = false; });
          };
        });
        var cs = document.getElementById("cash-submit");
        if (cs) cs.onclick = function () {
          var amt = parseFloat(document.getElementById("cash-amt").value);
          var ref = document.getElementById("cash-ref").value.trim();
          var out = document.getElementById("cash-out");
          if (!isFinite(amt) || amt <= 0 || !ref) { out.innerHTML = "<span class='error'>amount and M-Pesa code required</span>"; return; }
          cs.disabled = true;
          ux("cash_deposit_submit", { amount: amt, reference: ref }, "M-Pesa deposit submitted");
          api("POST", "/api/cash/deposit", { amount: amt, external_reference: ref })
            .then(function (r) { out.innerHTML = "<span class='pos'>pending #" + esc(r.movement.id) + "</span> " + esc(r.instructions || ""); load(); })
            .catch(function (e) { out.innerHTML = showErr(e); cs.disabled = false; });
        };
        var fl = document.getElementById("pf-flatten");
        if (fl) fl.onclick = function () {
          if (!confirm("Flatten every open paper position at market?")) return;
          fl.disabled = true;
          api("POST", "/api/positions/flatten", {}).then(function (r) {
            toast("Flattened " + (r.count || 0) + " position(s)", "success");
            load();
          }).catch(function (e) { alert(e.message); fl.disabled = false; });
        };
      }).catch(function (e) {
        var out = document.getElementById("out");
        if (out) out.innerHTML = showErr(e);
      });
    }
    load();
  }

  function pageJournal() {
    hideLogin();
    // No hardcoded instrument or strategy names: the pickers start from
    // the live quote feed and are completed from the canonical
    // /api/symbols and /api/strategies catalogues.
    var liveSymbols = Object.keys(state.quotes || {}).sort();
    view().innerHTML = "<h2>Journal</h2>" +
      "<div class='row spb'><div class='row'>" +
      "<label>Kind <select id='j-kind'><option value=''>all</option></select></label>" +
      "<label>Symbol <input id='j-filter-sym' placeholder='any' size='8'></label>" +
      "<label>Search <input id='j-q' placeholder='note or strategy'></label>" +
      "<button type='button' id='j-refresh'>Refresh</button>" +
      "<button type='button' id='j-export'>Export CSV</button>" +
      "</div><a class='btn' href='#/admin'>Admin ledger</a></div>" +
      "<div class='cards' id='j-kpis'></div>" +
      "<div class='card'><h3>New note</h3><div class='row'>" +
      "<select id='j-sym'>" + liveSymbols.map(function (x) { return "<option>" + esc(x) + "</option>"; }).join("") + "</select>" +
      "<select id='j-strat'></select>" +
      "<input id='j-note' placeholder='note' size='40'>" +
      "<button type='button' id='j-save'>Save note</button></div><div id='j-out' class='kpi-l'></div></div>" +
      "<h3>Entries</h3><div id='j-list'>loading…</div>";
    var lastEntries = [];
    function load() {
      var kind = document.getElementById("j-kind").value;
      var sym = document.getElementById("j-filter-sym").value.trim().toUpperCase();
      var q = document.getElementById("j-q").value.trim();
      var qs = "/api/journal?limit=300" +
        (kind ? "&kind=" + encodeURIComponent(kind) : "") +
        (sym ? "&symbol=" + encodeURIComponent(sym) : "") +
        (q ? "&q=" + encodeURIComponent(q) : "");
      api("GET", qs).then(function (r) {
        lastEntries = r.entries || [];
        var counts = r.counts || [];
        var sel = document.getElementById("j-kind");
        if (sel.options.length === 1) {
          counts.forEach(function (c) {
            var o = document.createElement("option"); o.value = c.kind; o.textContent = c.kind; sel.appendChild(o);
          });
        }
        document.getElementById("j-kpis").innerHTML = counts.map(function (c) {
          return "<div class='card kpi'><h3>" + esc(c.kind) + "</h3><div class='kpi-v'>" + esc(c.n) + "</div></div>";
        }).join("") || "<div class='card kpi'><h3>entries</h3><div class='kpi-v'>0</div></div>";
        document.getElementById("j-list").innerHTML = lastEntries.length ? "<table><thead><tr><th>Time</th><th>Kind</th><th>Symbol</th><th>Strategy</th><th>Status</th><th>Note</th><th>Ref</th></tr></thead><tbody>" +
          lastEntries.map(function (e, i) {
            var cls = e.kind === "trade" ? "pos" : (e.kind === "cash" ? "warn" : (e.kind === "ux" ? "dim" : ""));
            return "<tr class='" + cls + "'><td>" + esc(fmtTs(e.ts)) + "</td><td>" + esc(e.kind) + "</td><td>" + esc(e.symbol || "—") +
              "</td><td>" + esc(e.strategy || "—") + "</td><td>" + esc(e.status || "—") + "</td><td>" +
              esc((e.note || "").slice(0, 220)) + (Object.keys(e.details || {}).length ? " <button type='button' class='mini' data-jd='" + i + "'>details</button>" : "") +
              "</td><td>" + esc(e.ref_id || "—") + "</td></tr>" +
              (Object.keys(e.details || {}).length ? "<tr id='jd-" + i + "' style='display:none'><td colspan='7'><pre style='white-space:pre-wrap;font-size:11px;max-height:220px;overflow:auto'>" + esc(JSON.stringify(e.details, null, 2)) + "</pre></td></tr>" : "");
          }).join("") + "</tbody></table>" : "<p class='kpi-l'>no journal entries for this filter</p>";
        view().querySelectorAll("[data-jd]").forEach(function (b) {
          b.onclick = function () {
            var row = document.getElementById("jd-" + b.getAttribute("data-jd"));
            if (row) row.style.display = row.style.display === "none" ? "" : "none";
          };
        });
      }).catch(function (e) { document.getElementById("j-list").innerHTML = showErr(e); });
    }
    document.getElementById("j-refresh").onclick = load;
    document.getElementById("j-kind").onchange = load;
    document.getElementById("j-filter-sym").onchange = load;
    document.getElementById("j-q").onchange = load;
    // Complete the symbol and strategy pickers from the canonical
    // catalogues (no hardcoded lists; live quotes seed the symbols).
    api("GET", "/api/symbols").then(function (r) {
      var sel = document.getElementById("j-sym");
      if (!sel) return;
      var have = {};
      Array.prototype.forEach.call(sel.options, function (o) { have[o.value] = true; });
      ((r && (r.symbols || r.items)) || []).forEach(function (s) {
        var sym = typeof s === "string" ? s : (s.symbol || s.name);
        if (sym && !have[sym]) {
          var o = document.createElement("option");
          o.value = sym; o.textContent = sym;
          sel.appendChild(o);
          have[sym] = true;
        }
      });
    }).catch(function () {});
    api("GET", "/api/strategies").then(function (r) {
      var sel = document.getElementById("j-strat");
      if (!sel) return;
      ((r && (r.strategies || r.items)) || []).forEach(function (s) {
        if (!s.name) return;
        var o = document.createElement("option");
        o.value = s.name;
        o.textContent = s.display_name || s.name;
        sel.appendChild(o);
      });
    }).catch(function () {});
    document.getElementById("j-export").onclick = function () {
      var header = "ts,kind,symbol,strategy,status,note,ref_id\n";
      var body = lastEntries.map(function (e) {
        function q(v) { return '"' + String(v == null ? "" : v).replace(/"/g, '""') + '"'; }
        return [e.ts, e.kind, e.symbol, e.strategy, e.status, e.note, e.ref_id].map(q).join(",");
      }).join("\n");
      var blob = new Blob([header + body], { type: "text/csv" });
      var a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = "mafutani-journal.csv"; a.click();
      setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
    };
    document.getElementById("j-save").onclick = function () {
      api("POST", "/api/journal", {
        symbol: document.getElementById("j-sym").value,
        strategy: document.getElementById("j-strat").value,
        note: document.getElementById("j-note").value
      }).then(function () { document.getElementById("j-out").textContent = "saved"; load(); })
        .catch(function (e) { document.getElementById("j-out").innerHTML = showErr(e); });
    };
    load();
  }

  function pageDesktop() {
    view().innerHTML = "<h2>CommCoin Node Compositor</h2><p class='kpi-l'>Loading Wayland-like desktop…</p>";
    Promise.all([
      api("GET","/api/compositor"),
      api("GET","/api/node/status").catch(function(e){ return {error:e.message}; }),
      api("GET","/api/chain/commitment").catch(function(e){ return {error:e.message}; })
    ]).then(function(res){
      var comp = res[0], node = res[1]||{}, commit = res[2]||{};
      var out = (comp.outputs||[])[0]||{};
      var tasks = ((comp.shell||{}).tasks||[]);
      var surfs = ((comp.scene||{}).surfaces||[]);
      function surfHtml(s){
        return "<div class='card' data-sid='"+esc(s.id)+"' style='position:absolute;left:"+esc(s.x)+"px;top:"+esc(s.y)+"px;width:"+esc(s.w)+"px;height:"+Math.max(120,Math.min(360,s.h))+"px;overflow:auto;box-shadow:0 6px 18px rgba(0,0,0,.35);border:1px solid #334'>" +
          "<div style='display:flex;justify-content:space-between;gap:8px;align-items:center;background:#111827;padding:6px 8px;cursor:move'><b>"+esc(s.title||s.app_id)+"</b><span><span class='kpi-l'>"+esc(s.role||"xdg_toplevel")+" #"+esc(s.id)+"</span> <button data-close='"+esc(s.id)+"'>×</button></span></div>" +
          "<div style='padding:8px;font-size:13px'>" + (s.meta_role==='node_status' ? ("<div>Node: <b>"+esc((node.chain||{}).height)+"</b> height · epoch "+esc((node.chain||{}).epoch)+" · seeded "+esc(String((node.chain||{}).epoch_seeded))+"<br>Coin: "+esc((node.chain||{}).coin_alias||"CommCoin")+" ref $"+esc(Number((node.chain||{}).reference_value_usd||100000).toLocaleString())+" (metadata only)<br>UTXO state root: <code style='font-size:11px'>"+esc(((node.state||{}).state_root||"").slice(0,24))+"…</code></div>") :
            s.meta_role==='chain' ? ("<div>Merkle abstraction (entire cryptocurrency):<br>tx/block/state commitments & proofs via <code>/api/chain/proof/tx</code>, <code>/api/chain/commitment</code>.<br>Crypto commitment: <code style='font-size:11px'>"+esc((commit.crypto_commitment||"").slice(0,24))+"…</code><br>UTXO root: <code style='font-size:11px'>"+esc((commit.utxo_state_root||"").slice(0,24))+"…</code></div>") :
            s.meta_role==='wallet' ? ("<div>Wallet/miner/epoch seed managed in <a href='#/chain'>#/chain</a>. PQC: "+esc((node.chain||{}).pqc||"hash-based WOTS+/Merkle SHAKE256")+" (stateful index).<br>Daraja/M-Pesa: admin-guarded offramp when configured.</div>") :
            ("<div>Wayland-like surface (<code>"+esc(s.interface||"wl_surface")+"</code> / "+esc(s.role)+") committed "+esc(s.commits)+" times.</div>")) + "</div></div>";
      }
      var areaW = Math.max(900, (out.w||1280)-20), areaH = Math.max(520, (out.h||800)-220);
      view().innerHTML = "<h2>CommCoin Node Compositor <span class='kpi-l'>(Wayland-like desktop, stdlib model + web renderer)</span></h2>" +
        "<div class='warn' style='margin:8px 0;padding:8px;border:1px solid #2f6'>Wayland-inspired compositor (experimental/unaudited): wl_display/registry, wl_compositor+wl_surface, wl_output, wl_seat, xdg_wm_base/toplevel, scene+damage, shell tasks. Merkle-ized chain commitments & proofs exposed. Not hardened/certified for all industries/disciplines; no guaranteed security/consensus/value/compliance. CPIP/external refs report-only (no auto-apply). Land/asset anchors are not legal title/registry proof.</div>" +
        "<div class='kpi-row' style='gap:8px;flex-wrap:wrap'><span class='badge'>display "+esc((comp.display||{}).id)+"</span><span class='badge'>globals "+esc(((comp.display||{}).globals||[]).length)+"</span><span class='badge'>output "+esc(out.w)+"x"+esc(out.h)+"</span><span class='badge'>surfaces "+esc(surfs.length)+"</span><span class='badge'>damage "+esc((comp.scene||{}).damage_serial)+"</span><button id='desk-new'>New Toplevel</button><button id='desk-refresh'>Refresh</button></div>" +
        "<div id='desk-area' style='position:relative;margin-top:10px;width:"+areaW+"px;height:"+areaH+"px;background:linear-gradient(180deg,#0b1220,#081018);border:1px solid #334;border-radius:8px;overflow:hidden'>" + surfs.map(surfHtml).join("") + "</div>" +
        "<div class='card' style='margin-top:10px'><h3>Shell Tasks / Globals</h3><div class='kpi-l'>"+tasks.map(function(t){ return esc(t.title)+" (#"+esc(t.surface_id)+", "+esc(t.app_id)+")"; }).join(" · ")+"</div><div class='kpi-l' style='margin-top:6px'>"+((comp.display||{}).globals||[]).map(function(g){ return esc(g.interface)+"@v"+esc(g.version); }).join(" · ")+"</div></div>";
      document.getElementById('desk-refresh').onclick = pageDesktop;
      document.getElementById('desk-new').onclick = function(){ api("POST","/api/compositor/action",{cmd:"create_toplevel",payload:{title:"Toplevel",app_id:"commcoin.app",x:120+Math.random()*120,y:120+Math.random()*80,w:460,h:280}}).then(pageDesktop).catch(function(e){ alert(e.message); }); };
      view().querySelectorAll('[data-close]').forEach(function(b){ b.onclick=function(){ api("POST","/api/compositor/action",{cmd:"close",payload:{id:parseInt(b.getAttribute('data-close'),10)}}).then(pageDesktop).catch(function(e){alert(e.message);}); }; });
    }).catch(function(e){ view().innerHTML="<h2>CommCoin Node Compositor</h2><p class='error'>"+esc(e.message)+"</p>"; });
  }


  function pagePolicies() {
    hideLogin();
    view().innerHTML = "<h2>Policies & Wiki</h2><p class='kpi-l'>Loading policy set and operator wiki…</p>";
    api("GET", "/api/policies").then(function (r) {
      var sum = r.summary || {};
      var caveats = r.caveats || [];
      var wiki = r.wiki || [];
      var badges = Object.keys(sum).map(function (k) { return "<span class='badge'>" + esc(k.replace(/_/g," ")) + ": " + esc(typeof sum[k] === 'string' ? sum[k] : String(sum[k])) + "</span>"; }).join(" ");
      var caveatHtml = caveats.length ? "<ul style='margin:6px 0 0 18px'>" + caveats.map(function(c){ return "<li>" + esc(c) + "</li>"; }).join("") + "</ul>" : "";
      var doc = esc(r.document || "See docs/POLICIES.md").replace(/\n/g, "<br>");
      var cats = ["all"].concat(Array.from(new Set(wiki.map(function (a) { return a.category; }))).sort());
      view().innerHTML = "<h2>Policies & Wiki</h2>" +
        "<div class='warn' style='margin:8px 0;padding:10px;border:1px solid #b45309;background:#1f1300'>" +
        "<b>EXPERIMENTAL / UNAUDITED — NOT HARDENED OR CERTIFIED FOR ALL INDUSTRIES OR DISCIPLINES.</b><br>" +
        "Not financial, investment, legal, tax, or real-estate/title advice. No guaranteed security, consensus correctness, value, liquidity, settlement, or compliance. " +
        "Transfers/keys may be irreversible; total loss possible. " +
        "CPIP/external references are <b>report-only</b> — no safe auto-update/auto-apply. " +
        "Land/asset chain anchors are <b>not legal title or a registry</b>. " +
        "Production reliance requires independent audits, formal/threat modeling, adversarial/fuzz/fork-stall testing, vetted standardized PQC migration with versioned test vectors, and operator compliance/custody controls." +
        caveatHtml + "</div>" +
        "<div class='kpi-row' style='flex-wrap:wrap;gap:6px;margin:8px 0'>" + badges + "</div>" +
        "<h3>Policy document</h3><div class='card' style='max-height:45vh;overflow:auto;font-size:13px;line-height:1.45'>" + doc + "</div>" +
        "<h3>Operator wiki</h3>" +
        "<div class='card'><div class='row'>" +
        "<label>Search <input id='wiki-q' placeholder='login, MT5, P&L, 403…' autocomplete='off'></label>" +
        "<label>Category <select id='wiki-cat'>" + cats.map(function (c) { return "<option value='" + esc(c) + "'>" + esc(c) + "</option>"; }).join("") + "</select></label>" +
        "<span class='kpi-l' id='wiki-count'>" + wiki.length + " articles</span></div>" +
        "<div class='grid2'><div id='wiki-list' style='max-height:55vh;overflow:auto'></div>" +
        "<div id='wiki-body' class='card' style='max-height:55vh;overflow:auto;font-size:13px;line-height:1.5'></div></div></div>";

      function show(slug) {
        var a = wiki.filter(function (x) { return x.slug === slug; })[0];
        if (!a) return;
        document.getElementById("wiki-body").innerHTML = "<h3>" + esc(a.title) +
          "</h3><p class='kpi-l'>" + esc(a.category) + "</p><div style='white-space:pre-wrap'>" +
          esc(a.body) + "</div>";
      }
      function list() {
        var q = (document.getElementById("wiki-q").value || "").toLowerCase();
        var cat = document.getElementById("wiki-cat").value;
        var items = wiki.filter(function (a) {
          if (cat !== "all" && a.category !== cat) return false;
          if (!q) return true;
          return (a.title + " " + a.category + " " + a.body).toLowerCase().indexOf(q) >= 0;
        });
        document.getElementById("wiki-count").textContent = items.length + " article(s)";
        document.getElementById("wiki-list").innerHTML = items.map(function (a) {
          return "<button type='button' class='wiki-link' data-wiki='" + esc(a.slug) + "'>" +
            esc(a.title) + "<br><span class='kpi-l'>" + esc(a.category) + "</span></button>";
        }).join("") || "<p class='kpi-l'>no matches</p>";
        view().querySelectorAll("[data-wiki]").forEach(function (b) {
          b.onclick = function () { show(b.getAttribute("data-wiki")); };
        });
      }
      document.getElementById("wiki-q").oninput = list;
      document.getElementById("wiki-cat").onchange = list;
      list();
      if (wiki.length) show(wiki[0].slug);
    }).catch(function (e) { view().innerHTML = "<h2>Policies</h2><p class='error'>" + esc(e.message) + "</p>"; });
  }

  function pageInvestor() {
    hideLogin();
    view().innerHTML = "<h2>Investor Overview</h2><p class='page-purpose'>Live account performance, market coverage and operating controls. Every figure is read from the database.</p><div class='warn' style='margin:8px 0;padding:8px;border:1px solid #b45309;background:#1f1300'><b>Roast:</b> Non-PQC crypto and non-CPIP operators are roasted in <a href='#/docs/ROAST_NON_PQC_AND_NON_CPIP.md'>docs/ROAST_NON_PQC_AND_NON_CPIP.md</a> — including WOTS-based chains (Minima, ETH, BTC) and their CSRF/reuse vulnerabilities.</div><div id='inv-body'><p class='kpi-l'>Loading…</p></div>";
    Promise.all([
      api("GET", "/api/portfolio").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/screener?limit=200").catch(function (e) { return { results: [], error: e.message }; }),
      api("GET", "/api/strategies").catch(function () { return { strategies: [] }; }),
      api("GET", "/api/policies").catch(function () { return {}; }),
      api("GET", "/api/status").catch(function () { return {}; })
    ]).then(function (res) {
      var p = res[0] || {}, rows = (res[1] && res[1].results) || [];
      var strategies = (res[2] && res[2].strategies) || [];
      var pol = res[3] || {}, status = res[4] || {};
      if (p.error) { document.getElementById("inv-body").innerHTML = showErr(p); return; }
      var sum = p.summary || {};
      var movers = rows.slice().sort(function (a, b) {
        return Math.abs(b.change_pct || 0) - Math.abs(a.change_pct || 0);
      }).slice(0, 8);
      var moverRows = movers.map(function (m) {
        return "<tr><td>" + esc(m.symbol) + "</td><td>" + esc(m.name) + "</td><td>" + num(m.last) +
          "</td><td class='" + ((m.change_pct || 0) >= 0 ? "pos" : "neg") + "'>" +
          (m.change_pct == null ? "—" : (m.change_pct >= 0 ? "+" : "") + m.change_pct + "%") + "</td></tr>";
      }).join("");
      var stratRows = strategies.map(function (s) {
        return "<tr><td>" + esc(s.name) + "</td><td>" + esc(s.tier_required) + "</td><td>" + esc(s.mode) + "</td></tr>";
      }).join("");
      var checks = status.checks || {};
      var checkRows = Object.keys(checks).map(function (k) {
        return "<tr><td>" + esc(k) + "</td><td class='" + (/^(up|configured)$/.test(String(checks[k])) ? "pos" : "neg") + "'>" + esc(checks[k]) + "</td></tr>";
      }).join("");
      document.getElementById("inv-body").innerHTML =
        "<div class='cards'>" +
        "<div class='card kpi'><h3>Equity</h3><div class='kpi-v'>" + num(p.equity != null ? p.equity : p.cash) + "</div><div class='kpi-l'>cash " + num(p.cash) + "</div></div>" +
        "<div class='card kpi'><h3>Total P&amp;L</h3><div class='kpi-v " + ((sum.total_pnl || 0) >= 0 ? "up" : "down") + "'>" + num(sum.total_pnl) + "</div><div class='kpi-l'>real " + num(sum.realized_pnl) + " / unreal " + num(sum.unrealized_pnl) + "</div></div>" +
        "<div class='card kpi'><h3>Open positions</h3><div class='kpi-v'>" + ((p.positions || []).length) + "</div><div class='kpi-l'>market value " + num(sum.market_value) + "</div></div>" +
        "<div class='card kpi'><h3>Universe</h3><div class='kpi-v'>" + rows.length + "</div><div class='kpi-l'>instruments with stored candles</div></div>" +
        "<div class='card kpi'><h3>Trading mode</h3><div class='kpi-v'>" + (p.paper_enabled === false ? "LIVE" : "PAPER") + "</div><div class='kpi-l'>" + esc(p.live_reason || p.live_venue || "local") + "</div></div>" +
        "</div>" +
        "<div class='grid2'>" +
        "<div class='card'><h3>Top movers</h3><table><thead><tr><th>Symbol</th><th>Name</th><th>Last</th><th>Day</th></tr></thead><tbody>" + moverRows + "</tbody></table></div>" +
        "<div class='card'><h3>System status</h3><table><thead><tr><th>Check</th><th>State</th></tr></thead><tbody>" + checkRows + "</tbody></table>" +
        "<p class='kpi-l'>Policy set updated " + esc(pol.updated || "—") + " · <a href='#/policies'>read policies</a></p></div>" +
        "</div>" +
        "<div class='card'><h3>Strategy catalog</h3><table><thead><tr><th>Strategy</th><th>Tier</th><th>Mode</th></tr></thead><tbody>" + stratRows + "</tbody></table></div>" +
        "<div class='card'><h3>Investor pack</h3><p class='kpi-l'>Export the current account snapshot as JSON for due diligence.</p>" +
        "<button type='button' id='inv-export'>Download snapshot</button> " +
        "<a class='btn' href='Mafutani_Textbook.pdf' download>Download textbook (PDF)</a></div>";
      var ex = document.getElementById("inv-export");
      if (ex) ex.onclick = function () {
        var blob = new Blob([JSON.stringify({ generated_at: new Date().toISOString(), portfolio: p, universe: rows.length, policies: pol.summary || {} }, null, 2)], { type: "application/json" });
        var a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = "mafutani-investor-snapshot.json";
        a.click();
        setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
      };
    }).catch(function (e) {
      document.getElementById("inv-body").innerHTML = showErr(e);
    });
  }

  function pageAdmin() {
    hideLogin();
    view().innerHTML = "<h2>Admin Console</h2><p class='kpi-l'>Loading operational data…</p>";
    Promise.all([
      api("GET", "/api/admin/overview").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/admin/readiness").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/admin/audit").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/admin/users").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/symbols").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/live/config").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/admin/gaps").catch(function (e) { return { gaps: [], error: e.message }; }),
      api("GET", "/api/admin/journal?limit=100").catch(function (e) { return { entries: [], error: e.message }; }),
      api("GET", "/api/admin/hardening").catch(function (e) { return { controls: [], error: e.message }; }),
      api("GET", "/api/venues").catch(function (e) { return { venues: [], error: e.message }; }),
      api("GET", "/api/admin/cash?status=pending").catch(function (e) { return { movements: [], error: e.message }; }),
      api("GET", "/api/admin/cash/reconcile").catch(function (e) { return { error: e.message }; }),
      api("GET", "/api/admin/orders/pending").catch(function (e) { return { orders: [], error: e.message }; }),
      api("GET", "/api/admin/settings").catch(function (e) { return { settings: {}, error: e.message }; })
    ]).then(function (res) {
      var ov = res[0] || {}, ready = res[1] || {}, audit = res[2] || {};
      var usersRes = res[3] || {}, symsRes = res[4] || {}, live = res[5] || {}, gapsRes = res[6] || {}, ledgerRes = res[7] || {}, hardRes = res[8] || {}, venuesRes = res[9] || {}, cashRes = res[10] || {}, reconRes = res[11] || {}, apprRes = res[12] || {}, setRes = res[13] || {};
      if (ov.error) {
        view().innerHTML = "<h2>Admin Console</h2><p class='error'>" + esc(ov.error) + "</p>";
        return;
      }
      var o = ov.overview || {};
      var kpis = ["users", "accounts", "cash", "symbols", "candles_daily", "orders", "active_sessions"].map(function (k) {
        var v = o[k];
        if (v == null) return "";
        if (k === "cash") v = num(v, 2);
        return "<div class='card kpi'><h3>" + esc(k.replace(/_/g, " ")) + "</h3><div class='kpi-v'>" + esc(v) + "</div></div>";
      }).join("");

      var users = usersRes.users || [];
      var userRows = users.map(function (u) {
        var tiers = ["Free", "Pro", "Institutional", "Admin"].map(function (t) {
          return "<option value='" + t + "'" + (u.tier === t ? " selected" : "") + ">" + t + "</option>";
        }).join("");
        return "<tr><td>" + esc(u.id) + "</td><td>" + esc(u.email) + "</td>" +
          "<td>" + esc(u.display_name || "—") + "</td>" +
          "<td><select data-tier='" + esc(u.id) + "'>" + tiers + "</select></td>" +
          "<td>" + num(u.cash, 2) + "</td><td>" + num(u.equity, 2) + "</td>" +
          "<td>" + (u.disabled ? "<span class='neg'>disabled</span>" : "<span class='pos'>active</span>") + "</td>" +
          "<td>" + (Number(u.last_login_ts) > 0 ? esc(fmtTs(u.last_login_ts)) : "never") + "</td>" +
          "<td><button type='button' data-toggle-user='" + esc(u.id) + "' data-disabled='" + (u.disabled ? "0" : "1") + "'>" +
          (u.disabled ? "Enable" : "Disable") + "</button> " +
          "<button type='button' data-revoke='" + esc(u.id) + "'>Revoke sessions</button></td></tr>";
      }).join("") || "<tr><td colspan='9' class='dim'>no users</td></tr>";

      var syms = symsRes.symbols || [];
      var symRows = syms.map(function (s) {
        return "<tr><td>" + esc(s.symbol) + "</td><td>" + esc(s.name) + "</td><td>" + esc(s.asset_type) +
          "</td><td>" + esc(s.exchange) + "</td><td>" + (Number(s.enabled) ? "<span class='pos'>on</span>" : "<span class='dim'>off</span>") +
          "</td><td><button type='button' data-toggle-symbol='" + esc(s.symbol) + "' data-enabled='" + (Number(s.enabled) ? "0" : "1") + "'>" +
          (Number(s.enabled) ? "Disable" : "Enable") + "</button></td></tr>";
      }).join("") || "<tr><td colspan='6' class='dim'>no symbols</td></tr>";

      var auditRows = (audit.audit || []).slice(0, 40).map(function (a) {
        return "<tr><td>" + esc(a.ts) + "</td><td>" + esc(a.action) + "</td><td>" + esc(a.actor_user_id == null ? "—" : a.actor_user_id) +
          "</td><td>" + esc(a.tier || "") + "</td></tr>";
      }).join("") || "<tr><td colspan='4' class='dim'>no audit entries</td></tr>";

      var checks = ready.checks || {};
      // /api/admin/readiness returns checks as either a dict of
      // name->state (hosted TS) or a list of {name, ok, detail}
      // objects (Python nodes). Render both, and never stringify an
      // object into a cell.
      var checkList = Array.isArray(checks)
        ? checks.map(function (c) {
            return {
              name: c.name || c.id || c.check || c.label || "check",
              v: c.ok ? (c.state || "pass") : (c.state || "open"),
              detail: c.detail || c.note || ""
            };
          })
        : Object.keys(checks).map(function (k) {
            return { name: k, v: String(checks[k]), detail: "" };
          });
      var checkRows = checkList.map(function (c) {
        var v = String(c.v);
        var cls = /^(up|configured|pass|true|ok)$/i.test(v) ? "pos" : "neg";
        return "<tr><td>" + esc(c.name) + "</td><td class='" + cls + "'" +
          (c.detail ? " title='" + esc(c.detail) + "'" : "") + ">" +
          esc(v) + "</td></tr>";
      }).join("") || "<tr><td colspan='2' class='dim'>no checks</td></tr>";

      var themes = ["terminal", "midnight", "graphite", "contrast"];
      var currentTheme = "terminal";
      try { currentTheme = localStorage.getItem("mafutani_theme") || "terminal"; } catch (e) {}
      var themeOpts = themes.map(function (t) {
        return "<option value='" + t + "'" + (t === currentTheme ? " selected" : "") + ">" + t + "</option>";
      }).join("");

      view().innerHTML = "<h2>Admin Console</h2>" +
        "<p class='kpi-l'>Operator controls, account management, venue configuration and audit trail.</p>" +
        "<div class='cards'>" + kpis + "</div>" +
        "<div class='card'><h3>Users</h3>" +
        "<div class='row'><input id='admin-user-q' placeholder='filter email or name' autocomplete='off'>" +
        "<button type='button' id='admin-new-toggle'>New user</button></div>" +
        "<div id='admin-new-form' class='card' style='display:none;margin:8px 0'><div class='row'>" +
        "<label>Email <input id='nu-email' type='email'></label>" +
        "<label>Name <input id='nu-name'></label>" +
        "<label>Tier <select id='nu-tier'><option>Free</option><option>Pro</option><option>Institutional</option><option>Admin</option></select></label>" +
        "<label>Password <input id='nu-pass' type='password'></label>" +
        "<button type='button' class='primary' id='nu-create'>Create</button></div><div id='nu-out' class='kpi-l'></div></div>" +
        "<table><thead><tr><th>ID</th><th>Email</th><th>Name</th><th>Tier</th><th>Cash</th><th>Equity</th><th>State</th><th>Last login</th><th>Action</th></tr></thead><tbody>" + userRows + "</tbody></table></div>" +
        "<div class='card'><h3>Instruments</h3><table><thead><tr><th>Symbol</th><th>Name</th><th>Class</th><th>Venue</th><th>State</th><th>Action</th></tr></thead><tbody>" + symRows + "</tbody></table></div>" +
        "<div class='grid2'>" +
        "<div class='card'><h3>System readiness</h3><table><thead><tr><th>Check</th><th>State</th></tr></thead><tbody>" + checkRows + "</tbody></table>" +
        "<p class='kpi-l'>Live venue: <b>" + esc(live.venue || "MT5") + "</b> · " +
        (live.available ? "<span class='pos'>available</span>" : "<span class='neg'>unavailable</span>") +
        " · " + esc(live.reason || "") + "</p>" +
        "<button type='button' id='admin-live-test'>Test MT5 bridge</button>" +
        "<div id='admin-live-out' class='kpi-l'></div></div>" +
        "<div class='card'><h3>Appearance</h3><label>Theme <select id='admin-theme'>" + themeOpts + "</select></label>" +
        "<p class='kpi-l'>Saved per browser. Applies immediately.</p>" +
        "<h3>Build</h3><p class='kpi-l'>Paper execution live · daily Yahoo history · MT5 bridge required for live orders.</p></div>" +
        "</div>" +
        "<div class='card'><h3>Trade ledger (all users)</h3>" +
        "<p class='kpi-l'>orders " + esc(((ledgerRes.reconciliation||{}).orders)||0) +
        " · missing journal " + esc(((ledgerRes.reconciliation||{}).missing_journal)||0) + "</p>" +
        "<table><thead><tr><th>Time</th><th>User</th><th>Kind</th><th>Symbol</th><th>Strategy</th><th>Note</th><th>Ref</th><th>Order status</th><th>Action</th></tr></thead><tbody>" +
        ((ledgerRes.entries || []).map(function (e) {
          var action = "—";
          if (e.kind === "trade_request" && e.order_status) {
            var oid = String(e.ref_id || "").replace("order:", "");
            if (e.order_status === "pending_approval") {
              action = "<button type='button' data-appr-ok='" + esc(oid) + "'>Approve</button> " +
                "<button type='button' data-appr-no='" + esc(oid) + "'>Reject</button>";
            } else if (e.order_status === "execution_failed") {
              action = "<button type='button' data-appr-retry='" + esc(oid) + "'>Retry</button> " +
                "<button type='button' data-order-fill='" + esc(oid) + "'>Fill</button>";
            } else if (e.order_status === "awaiting_manual_fill") {
              action = "<button type='button' data-order-fill='" + esc(oid) + "'>Fill</button>";
            }
          } else if (e.kind === "cash" && e.cash_status === "pending") {
            var cid = String(e.ref_id || "").replace("cash:", "");
            action = "<button type='button' data-cash-ok='" + esc(cid) + "'>Confirm</button> " +
              "<button type='button' data-cash-no='" + esc(cid) + "'>Reject</button>";
          }
          return "<tr><td>" + esc(e.ts) + "</td><td>" + esc(e.email) + "</td><td>" + esc(e.kind) +
            "</td><td>" + esc(e.symbol) + "</td><td>" + esc(e.strategy) + "</td><td>" + esc((e.note || "").slice(0, 120)) +
            "</td><td>" + esc(e.ref_id || "") + "</td><td>" + esc(e.order_status || e.cash_status || "—") +
            (e.required_approvals ? " (" + esc(e.approvals_count) + "/" + esc(e.required_approvals) + ")" : "") +
            "</td><td>" + action + "</td></tr>";
        }).join("") || "<tr><td colspan='9' class='dim'>no journal entries</td></tr>") +
        "</tbody></table></div>" +
        "<div class='card'><h3>Manual controls</h3>" +
        "<p class='kpi-l'>These switches apply immediately. Every change is audited.</p>" +
        "<div class='grid2'>" +
        "<label><input type='checkbox' id='set-order-approval' style='width:auto'" + ((setRes.settings || {}).order_approval_required === "true" ? " checked" : "") + "> Require admin approval for live orders</label>" +
        "<label><input type='checkbox' id='set-cash-approval' style='width:auto'" + ((setRes.settings || {}).cash_approval_required === "true" ? " checked" : "") + "> Require admin approval for cash deposits</label>" +
        "<label><input type='checkbox' id='set-live' style='width:auto'" + ((setRes.settings || {}).live_trading_enabled === "true" ? " checked" : "") + "> Allow live trading</label>" +
        "<label>Large-move threshold <input id='set-threshold' type='number' min='0' value='" + esc((setRes.settings || {}).order_consensus_threshold || "100000") + "'></label>" +
        "<label>M-Pesa C2C number <input id='set-mpesa' value='" + esc((setRes.settings || {}).mpesa_c2c_number || "+254713270444") + "'></label>" +
        "<label>M-Pesa name <input id='set-mpesa-name' value='" + esc((setRes.settings || {}).mpesa_c2c_name || "Mafutani") + "'></label>" +
        "<label>USD/KES rate <input id='set-usd-kes' type='number' min='1' step='any' value='" + esc((setRes.settings || {}).usd_kes_rate || "130") + "'></label>" +
        "<label>MFT/USD price <input id='set-mft-price' type='number' min='0' step='any' value='" + esc((setRes.settings || {}).mft_usd_price || "0") + "' title='0 excludes CommCoin from equity'></label>" +
        "<label><input type='checkbox' id='set-manual-only' style='width:auto'" + ((setRes.settings || {}).manual_execution_only === "true" ? " checked" : "") + "> Manual execution only (no auto venue)</label>" +
        "</div><button type='button' class='primary' id='set-save'>Save controls</button><div id='set-out' class='kpi-l'></div></div>" +
        "<div class='card'><h3>Trade approvals</h3>" +
        "<p class='kpi-l'>pending " + esc((apprRes.orders || []).length) + " · large moves require all active admins</p>" +
        "<table><thead><tr><th>ID</th><th>User</th><th>Symbol</th><th>Side</th><th>Qty</th><th>Price</th><th>Approvals</th><th>Status</th><th>Action</th></tr></thead><tbody>" +
        (((apprRes.orders || []).map(function (o) {
          var approvals = (o.approvals || []).map(function (a) { return a.email + ":" + a.decision; }).join(", ");
          return "<tr><td>" + esc(o.id) + "</td><td>" + esc(o.email) + "</td><td>" + esc(o.symbol) + "</td><td>" + esc(o.side) +
            "</td><td>" + num(o.qty) + "</td><td>" + num(o.price) + "</td><td>" + esc(o.approvals_count) + "/" + esc(o.required_approvals) +
            (approvals ? "<br><span class='kpi-l'>" + esc(approvals) + "</span>" : "") + "</td><td>" + esc(o.status) +
            "</td><td><button type='button' data-appr-ok='" + esc(o.id) + "'>Approve</button> " +
            "<button type='button' data-appr-no='" + esc(o.id) + "'>Reject</button>" +
            (o.status === "execution_failed" ? " <button type='button' data-appr-retry='" + esc(o.id) + "'>Retry</button>" : "") +
            ((o.status === "awaiting_manual_fill" || o.status === "execution_failed") ? " <button type='button' data-order-fill='" + esc(o.id) + "'>Fill</button>" : "") +
            "</td></tr>";
        }).join("") || "<tr><td colspan='9' class='dim'>no pending trade approvals</td></tr>")) + "</tbody></table></div>" +
        "<div class='card'><h3>Cash approvals (M-Pesa C2C)</h3>" +
        "<p class='kpi-l'>pending " + esc(cashRes.movements ? cashRes.movements.length : 0) +
        " · confirmed deposits " + num(reconRes.confirmed_deposits) +
        " · account cash " + num(reconRes.account_cash) + "</p>" +
        "<table><thead><tr><th>ID</th><th>User</th><th>Amount</th><th>Ref</th><th>Status</th><th>Action</th></tr></thead><tbody>" +
        (((cashRes.movements || []).map(function (m) {
          return "<tr><td>" + esc(m.id) + "</td><td>" + esc(m.email) + "</td><td>" + num(m.amount) + " " + esc(m.currency) +
            "</td><td>" + esc(m.external_reference) + "</td><td>" + esc(m.status) +
            "</td><td><button type='button' data-cash-ok='" + esc(m.id) + "'>Confirm</button> " +
            "<button type='button' data-cash-no='" + esc(m.id) + "'>Reject</button></td></tr>";
        }).join("") || "<tr><td colspan='6' class='dim'>no pending deposits</td></tr>")) + "</tbody></table></div>" +
        "<div class='card'><h3>Venue adapters (zero dependency)</h3>" +
        "<table><thead><tr><th>Adapter</th><th>Configured</th><th>Live</th><th>Dependency</th><th>Capabilities</th><th>Detail</th></tr></thead><tbody>" +
        ((venuesRes.venues || []).map(function (v) {
          return "<tr><td>" + esc(v.label) + "</td><td class='" + (v.configured ? "pos" : "neg") + "'>" + (v.configured ? "yes" : "no") +
            "</td><td>" + (v.live ? "yes" : "no") + "</td><td>" + esc(v.dependency) + "</td><td>" +
            esc((v.capabilities || []).join(", ")) + "</td><td>" + esc(v.detail) + "</td></tr>";
        }).join("") || "<tr><td colspan='6' class='dim'>no adapters</td></tr>") + "</tbody></table></div>" +
        "<div class='card'><h3>Hardening baseline</h3>" +
        "<p class='kpi-l'>CPIP-informed defensive controls · report-only reference · score " +
        esc(hardRes.score_pct == null ? "—" : hardRes.score_pct + "%") + " (" +
        esc(hardRes.passed || 0) + "/" + esc(hardRes.scored || 0) + " scored, " +
        esc(hardRes.manual || 0) + " manual)</p>" +
        "<div style='height:8px;background:var(--panel3);border-radius:2px;overflow:hidden;margin:6px 0'>" +
        "<div style='height:100%;width:" + Math.min(100, Number(hardRes.score_pct) || 0) + "%;background:var(--up)'></div></div>" +
        "<table><thead><tr><th>Control</th><th>Area</th><th>Status</th><th>Evidence</th><th>Action</th></tr></thead><tbody>" +
        ((hardRes.controls || []).map(function (c) {
          var cls = c.status === "pass" ? "pos" : (c.status === "fail" ? "neg" : "dim");
          return "<tr><td>" + esc(c.id) + "</td><td>" + esc(c.area) + "</td><td class='" + cls + "'>" + esc(c.status) +
            "</td><td>" + esc(c.evidence) + "</td><td>" + esc(c.action) + "</td></tr>";
        }).join("") || "<tr><td colspan='5' class='dim'>no baseline</td></tr>") + "</tbody></table></div>" +
        "<div class='card'><h3>Risk & gap register</h3><table><thead><tr><th>Area</th><th>Severity</th><th>Status</th><th>Owner</th><th>Detail</th></tr></thead><tbody>" +
        ((gapsRes.gaps || []).map(function (g) {
          var cls = g.status === "open" ? "neg" : (g.status === "configured" || g.status === "closed" ? "pos" : "dim");
          return "<tr><td>" + esc(g.area) + "</td><td>" + esc(g.severity) + "</td><td class='" + cls + "'>" + esc(g.status) +
            "</td><td>" + esc(g.owner) + "</td><td>" + esc(g.detail) + "</td></tr>";
        }).join("") || "<tr><td colspan='5' class='dim'>no register</td></tr>") + "</tbody></table></div>" +
        "<div class='card'><h3>Audit trail</h3><table><thead><tr><th>Time</th><th>Action</th><th>Actor</th><th>Tier</th></tr></thead><tbody>" + auditRows + "</tbody></table></div>";

      view().querySelectorAll("[data-toggle-user]").forEach(function (b) {
        b.onclick = function () {
          b.disabled = true;
          api("POST", "/api/admin/users/" + encodeURIComponent(b.getAttribute("data-toggle-user")) + "/status",
              { disabled: b.getAttribute("data-disabled") === "1" })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      view().querySelectorAll("[data-tier]").forEach(function (sel) {
        sel.onchange = function () {
          api("POST", "/api/admin/users/" + encodeURIComponent(sel.getAttribute("data-tier")) + "/tier",
              { tier: sel.value })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); });
        };
      });
      var uq = document.getElementById("admin-user-q");
      if (uq) uq.oninput = function () {
        var v = uq.value.trim().toLowerCase();
        view().querySelectorAll("table tbody tr").forEach(function (tr) {
          if (tr.querySelector("[data-toggle-user]") || tr.querySelector("[data-revoke]")) {
            tr.style.display = !v || tr.textContent.toLowerCase().indexOf(v) >= 0 ? "" : "none";
          }
        });
      };
      var nt = document.getElementById("admin-new-toggle");
      var nf = document.getElementById("admin-new-form");
      if (nt && nf) nt.onclick = function () { nf.style.display = nf.style.display === "none" ? "" : "none"; };
      var nc = document.getElementById("nu-create");
      if (nc) nc.onclick = function () {
        var out = document.getElementById("nu-out");
        nc.disabled = true;
        api("POST", "/api/admin/users", {
          email: document.getElementById("nu-email").value,
          display_name: document.getElementById("nu-name").value,
          tier: document.getElementById("nu-tier").value,
          password: document.getElementById("nu-pass").value
        }).then(function (r) { out.innerHTML = "<span class='pos'>created " + esc(r.user.email) + "</span>"; })
          .catch(function (e) { out.innerHTML = showErr(e); nc.disabled = false; });
      };
      view().querySelectorAll("[data-revoke]").forEach(function (b) {
        b.onclick = function () {
          if (!confirm("Revoke every session for this user?")) return;
          b.disabled = true;
          api("POST", "/api/admin/users/" + encodeURIComponent(b.getAttribute("data-revoke")) + "/revoke", {})
            .then(function (r) { alert("Revoked " + r.revoked + " session(s)."); pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      var setSave = document.getElementById("set-save");
      if (setSave) setSave.onclick = function () {
        var payload = {
          order_approval_required: document.getElementById("set-order-approval").checked ? "true" : "false",
          cash_approval_required: document.getElementById("set-cash-approval").checked ? "true" : "false",
          live_trading_enabled: document.getElementById("set-live").checked ? "true" : "false",
          order_consensus_threshold: document.getElementById("set-threshold").value,
          mpesa_c2c_number: document.getElementById("set-mpesa").value,
          mpesa_c2c_name: document.getElementById("set-mpesa-name").value,
          usd_kes_rate: document.getElementById("set-usd-kes").value,
          mft_usd_price: document.getElementById("set-mft-price").value,
          manual_execution_only: document.getElementById("set-manual-only").checked ? "true" : "false"
        };
        setSave.disabled = true;
        api("POST", "/api/admin/settings", { settings: payload })
          .then(function () { document.getElementById("set-out").innerHTML = "<span class='pos'>saved</span>"; })
          .catch(function (e) { document.getElementById("set-out").innerHTML = showErr(e); })
          .then(function () { setSave.disabled = false; });
      };
      view().querySelectorAll("[data-appr-ok]").forEach(function (b) {
        b.onclick = function () {
          var note = prompt("Approval note (optional)") || "";
          b.disabled = true;
          api("POST", "/api/admin/orders/" + encodeURIComponent(b.getAttribute("data-appr-ok")) + "/approve", { note: note })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      view().querySelectorAll("[data-appr-no]").forEach(function (b) {
        b.onclick = function () {
          var note = prompt("Reason for rejection") || "";
          b.disabled = true;
          api("POST", "/api/admin/orders/" + encodeURIComponent(b.getAttribute("data-appr-no")) + "/reject", { note: note })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      view().querySelectorAll("[data-order-fill]").forEach(function (b) {
        b.onclick = function () {
          var price = prompt("Execution price for order #" + b.getAttribute("data-order-fill") + "?");
          if (price == null) return;
          var p = parseFloat(price);
          if (!isFinite(p) || p <= 0) { alert("price must be greater than 0"); return; }
          b.disabled = true;
          api("POST", "/api/admin/orders/" + encodeURIComponent(b.getAttribute("data-order-fill")) + "/fill", { price: p })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      view().querySelectorAll("[data-appr-retry]").forEach(function (b) {
        b.onclick = function () {
          b.disabled = true;
          api("POST", "/api/admin/orders/" + encodeURIComponent(b.getAttribute("data-appr-retry")) + "/retry", {})
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      view().querySelectorAll("[data-cash-ok]").forEach(function (b) {
        b.onclick = function () {
          if (!confirm("Confirm M-Pesa receipt for movement #" + b.getAttribute("data-cash-ok") + "?")) return;
          b.disabled = true;
          api("POST", "/api/admin/cash/" + encodeURIComponent(b.getAttribute("data-cash-ok")) + "/confirm", {})
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      view().querySelectorAll("[data-cash-no]").forEach(function (b) {
        b.onclick = function () {
          var note = prompt("Reason for rejecting this deposit?") || "";
          b.disabled = true;
          api("POST", "/api/admin/cash/" + encodeURIComponent(b.getAttribute("data-cash-no")) + "/reject", { note: note })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      var liveTest = document.getElementById("admin-live-test");
      if (liveTest) liveTest.onclick = function () {
        var out = document.getElementById("admin-live-out");
        liveTest.disabled = true;
        out.textContent = "testing…";
        api("POST", "/api/admin/live/test", {})
          .then(function (r) { out.innerHTML = "<span class='pos'>bridge OK</span> HTTP " + esc(r.status) + " " + esc(r.response || ""); })
          .catch(function (e) { out.innerHTML = "<span class='neg'>" + esc(e.message) + "</span>"; })
          .then(function () { liveTest.disabled = false; });
      };
      view().querySelectorAll("[data-toggle-symbol]").forEach(function (b) {
        b.onclick = function () {
          b.disabled = true;
          api("POST", "/api/admin/symbols/" + encodeURIComponent(b.getAttribute("data-toggle-symbol")) + "/status",
              { enabled: b.getAttribute("data-enabled") === "1" })
            .then(function () { pageAdmin(); })
            .catch(function (e) { alert(e.message); b.disabled = false; });
        };
      });
      var themeSel = document.getElementById("admin-theme");
      if (themeSel) themeSel.onchange = function () {
        try { localStorage.setItem("mafutani_theme", themeSel.value); } catch (e) {}
        applyTheme(themeSel.value);
      };
    }).catch(function (e) {
      view().innerHTML = "<h2>Admin Console</h2><p class='error'>" + esc(e.message) + "</p>";
    });
  }

  function pageChain() {
    view().innerHTML = "<h2>Mafutani Chain (MFT / CommCoin)</h2><p class='kpi-l'>Loading…</p>";
    Promise.all([
      api("GET", "/api/chain/info"),
      api("GET", "/api/chain/blocks?limit=8"),
      api("GET", "/api/chain/wallet"),
      api("GET", "/api/offramp/mpesa/info").catch(function(e){ return {offramp:{error:e.message,enabled:false}}; }),
      api("GET", "/api/offramp/mpesa").catch(function(){ return {requests:[]}; })
    ]).then(function (res) {
      var info = res[0], bl = res[1], w = res[2], off = (res[3]||{}).offramp||{}, reqs = (res[4]||{}).requests||[];
      var walletHtml = !w.exists ?
        "<p>No chain wallet. <button id='mft-create-wallet'>Create PQC Wallet</button></p>" +
        "<p class='kpi-l'>Hash-based PQC (WOTS+/Merkle, SHAKE256). Stateful: never reuse old backups.</p>" :
        "<div>Address <code>" + esc(w.address) + "</code><br>Spendable <b>" + esc(w.balance_mft||"0") + " MFT</b> (epoch " + esc(w.epoch) + ") · expired utxos " + esc(w.expired_utxo_count||0) + "<br>Sigs used " + esc(w.signatures_used) + "/" + esc(w.signatures_max) + " <span class='kpi-l'>" + esc(w.pub_fingerprint||"") + "</span></div>";
      var rows = (bl.blocks||[]).map(function (b) {
        return "<tr><td>" + esc(b.height) + "</td><td><code>" + esc((b.hash||"").slice(0,16)) + "…</code></td><td>" + esc(b.epoch) + "</td><td>" + esc(b.tx_count) + "</td><td>" + esc(b.bits) + "</td></tr>";
      }).join("");
      var reqRows = reqs.slice(0,8).map(function(r){
        return "<tr><td>"+esc(r.id)+"</td><td>"+esc(r.amount_mft)+"</td><td>KES "+esc(r.amount_kes)+"</td><td>"+esc(r.phone)+"</td><td>"+esc(r.status)+"</td></tr>";
      }).join("") || "<tr><td colspan='5' class='dim'>No requests yet</td></tr>";
      var offDisabled = !off.enabled;
      view().innerHTML = "<h2>Mafutani Chain (MFT / CommCoin)</h2>" +
        "<div class='warn' style='margin:8px 0;padding:10px;border:1px solid #b45309;background:#1f1300'><b>EXPERIMENTAL / UNAUDITED.</b> CommCoin/MFT is SBC-mineable PoW (SHAKE256) with hash-based PQC signatures. <b>6-month epochs seed 100,000,000,000 " + esc(info.coin_symbol||"MFT") + "</b>; outputs may expire/be replaced by deterministic epoch seeding. <b>$100,000/CommCoin is reference/config metadata only</b> (not a market price/guarantee). <b>Not hardened/certified for all industries or disciplines.</b> No guaranteed security, consensus, value, liquidity, settlement, or compliance. CPIP/external refs are report-only (no auto-apply). <b>Land/asset anchors are NOT legal title/registry/ownership proof</b>; current token expiry may be unsuitable for durable land/title. Total loss possible.</div>" +
        "<div class='grid'>" +
        "<div class='card'><h3>Chain</h3><p>Height <b>" + esc(info.height) + "</b> · epoch <b>" + esc(info.epoch) + "</b> · seeded " + esc(String(info.epoch_seeded)) + " · next bits " + esc(info.next_bits) + "</p><p class='kpi-l'>Coin <b>" + esc(info.coin_name||"Mafutani Coin") + " (" + esc(info.coin_symbol||"MFT") + ", " + esc(info.coin_alias||"CommCoin") + ")</b> · reward " + esc(info.epoch_reward_mft) + " / epoch · lifetime " + esc(info.token_lifetime_epochs) + " epoch(s)</p><p class='kpi-l'><b>Reference value:</b> $ " + esc(Number(info.reference_value_usd||100000).toLocaleString()) + " USD / " + esc(info.coin_symbol||"MFT") + " <span style='opacity:.8'>(" + esc(info.reference_value_note||"reference only, not a market price/guarantee") + ")</span></p><p class='kpi-l'>" + esc(info.pqc) + "</p></div>" +
        "<div class='card'><h3>Wallet</h3>" + walletHtml + "</div>" +
        "</div>" +
        "<div class='card'><h3>Mine (SBC-friendly rounds)</h3><p class='kpi-l'>Runs a limited PoW search on the server and submits a block if found. Use small rounds on shared/SBC hosts.</p>" +
        "<button id='mft-mine'>Mine rounds</button> <input id='mft-rounds' type='number' value='200000' min='1000' max='2000000' style='width:120px'> <span id='mft-mine-out' class='kpi-l'></span></div>" +
        "<div class='card'><h3>Send MFT / Anchor Record</h3>" +
        "<p class='kpi-l'>Requires explicit confirmation. Transfers may be irreversible. Amount/data capacity is technically bounded (UTXOs, tx/block bounds, memo/record byte limits, wallet PQC signature capacity, token expiry). Memo/record anchors are <b>not legal title, not a registry, not proof of ownership</b>. Large records must be anchored by hash/reference off-chain.</p>" +
        "<p><input id='mft-to' placeholder='mft1… address' style='width:60%'> <input id='mft-amt' type='number' min='0' step='any' placeholder='amount MFT' style='width:140px'> <button id='mft-send'>Confirm, Sign & Mine</button></p>" +
        "<p><input id='mft-memo' placeholder='Memo (bounded)' style='width:95%'></p>" +
        "<p><textarea id='mft-record' placeholder='Optional record JSON anchor (bounded), e.g. {\"kind\":\"land_anchor\",\"hashes\":[{\"alg\":\"sha256\",\"value\":\"...\"}],\"parcel\":\"...\",\"jurisdiction\":\"...\"}. NOT legal title/registry.' rows='3' style='width:95%'></textarea></p>" +
        "<p id='mft-send-out' class='kpi-l'></p></div>" +
        "<div class='card'><h3>Off-ramp to M-Pesa (Daraja)</h3>" +
        "<p class='kpi-l'>Easy user off-ramp flow for CommCoin/MFT. Requires operator config: <code>MAFUTANI_MFT_KES_RATE</code> and Daraja credentials. Conversion is operator-configured reference metadata — <b>not a market price/guarantee</b>. Daraja acceptance is <b>not settlement</b>; callbacks/reconciliation and KYC/AML/sanctions/tax compliance are operator responsibilities.</p>" +
        "<p class='kpi-l'>Rate: <b>" + esc(off.rate_kes_per_mft||"0") + " KES / MFT</b> · enabled " + esc(String(!!off.enabled)) + " · Daraja ready " + esc(String(!!off.daraja_b2c_ready)) + (off.treasury_mft_address ? " · treasury <code>"+esc(off.treasury_mft_address)+"</code>" : "") + "</p>" +
        (offDisabled ? "<p class='warn'>Off-ramp not configured by operator. Set <code>MAFUTANI_MFT_KES_RATE</code> and Daraja env vars.</p>" : "") +
        "<div class='row' style='gap:8px;flex-wrap:wrap;align-items:center'><input id='mpesa-phone' placeholder='2547XXXXXXXX' style='width:170px'> <input id='mpesa-amt' type='number' min='0' step='any' placeholder='Amount MFT' style='width:140px'> <button id='mpesa-send'" + (offDisabled?" disabled":"") + ">Request M-Pesa Off-ramp</button></div>" +
        "<p id='mpesa-out' class='kpi-l'></p>" +
        "<h4>My Requests</h4><table><thead><tr><th>ID</th><th>MFT</th><th>KES</th><th>Phone</th><th>Status</th></tr></thead><tbody>" + reqRows + "</tbody></table></div>" +
        "<div class='card'><h3>Recent Blocks</h3><table><thead><tr><th>H</th><th>Hash</th><th>Epoch</th><th>Txs</th><th>Bits</th></tr></thead><tbody>" + rows + "</tbody></table></div>";
      var cw = document.getElementById("mft-create-wallet");
      if (cw) cw.onclick = function () {
        cw.disabled = true;
        api("POST", "/api/chain/wallet", {height:10}).then(function(){ pageChain(); }).catch(function(e){ alert(e.message); cw.disabled=false; });
      };
      var mb = document.getElementById("mft-mine");
      if (mb) mb.onclick = function () {
        var out = document.getElementById("mft-mine-out"); mb.disabled = true; out.textContent = "mining…";
        api("POST", "/api/chain/mine", {rounds: parseInt(document.getElementById("mft-rounds").value||"200000",10)})
          .then(function(r){ out.textContent = JSON.stringify(r); if(r.ok) pageChain(); else mb.disabled=false; })
          .catch(function(e){ out.textContent = e.message; mb.disabled=false; });
      };
      var sb = document.getElementById("mft-send");
      if (sb) sb.onclick = function () {
        var out = document.getElementById("mft-send-out");
        var to = document.getElementById("mft-to").value.trim();
        var amtRaw = document.getElementById("mft-amt").value;
        var memo = (document.getElementById("mft-memo").value || "");
        var recRaw = (document.getElementById("mft-record").value || "").trim();
        var record = null;
        if (!to) { out.textContent = "Recipient address required."; return; }
        if (!amtRaw) { out.textContent = "Amount required."; return; }
        if (recRaw) {
          try { record = JSON.parse(recRaw); } catch (e) { out.textContent = "Record must be valid JSON: " + e.message; return; }
        }
        var msg = "Confirm CommCoin/MFT transfer?\n\nTo: " + to + "\nAmount (MFT): " + amtRaw +
          "\n\nEXPERIMENTAL/UNAUDITED. Transfers may be irreversible; total loss possible. " +
          "No guaranteed security/consensus/value/liquidity/compliance. " +
          "Not hardened/certified for all industries or disciplines. " +
          "Memo/record anchors are NOT legal title, NOT a land registry, NOT proof of ownership. " +
          "Current token expiry/UTXO semantics may be unsuitable for durable land/title. " +
          "Stateful PQC wallet: never reuse/restore stale backups/state.\n\nContinue?";
        if (!window.confirm(msg)) return;
        sb.disabled = true; out.textContent = "signing/mining…";
        var payload = {to: to, amount_mft: amtRaw, memo: memo, confirm: true};
        if (record) payload.record = record;
        api("POST", "/api/chain/send", payload)
          .then(function(r){ out.textContent = JSON.stringify(r); if(r.mined) pageChain(); else sb.disabled=false; })
          .catch(function(e){ out.textContent = e.message; sb.disabled=false; });
      };
      var mp = document.getElementById("mpesa-send");
      if (mp) mp.onclick = function(){
        var out = document.getElementById("mpesa-out");
        var phone = document.getElementById("mpesa-phone").value.trim();
        var amt = document.getElementById("mpesa-amt").value;
        var rate = parseFloat(off.rate_kes_per_mft||"0");
        var est = rate && amt ? (" (~KES " + Math.floor(parseFloat(amt)*rate) + " at operator-configured rate; not a market price/guarantee)") : "";
        if (!phone || !amt) { out.textContent = "Phone and MFT amount required."; return; }
        if (!window.confirm("Create M-Pesa off-ramp request for " + amt + " MFT to " + phone + est + "? This requires explicit confirmation and is subject to operator config, Daraja availability, reconciliation, and compliance. Continue?")) return;
        mp.disabled = true; out.textContent = "Submitting request…";
        api("POST", "/api/offramp/mpesa", {phone: phone, amount_mft: amt, confirm: true})
          .then(function(r){ out.textContent = "Request #"+r.id+" created: "+r.status+" (KES "+r.amount_kes+"). "+(r.instructions||"Operator will verify/process per configured controls."); pageChain(); })
          .catch(function(e){ out.textContent = e.message; mp.disabled=false; });
      };
    }).catch(function (e) {
      if (/not configured|unreachable|503/i.test(e.message)) {
        view().innerHTML = "<h2>CommCoin / MFT</h2>" +
          "<div class='card'><h3>Chain service not connected</h3>" +
          "<p>The Mafutani chain (PQC signatures, SHAKE256 PoW, 182-day epochs, M-Pesa off-ramp) runs in the Python service in this repository. This Netlify deployment proxies it; it does not keep a second ledger.</p>" +
          "<p class='kpi-l'>Set <code>CHAIN_API_URL</code> to the public HTTPS origin of the Python service and redeploy. Add <code>CHAIN_API_TOKEN</code> when the service requires a shared token.</p>" +
          "<ol class='kpi-l' style='line-height:1.7'>" +
          "<li>Deploy <code>app.py</code> with the repository Dockerfile to a long-lived host (Render, Railway, Fly.io, or a VPS).</li>" +
          "<li>Persist <code>chain/mft.db</code> and wallet state on a volume; never commit them.</li>" +
          "<li>Set <code>CHAIN_API_URL</code> in Netlify and redeploy.</li>" +
          "</ol>" +
          "<p class='error'>" + esc(e.message) + "</p>" +
          "<button type='button' onclick='location.reload()'>Retry</button></div>";
        return;
      }
      view().innerHTML = "<h2>Mafutani Chain</h2><p class='error'>" + esc(e.message) + "</p><p class='kpi-l'>Ensure you are logged in for wallet/mining/off-ramp actions.</p>";
    });
  }

  function pageWallet() {
    hideLogin();
    view().innerHTML = "<h2>Wallet</h2>" +
      "<p class='kpi-l dim'>Read-only. Connects to an injected browser wallet " +
      "to read balances. This app never requests a seed phrase or private key, " +
      "and cannot sign or send anything.</p>" +
      "<div class='row' style='margin:.6em 0'>" +
      "  <button id='wallet-connect' type='button'>Connect MetaMask</button>" +
      "  <button id='wallet-disconnect' type='button' style='display:none'>Disconnect</button>" +
      "</div>" +
      "<div id='wallet-status' class='wallet-status'></div>" +
      "<div id='wallet-panel' style='display:none'>" +
      "  <div class='card'>" +
      "    <h4>Connected account</h4>" +
      "    <table class='kv'>" +
      "      <tr><td>Address</td><td><span id='wallet-address'>-</span> " +
      "        <a id='wallet-explorer' href='#' target='_blank' rel='noopener noreferrer' " +
      "           style='display:none'>view on explorer</a></td></tr>" +
      "      <tr><td>Network</td><td><span id='wallet-chain'>-</span></td></tr>" +
      "      <tr><td>USDT balance</td><td id='wallet-usdt'>-</td></tr>" +
      "      <tr><td>Native balance</td><td id='wallet-native'>-</td></tr>" +
      "    </table>" +
      "    <div class='row' style='margin-top:.8em'>" +
      "      <label class='dim'>Network</label>" +
      "      <select id='wallet-chain-select'></select>" +
      "      <button id='wallet-switch-chain' type='button'>Switch</button>" +
      "      <button id='wallet-add-chain' type='button' style='display:none'>Add to MetaMask</button>" +
      "    </div>" +
      "    <p class='kpi-l dim' style='margin-top:.8em'>" +
      "      Balances are read with <code>eth_call</code> through your own wallet. " +
      "      Decimals are read from the contract, not assumed — they are 6 on " +
      "      Ethereum but 18 on BNB Chain. If the contract does not identify " +
      "      itself as USDT, no balance is shown." +
      "    </p>" +
      "  </div>" +
      "</div>";
    if (!window.MafutaniWallet) {
      view().innerHTML += "<p class='wallet-status wallet-status-warn'>" +
        "Wallet module failed to load (web/wallet.js). Everything else works.</p>";
      return;
    }
    document.getElementById("wallet-connect").onclick = window.MafutaniWallet.onConnect;
    document.getElementById("wallet-disconnect").onclick = window.MafutaniWallet.onDisconnect;
    document.getElementById("wallet-switch-chain").onclick = window.MafutaniWallet.onSwitchChain;
    document.getElementById("wallet-add-chain").onclick = window.MafutaniWallet.onAddChain;
    window.MafutaniWallet.render();
  }

  // ---- Router ---------------------------------------------------------------
  var routes = {
    "/login": pageLogin, "/dashboard": pageDashboard, "/screener": pageScreener,
    "/stream": pageStream,
    "/chart": pageChart,
    "/scalp-lab": pageScalpLab, "/scalp-live": pageScalpLive, "/backtests": pageBacktests,
    "/portfolio": pagePortfolio, "/journal": pageJournal, "/news": pageNews,
    "/arbitrage": pageArbitrage, "/cot": pageCot,
    
    "/heatmap": pageHeatmap, "/analysis": pageAnalysis, "/anomalies": pageAnomalies,
    "/markets": pageMarkets, "/security": pageSecurity, "/wallet": pageWallet,
    "/chain": pageChain, "/desktop": pageDesktop, "/policies": pagePolicies,
    "/investor": pageInvestor,
    "/admin": pageAdmin
  };
  function router() {
    stopSSE();
    stopPageTimers();
    document.querySelectorAll("#nav a").forEach(function (a) {
      a.classList.toggle("active", a.getAttribute("href") === location.hash);
    });
    var h = location.hash.replace(/^#/, "") || "/dashboard";
    if (h.indexOf("/chart/") === 0) { pageChart(decodeURIComponent(h.slice(7))); return; }
    if (h.indexOf("/analysis/") === 0) { pageAnalysis(decodeURIComponent(h.slice(10))); return; }
    // Deep link into the ticket: #/scalp-live/BTCUSD/buy?qty=0.003
    if (h.indexOf("/scalp-live/") === 0) {
      var rest = h.slice("/scalp-live/".length);
      var qIdx = rest.indexOf("?");
      var qty = null;
      if (qIdx >= 0) {
        var qs = rest.slice(qIdx + 1);
        rest = rest.slice(0, qIdx);
        var m = /[?&]qty=([^&]*)/.exec(qs);
        if (m) qty = decodeURIComponent(m[1]);
      }
      var parts = rest.split("/");
      pageScalpLive(decodeURIComponent(parts[0] || ""),
                    (parts[1] || "").toLowerCase(), qty);
      return;
    }
    if (h === "/login") { pageLogin(); return; }
    // Require session for app pages: probe entitlements lazily.
    (state.me ? Promise.resolve(state.me) : refreshMe()).then(function (me) {
      if (!me) {
        // Remember where the operator was headed so login can return
        // them to it instead of dumping them on the dashboard.
        try { sessionStorage.setItem("mafutani_intended", location.hash || "#/dashboard"); } catch (e) {}
        location.hash = "#/login"; pageLogin(); return;
      }
      // Own-property lookup only: hash-derived keys must never fall
      // through to inherited Function properties (e.g. "constructor").
      var page = Object.prototype.hasOwnProperty.call(routes, h) ? routes[h] : null;
      (page || pageDashboard)();
    });
  }

  function bindAuth() {
    var form = document.getElementById("login-form");
    var codeRow = document.getElementById("login-2fa-row");
    var codeInput = document.getElementById("login-code");
    // Remember the last address so returning operators type only a password.
    try {
      var savedEmail = localStorage.getItem("mafutani_email");
      var emailInput = document.getElementById("login-email");
      if (savedEmail && emailInput && !emailInput.value) emailInput.value = savedEmail;
    } catch (e) { /* storage may be disabled */ }
    function show2fa(on) {
      if (!codeRow) return;
      codeRow.hidden = !on;
      if (on && codeInput) { codeInput.focus(); }
    }
    function hide2faError() {
      var err = document.getElementById("login-error");
      if (err && /two-factor/i.test(err.textContent || "")) err.textContent = "";
    }
    function is2faChallenge(e) {
      return !!(e && e.data && e.data.twofa_required) ||
             (e && /two-factor/i.test(e.message || ""));
    }
    if (codeInput) codeInput.addEventListener("input", hide2faError);
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var email = document.getElementById("login-email").value;
      var password = document.getElementById("login-password").value;
      var code = codeInput ? codeInput.value.trim() : "";
      var err = document.getElementById("login-error");
      err.textContent = "";
      err.classList.remove("visible");
      var btn = document.getElementById("login-btn");
      var body = { email: email, password: password };
      if (code) body.code = code;
      if (btn) { btn.disabled = true; btn.classList.add("btn-loading"); }
      api("POST", "/api/auth/login", body)
        .then(function (r) {
          if (r.csrf_token || r.csrf) csrfToken = r.csrf_token || r.csrf;
          if (r.session_token) { try { localStorage.setItem("mafutani_session", r.session_token); } catch (e) {} }
          try { localStorage.setItem("mafutani_email", email); } catch (e) {}
          show2fa(false);
          if (codeInput) codeInput.value = "";
          return refreshMe();
        })
        .then(function (me) {
          if (!me) { 
            err.textContent = "Login succeeded but session check failed. Please try again.";
            err.classList.add("visible");
            return; 
          }
          toast("Welcome back, " + displayName(me) + "!", "success");
          var intended = null;
          try { intended = sessionStorage.getItem("mafutani_intended"); } catch (e) {}
          try { sessionStorage.removeItem("mafutani_intended"); } catch (e) {}
          location.hash = (intended && intended.indexOf("#/") === 0 && intended !== "#/login")
            ? intended : "#/dashboard";
          router();
        })
        .catch(function (e) {
          console.error("Login error:", e);
          err.textContent = e.message;
          err.classList.add("visible");
          // password was right, second factor missing -> reveal the field
          if (is2faChallenge(e)) show2fa(true);
        })
        .finally(function () {
          if (btn) { btn.disabled = false; btn.classList.remove("btn-loading"); }
        });
    });
    document.getElementById("signup-btn").onclick = function () {
      var email = document.getElementById("login-email").value;
      var password = document.getElementById("login-password").value;
      // Referral: every tier can invite; the inviter earns an
      // operator-configured MFT commission. Optional at signup.
      var referral = (document.getElementById("login-referral") || {}).value || "";
      var err = document.getElementById("login-error");
      err.textContent = "";
      err.classList.remove("visible");
      var btn = document.getElementById("signup-btn");
      if (btn) { btn.disabled = true; btn.classList.add("btn-loading"); }
      api("POST", "/api/auth/signup", { email: email, password: password, referral: referral })
        .then(function (r) {
          if (r.csrf_token || r.csrf) csrfToken = r.csrf_token || r.csrf;
          if (r.session_token) { try { localStorage.setItem("mafutani_session", r.session_token); } catch (e) {} }
          return refreshMe();
        })
        .then(function (me) {
          if (!me) { 
            err.textContent = "Signup succeeded but session check failed. Please try again.";
            err.classList.add("visible");
            return; 
          }
          toast("Welcome, " + displayName(me) + "!", "success");
          location.hash = "#/dashboard"; router();
        })
        .catch(function (e) {
          console.error("Signup error:", e);
          err.textContent = e.message;
          err.classList.add("visible");
        })
        .finally(function () {
          if (btn) { btn.disabled = false; btn.classList.remove("btn-loading"); }
        });
    };
    document.getElementById("logout-btn").onclick = function () {
      try { localStorage.removeItem("mafutani_session"); } catch (e) {}
      api("POST", "/api/auth/logout", {}).catch(function () {})
        .then(function () { state.me = null; csrfToken = null; location.hash = "#/login"; router(); });
    };
  }

  function tickClock() {
    var el = document.getElementById("sb-clock");
    if (el) el.textContent = new Date().toISOString().slice(11, 19) + "Z";
  }
  function fetchStatus() {
    api("GET", "/api/status").then(function (s) {
      var r = document.querySelector("#statusbar .sb-right");
      if (r) r.innerHTML = "v" + esc(s.version || "?") + " · up " + esc(s.uptime_s || 0) +
        "s · <kbd>`</kbd> terminal · <kbd>Ctrl+K</kbd> palette · <kbd>Alt+1..9</kbd> nav";
    }).catch(function () { /* statusbar stays static offline */ });
    // Reflect the account's live trading status in the statusbar.
    // PAPER is the default and always safe; LIVE means the tier and
    // env both allow it. The mode never claims more than the API says.
    api("GET", "/api/portfolio").then(function (p) {
      var mode = document.getElementById("sb-mode");
      var tier = document.getElementById("sb-tier");
      if (mode) mode.textContent = p.paper_enabled === false
        ? (p.live_trading_enabled ? "LIVE" : "LIVE ONLY — OFFLINE")
        : (p.live_trading_enabled ? "LIVE" : "PAPER");
      if (tier) tier.textContent = p.tier ? ("TIER " + p.tier.toUpperCase()) : "";
      // Separate element: this used to share the id "sb-tier" with the
      // span above, and getElementById only ever returned the first one,
      // so the footer read "TIER —" no matter what the account was.
      var tierLabel = document.getElementById("sb-tier-label");
      if (tierLabel) tierLabel.textContent = p.tier ? p.tier.toUpperCase() : "—";
    }).catch(function () { /* stays PAPER if unauthorized */ });
  }

  // Disclaimer is a permanent legal notice by default; operators who have
  // acknowledged it can dismiss it for this browser.
  try {
    var disc = document.getElementById("disclaimer");
    var discBtn = document.getElementById("disc-close");
    if (disc && localStorage.getItem("mafutani_disclaimer") === "dismissed") {
      disc.classList.add("dismissed");
    }
    if (discBtn && disc) {
      discBtn.onclick = function () {
        disc.classList.add("dismissed");
        try { localStorage.setItem("mafutani_disclaimer", "dismissed"); } catch (e) {}
      };
    }
  } catch (e) { /* storage optional */ }

  window.addEventListener("error", function (e) {
    ux("js_error", { message: e.message || "", source: e.filename || "", line: e.lineno || 0, col: e.colno || 0 });
  });
  window.addEventListener("unhandledrejection", function (e) {
    var r = e.reason;
    ux("promise_rejection", { message: (r && r.message) ? r.message : String(r || "") });
  });

  window.addEventListener("hashchange", router);
  try { bindAuth(); } catch (e) { console.error("bindAuth failed:", e); }
  if (!location.hash) location.hash = "#/dashboard";
  try {
    if (window.OpenTerminal) {
      window.OpenTerminal.init(function () { return csrfToken; });
    }
    if (window.CommandPalette) {
      window.CommandPalette.init(function () { return csrfToken; });
      var pb = document.getElementById("palette-btn");
      if (pb) pb.onclick = function () { window.CommandPalette.toggle(); };
    }
    // Browser micro-block miner: any device (phone/tablet/desktop) can
    // probe PiNet cluster shares; tap the PIZERO status chip to toggle.
    if (window.MafutaniMiner && window.Shake256) {
      try {
        window.MafutaniMiner.init(function () { return csrfToken; });
        var minerChip = document.getElementById("sb-miner");
        if (minerChip) {
          minerChip.style.cursor = "pointer";
          minerChip.title = "Tap to toggle browser micro-block mining";
          minerChip.onclick = function () {
            var st = window.MafutaniMiner.status();
            if (st.running) window.MafutaniMiner.stop();
            else window.MafutaniMiner.start();
          };
        }
      } catch (e) { /* miner optional */ }
    }
    var navToggle = document.getElementById("nav-toggle");
    var navEl = document.getElementById("nav");
    if (navToggle && navEl) {
      navToggle.onclick = function () {
        var open = navEl.classList.toggle("open");
        navToggle.setAttribute("aria-expanded", open ? "true" : "false");
      };
      navEl.querySelectorAll("a").forEach(function (a) {
        a.addEventListener("click", function () {
          navEl.classList.remove("open");
          navToggle.setAttribute("aria-expanded", "false");
        });
      });
      window.addEventListener("resize", function () {
        if (window.innerWidth > 900) {
          navEl.classList.remove("open");
          navToggle.setAttribute("aria-expanded", "false");
        }
      });
    }
    var more = document.getElementById("nav-more");
    if (more) {
      // Close after choosing a destination, and on any outside click.
      more.querySelectorAll("a").forEach(function (a) {
        a.addEventListener("click", function () { more.removeAttribute("open"); });
      });
      document.addEventListener("click", function (e) {
        if (!more.contains(e.target)) more.removeAttribute("open");
      });
    }
  } catch (e) { /* terminal/palette are decorative; never break boot */ }
  tickClock();
  setInterval(tickClock, 1000);
  fetchStatus();
  setInterval(fetchStatus, 60000);
  refreshMe().then(router);
})();
