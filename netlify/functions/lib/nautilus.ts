/**
 * NautilusTrader live execution client for the Netlify port.
 *
 * The open-source replacement for the MT5 bridge. NautilusTrader cannot run
 * inside a Netlify Function: the supported shape is the same one this
 * repository has always used for external execution engines — an
 * operator-run worker on the edge node (`services/nautilus/server.py`,
 * headless ARM64 microservice on the Pi 5), which Netlify reaches over
 * HTTPS with a shared token.
 *
 * Acceptance is not a fill. The worker reports `status: "accepted"` for
 * orders it received but has not confirmed filled; this client therefore
 * reports `status: "open"` unless the worker returns an explicit filled
 * quantity. Identical invariant to the deprecated MT5 client.
 */

export type LiveOrderInput = {
  symbol?: string;
  side?: string;
  type?: string;
  qty?: number | string;
  price?: number | string | null;
  confirm?: boolean;
  client_order_id?: string;
};

export function nautilusConfigured(): boolean {
  return !!process.env.NAUTILUS_BRIDGE_URL && !!process.env.NAUTILUS_BRIDGE_TOKEN;
}

export function nautilusDisabledReason(): string {
  if (!process.env.NAUTILUS_BRIDGE_URL) return "NAUTILUS_BRIDGE_URL is not configured";
  if (!process.env.NAUTILUS_BRIDGE_TOKEN) return "NAUTILUS_BRIDGE_TOKEN is not configured";
  return "";
}

async function bridge(payload: Record<string, unknown>, timeoutMs = 25_000): Promise<any> {
  const raw = (process.env.NAUTILUS_BRIDGE_URL || "").replace(/\/+$/, "");
  if (!raw) throw liveError(503, "NautilusTrader worker is not configured");
  let base: URL;
  try { base = new URL(raw); } catch { throw liveError(503, "NAUTILUS_BRIDGE_URL is not a valid URL"); }
  const loopback = base.hostname === "127.0.0.1" || base.hostname === "localhost" || base.hostname === "::1";
  if (base.protocol !== "https:" && !loopback) {
    throw liveError(503, "NautilusTrader worker must use HTTPS; refusing to send the bridge token over plaintext");
  }
  const endpoint = base.origin + base.pathname.replace(/\/+$/, "") + "/exec";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res: Response;
  try {
    res = await fetch(endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Mafutani-Token": process.env.NAUTILUS_BRIDGE_TOKEN || "",
      },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
  } catch (e) {
    throw liveError(502, `cannot reach NautilusTrader worker: ${(e as Error).message}`);
  } finally {
    clearTimeout(timer);
  }
  const text = await res.text();
  let body: any = null;
  try { body = text ? JSON.parse(text) : null; } catch { /* handled below */ }
  if (res.status === 401 || res.status === 403) throw liveError(502, "NautilusTrader worker refused the token");
  if (res.status === 504) {
    throw liveError(504, body?.error || "NautilusTrader worker did not confirm the order; it may or may not have executed — reconcile by order id before retrying");
  }
  if (!res.ok) throw liveError(502, body?.error || `NautilusTrader worker HTTP ${res.status}`);
  if (!body || typeof body !== "object") throw liveError(502, "NautilusTrader worker returned an unexpected response");
  return body;
}

export async function submitNautilusOrder(input: LiveOrderInput, tierLiveEnabled: boolean) {
  if (!nautilusConfigured()) throw liveError(503, `live trading unavailable: ${nautilusDisabledReason()}`);
  if (!tierLiveEnabled) throw liveError(403, "this tier does not have live trading enabled");
  if (input.confirm !== true) throw liveError(428, "live orders require confirm:true");

  const symbol = String(input.symbol || "").trim().toUpperCase();
  const side = String(input.side || "").trim().toLowerCase();
  const type = String(input.type || "market").trim().toLowerCase();
  const qty = Number(input.qty);
  if (!symbol) throw liveError(400, "symbol required");
  if (side !== "buy" && side !== "sell") throw liveError(400, "side must be buy or sell");
  if (!isFinite(qty) || qty <= 0) throw liveError(400, "qty must be greater than 0");

  const order: Record<string, unknown> = {
    symbol,
    side,
    qty,
    type,
    client_order_id: input.client_order_id || `mft-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
  };
  if (type === "limit") {
    const price = Number(input.price);
    if (!isFinite(price) || price <= 0) throw liveError(400, "limit orders need a positive price");
    order.price = price;
  }

  const res = await bridge({ op: "submit", order, _timeout: 20 });
  if (!res.ok) throw liveError(502, `NautilusTrader rejected the order: ${res.error || "unspecified"}`);
  const d = res.data || {};
  const filledQty = Number(d.filled_qty || 0);
  return {
    venue: "NAUTILUS",
    venue_order_id: String(d.order_id || d.client_order_id || ""),
    retcode: null,
    status: filledQty > 0 ? "partially_filled" : "open",
    symbol,
    side,
    qty,
    filled_qty: filledQty,
    price: Number(d.price || d.avg_price || input.price || 0),
    comment: d.note || "",
  };
}

export function liveError(status: number, message: string): Error & { status: number } {
  const e = new Error(message) as Error & { status: number };
  e.status = status;
  return e;
}
