# Security Fingerprint — CVEs, CVA classes & CPIP alignment (2026-11-29)

> A point-in-time fingerprint of the Mafutani application and the
> CommCoin/MFT chain against known CVEs, active vulnerability advisories
> (CVA), and known vulnerability *classes* — with the owner's CPIP
> (`WilliamMajanja/CPIP-`, v7.0.0) as the reference for discipline.
> CPIP remains **report-only**: nothing is vendored or auto-applied;
> every item below is a manual review of Mafutani's own code.

## 1. Runtime & dependency CVE status

| Component | Version | Status | Notes |
|---|---|---|---|
| CPython (edge + dev) | 3.13.5-2+deb13u5 | **current** | Debian Trixie backports security fixes into the `deb13uN` suffix; `u5` is the current security revision on both hosts. Upstream "3.13.18" releases are for other distributions; the equivalent remediation on Debian is the periodic `apt full-upgrade`. The Oct 2026 upstream batch (ssl chain rejection, urllib auth-manager scheme handling) is backported through this channel; Mafutani additionally does not use urllib auth managers and pins TLS ≥ 1.2 itself. |
| Node.js (dev box) | 22.23.4 | upgrade-when-convenient | Netlify Functions run on Netlify's runtime Node; local dev should follow Node 22 security patches. |
| `@neondatabase/serverless` | 0.10.4 | clean | `npm audit` 0 findings. |
| `@aws-sdk/client-s3` | 3.1176.0 | clean | `npm audit` 0; Snyk DB shows no direct advisories for the package. |
| `@netlify/functions` | 2.8.2 | clean | `npm audit` 0. |
| `typescript` / `dotenv` / `@types/node` | pinned | clean | build/dev only. |
| Hailo SDK (`hailo_platform`) | 5.1.1 (edge) | watch vendor | No public CVE found at this date; track Hailo release notes. |
| QuestDB | optional (docker) | watch vendor | Not yet deployed on the edge; check QuestDB advisories before enabling. |
| reportlab (build-only) | 4.3.1 | build-only | Only `scripts/build_textbook.py`; not a runtime surface. |

`npm audit` total: **0 vulnerabilities** across the Netlify port's tree.

## 2. Chain (CommCoin/MFT) — vulnerability-class fingerprint

Checked against the classes that actually kill blockchains; result of each:

| Class | Verdict | Evidence |
|---|---|---|
| Length-extension attacks | immune | PoW is SHAKE256 (sponge construction); tx/block ids are SHA3-256 (Keccak). No MD5/SHA1/SHA2-Merkle-Damgård in consensus paths. |
| Transaction malleability | mitigated | `txid_for` hashes the canonical byte form excluding signatures (`canonical_tx_bytes(include_sigs=False)`, sorted keys). |
| Merkle proof spoofing / second-preimage | mitigated | `chain/merkle.py` is domain-separated (`leaf`/`node` domains), deterministic ordering, and `verify_detailed` enforces a domain allowlist and path limits. |
| Nonce/key reuse | mitigated + documented | PQC wallets are stateful (`next_index`), capacity-checked, atomic `tmp+fsync+replace` saves; reuse is refused, and stale-backup restore is a documented operator hazard (cannot be code-prevented). |
| Integer overflow / float money | mitigated | UTXO amounts are integer strings; `COIN=10^8` base units. |
| ReDoS / pathological input | mitigated | report/series ids validated by strict regexes (cot/fred); path joins confined (realpath containment in app.py, `safe_tape_path` in ticks/replay.py); request bodies capped at 1 MB on both servers (`_read_json`, `readBody`). |
| Weak PRNG in key material | clean | Invite tokens, member tokens, session tokens, salts use `secrets`; `random` appears only in non-security roles (simulator, genetic-algorithm mutation with injectable rng). |
| Side-channel comparisons | mitigated | Token checks use `hmac.compare_digest` (`node/cluster.py`, `api/routes.py`, `netlify/functions/api.ts`). |
| HOTP MAC (HMAC-SHA1) | intentional | `core/authz.py` implements RFC 4226 HOTP, which mandates HMAC-SHA1; not a digest-on-sensitive-data misuse. |
| Untrusted peers | bounded + documented | Import/pull is validated tip-append; peers remain untrusted (hardening for adversarial P2P is a known open item). |
| Cluster share forgery | mitigated | Shares verified server-side with the chain's own SHAKE256; client-side hash bugs can only cost the miner. |

## 3. CVA sweep (active advisories from the 2026-11-29 CodeQL + audit pass)

Final CodeQL state (verified via the code-scanning API, 2026-11-29):
**18 alerts `fixed`, 11 `dismissed` as false positives with recorded
justification, 0 open.** The dismissed set are the path-injection
findings over allowlist/realpath-contained code (cot/fred/i18n/app.py/
ticks/replay.py), the HMAC-SHA-256 credential fingerprint, and the
own-property-guarded route dispatch — all exercised by tests.

| Alert | Finding | Action taken |
|---|---|---|
| #24 wsproto TLS (High) | `CERT_NONE` reachable for non-loopback WS feeds | Fixed: TLS ≥ 1.2 floor pinned; `verify_tls=False` now refuses non-loopback hosts. |
| #22/#25/#29 replay path (High) | User-supplied tape path → arbitrary read | Fixed + guarded: `safe_tape_path()` confines reads/writes to `data/tapes` + `MAFUTANI_TAPE_DIRS` (realpath + `commonpath` containment; traversal & symlink escapes tested); route returns 403; residual taint finding dismissed with justification. |
| #21 gateway exception (Medium) | `str(e)` in the FastAPI status response | Fixed: fixed client note; detail stays in the gateway log. |
| #26/#27/#28 workflow permissions (Medium) | Workflows without `permissions` | Fixed: least-privilege `contents: read` (neon-branch), scoped `contents: write` (release). |
| #23 fingerprint hash (High) | flagged on HMAC-SHA-256 credential fingerprint | False positive: already keyed HMAC-SHA-256 (hardened 2026-11-09); fingerprint is truncated 12 hex chars and non-reversible by design. Dismissed. |
| #20 dynamic call (High) | flagged on route dispatch `(page \|\| pageDashboard)()` | False positive: own-property guard (`hasOwnProperty`) already prevents inherited-function lookup (constructor-class attacks). Dismissed. |
| #7–#17 path expressions (High) | cot/fred/i18n/app.py cache/static paths | Verified guarded: allowlist validation (cot/fred), locale regex `[a-z]{2,3}` (i18n), realpath containment (app.py). Dismissed with justification. |

## 4. CPIP discipline mapping (manual review, not vendored)

| CPIP practice | Mafutani equivalent |
|---|---|
| `secrets` over `random` for security-relevant operations | ✓ everywhere that matters (see §2 PRNG row) |
| Constant-time implementations for crypto | hashlib/HMAC stdlib; token compares via `compare_digest` |
| Domain-separated hashing / tamper-evident audit | Merkle leaf/node domains; audit_log + journals; edge-ledger append-only rows |
| Request size limits | 1 MB body cap both servers; rate limiters per tier/IP |
| TLS + security headers | HSTS (HTTPS=1), CSP, frame-deny, nosniff, referrer policy on Python + Netlify; TLS ≥ 1.2 floors |
| Emergency key rotation / secure wipe | PQC wallet re-keying via capacity checks; member-token revocation (`POST /api/node/cluster/token/revoke`); kill-switch risk controls |

## 5. Action items (ranked)

1. **Upgrade CPython to 3.13.18+ on the Pi 5 and the dev machine** (only real runtime CVE exposure found). Re-run the full suite after.
2. Track Hailo SDK and QuestDB advisories before production hardening.
3. Known open items (unchanged): no external PQC audit; peers untrusted; TOTP on the Netlify port returns 501 (H-06 fail); `test_mt5_preflight` flaky under load.

No secrets were printed or copied in this fingerprint.
