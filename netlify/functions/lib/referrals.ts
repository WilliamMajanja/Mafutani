/**
 * Referral & MFT-commission support for the Netlify/Neon port.
 *
 * Every tier can invite; the inviter earns an operator-configured MFT
 * commission when the invited user signs up. Mirrors core/referrals.py:
 * ledger entries (pending -> paid), one commission per referee,
 * self-referral refused, codes are per-user random strings. Settlement
 * is admin bookkeeping — the MFT transfer itself follows the ordinary
 * wallet path, which is deferred to the Python backend like the rest of
 * the chain surface.
 */

import { db } from "./db";
import crypto from "node:crypto";

export function commissionMft(): number {
  const raw = process.env.MAFUTANI_REFERRAL_COMMISSION_MFT || "10";
  const v = parseFloat(raw);
  return isFinite(v) && v > 0 ? v : 10;
}

export async function codeFor(userId: number): Promise<string> {
  const rows: any = await db()`SELECT code FROM referrals WHERE user_id = ${userId}`;
  if (rows.length) return String(rows[0].code);
  while (true) {
    const code = "MFT-" + crypto.randomBytes(4).toString("hex").toUpperCase();
    const existing: any = await db()`SELECT 1 FROM referrals WHERE code = ${code}`;
    if (!existing.length) {
      await db()`INSERT INTO referrals (code, user_id, created_ts, uses) VALUES (${code}, ${userId}, ${Math.floor(Date.now() / 1000)}, 0)`;
      return code;
    }
  }
}

export async function recordSignup(referralCode: string, refereeUserId: number): Promise<{ ok: boolean; why: string }> {
  const code = String(referralCode || "").trim().toUpperCase();
  if (!code || !refereeUserId) return { ok: false, why: "no referral" };
  const rows: any = await db()`SELECT user_id FROM referrals WHERE code = ${code}`;
  if (!rows.length) return { ok: false, why: "unknown referral code" };
  const referrer = Number(rows[0].user_id);
  if (referrer === Number(refereeUserId)) return { ok: false, why: "cannot refer yourself" };
  try {
    await db()`INSERT INTO referral_commissions (referrer_id, referee_user_id, code, commission_mft, status, created_ts, note) VALUES (${referrer}, ${refereeUserId}, ${code}, ${commissionMft()}, 'pending', ${Math.floor(Date.now() / 1000)}, '')`;
    await db()`UPDATE referrals SET uses = uses + 1 WHERE code = ${code}`;
  } catch (e: any) {
    // Unique(referee_user_id) violation = already counted.
    return { ok: false, why: "referee already counted" };
  }
  return { ok: true, why: "commission recorded" };
}

export async function referralInfo(userId: number) {
  const code = await codeFor(userId);
  const rows: any = await db()`SELECT * FROM referral_commissions WHERE referrer_id = ${userId} ORDER BY id DESC LIMIT 100`;
  const entries = rows.map((r: any) => ({ ...r }));
  const pending = entries.filter((e: any) => e.status === "pending")
    .reduce((s: number, e: any) => s + Number(e.commission_mft), 0);
  const paid = entries.filter((e: any) => e.status === "paid")
    .reduce((s: number, e: any) => s + Number(e.commission_mft), 0);
  return {
    code,
    commission_mft: commissionMft(),
    pending_mft: Math.round(pending * 10000) / 10000,
    paid_mft: Math.round(paid * 10000) / 10000,
    entries,
    note: "Referral commissions are operator bookkeeping, not an automatic mint and not a value guarantee. Settlement follows the existing wallet/send controls.",
  };
}
