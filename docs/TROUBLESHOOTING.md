# Troubleshooting (Operators)

Concrete symptoms → cause → fix. Start with the deployment that is
misbehaving: hosted (mafutani.org), Pi (`mafutani-pi5`), or pinet-alpha.

## Login loops / "please log in" on every page

- **Sessions are per-deployment**: a login on the Pi does not exist on
  mafutani.org (different user tables). Log in on the surface you use.
- **Session expired**: the cookie is `HttpOnly; SameSite=Lax` on HTTP and
  `SameSite=None; Secure` on HTTPS (tailnet/Netlify). If you see a login
  loop right after a successful login, the browser is not sending the
  cookie: check that you stay on the SAME host (not switching between
  mafutani.org and www.mafutani.org), and that third-party cookies are
  not blocking it.
- **Expired mid-use**: the SPA drops to login on any 401. Log in again;
  it returns you to the page you intended (chart, portfolio, …).
- The local dev account system (`@local` emails) is **off by default**
  (MAFUTANI_ALLOW_DEV_ACCOUNTS=1 + MAFUTANI_DEV_ACCOUNT_PASSWORD). There
  are no built-in credentials.

## Stale UI / "the fix isn't showing up"

- All HTML/JS/CSS is served `Cache-Control: no-cache, must-revalidate`
  (Netlify `netlify.toml` + Python `_serve_static`). Hard-refresh once
  (`Ctrl+Shift+R`) to clear an old bundle; after that every navigation
  revalidates automatically.
- If a JS change is invisible on the Pi, sync it:
  `rsync … administrator@mafutani-pi5:/home/administrator/mafutani/`
  then `sudo systemctl restart mafutani-edge`.

## STREAM DEGRADED / CONNECTING

- The client probes `/api/stream/status`, then tries WS → SSE → polling.
- `CONNECTING` at page load is normal. `DEGRADED` means no WS/SSE path
  is reachable; the tape falls back to `/api/quotes` polling and retries
  the upgrade every 5 s.
- On hosted, the stream comes from `MAFUTANI_STREAM_URL` (the edge's
  tailnet HTTPS URL). If the edge is offline, the stream is honestly
  unavailable, not simulated.

## Slow tick flow / huge latency numbers

- Fixed root cause: the source used to batch 256 ticks before returning
  (~18 s at 14 t/s). `BATCH_WINDOW_S = 0.1` now bounds the read cycle.
- The status bar prefers server-measured latency; client-side fallback
  is corrected for browser↔node clock skew. Enable NTP on nodes:
  `sudo timedatectl set-ntp true`.

## Empty chart / "no 1m bars for SYMBOL"

- The chart reads the real tiered long memory (`/api/history`) only. A
  symbol with no live feed cannot produce bars; the picker lists only
  instruments with real data.
- If `#/chart` opens on an old choice with no feed, it now falls back
  to the picker automatically.

## "not found: GET /api/universe", "/api/bases", admin settings

- These live in the Python app (api/routes.py). Netlify proxies them to
  CHAIN_API_URL. A 404 means the running code predates the endpoint;
  sync and restart the node.

## 429 Too Many Requests

- Reads: 600/min/IP anonymous, 10× tier cap for authenticated users.
- Mutations/auth: 60/min. Stream handshakes (WS/SSE) are exempt.
- If a script or scanner hits these, it is the caller, not the app;
  per-user buckets are bounded by a 4× per-IP backstop.

## Node offline (Pi unreachable)

- Address the Pi by tailnet identity (`administrator@mafutani-pi5`),
  never a LAN address (the subnet changed twice on 2026-11-29).
- `tailscale status` should show the node; tailscaled reconnects
  automatically once networking is back.
- One `tailscale up` at a time: each re-run invalidates the previous
  auth URL.
- All three units are enabled for boot with `Restart=on-failure`: the
  app is unavailable until the node is online again, then self-heals.

## Hailo driver missing after kernel update

Rebuild DKMS: `/usr/src/hailo1x_pci-5.1.1` must contain `dkms.conf`
(symlink to `/usr/src/hailort-pcie-driver` works), then
`sudo dkms install hailo1x_pci/5.1.1` and reload. See
`scripts/pi_desktop.sh` for the full recipe.

## sddm / desktop

- Auto-login: `/etc/sddm.conf.d/autologin.conf` (User, Session).
- Default session (X11): `/etc/sddm.conf.d/zz-plasma-default.conf`
  with `[General] Session=plasmax11`. Disable lightdm for sddm to win.
- rpi-connect is a **user** service: `systemctl --user status
  rpi-connect` (v2.15.0, signed in; linger enabled).
