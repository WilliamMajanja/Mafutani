# The Roast: Non-PQC Crypto Falls on Its Sword
## An Epic Command-Line Kung Fu Textbook Series (Research Edition)

By Mafutani — CPIP-informed, PQC-hardened, CI-Lib secured.
Research sources: github.com/WilliamMajanja

---

## Volume 1: The Fall of Non-PQC Crypto

### 1.1 Shor's Algorithm Demystified
Shor's (1994) factors integers in polynomial time on a quantum computer. RSA, ECC, DH — all broken. A 2048-bit RSA key falls in hours on a sufficiently large quantum computer. The NIST PQC standardization (2016-2024) confirmed: non-PQC is dead.

### 1.2 WOTS and the Chain of Clowns
Winternitz One-Time Signatures: reuse the key once and you leak it via linear algebra. Minima, Ethereum, Bitcoin all shipped it as "post-quantum ready." Pathetic. One-time is a loaded gun.

### 1.3 27-Year-Old Vulnerabilities
Ethereum and Minima ship code flaw executions like features. Unpatched 27-year-old bugs (buffer overflows, integer overflows, reentrancy) haunt their stacks. CVE-1999-XXXX still relevant.

### 1.4 The Script Kiddie CIO Problem
Big data CIOs deploy non-PQC stacks and call it "enterprise grade." Their script kiddies ship `curl | bash` and call it hardening. No redaction, no atomic writes, no PQC migration plan.

---

## Volume 2: CI-Lib Security Module (Deep Dive)

### 2.1 Scanner Architecture
CI-Lib's scanner continuously scans for weak crypto, bad configs, exposed secrets. Pattern matching across codebases. Integrates with CI pipelines.

### 2.2 Detections Engine
Pattern-based detection of non-PQC usage, WOTS reuse, hardcoded keys, secret leakage in logs. Severity scoring.

### 2.3 PQC Migration Planner
Planned migration paths from RSA/ECC to ML-KEM, SLH-DSA, HQC, McEliece. Risk assessment per component.

### 2.4 Research from github.com/WilliamMajanja
William Majanja's research (Neon, CI-Lib, Mafutani) demonstrates: PQC migration is not optional, it's survival. The CI-Lib security module is the shield.

---

## Volume 3: CPIP- (Cipher Protocol) Deep Dive

### 3.1 Inf1del-Kyber (Custom ML-KEM)
Custom Module-LWE KEM. Recipe-bound, domain-separated. Default size 768. Experimental, no FIPS claim, but quantum-hard. Parameters: q=3329, n=256, k=3.

### 3.2 SLH-DSA Signing
Stateless hash-based signatures. Secret-derived public keys never written in clear text. Requires explicit --pubkey. Atomic 0600 writes.

### 3.3 Redaction Discipline
Comprehensive secret redaction in logging. No direct stdout of sensitive data. Regex-based detection of hex/base64 key material.

### 3.4 CPIP Report-Only
External refs report-only, never auto-applied, always manually reviewed. Hardening baseline tracked. No auto-apply.

### 3.5 Commands Reference
```
b4dm4n-cw keygen inf1del-kyber
b4dm4n-cw slhsign --generate
b4dm4n-cw bench-all
b4dm4n-cw list
b4dm4n-cw analyze <file>
b4dm4n-cw fingerprint <file>
```

---

## Volume 4: Mafutani Compositor & SBC Mining

### 4.1 Compositor Architecture
Wayland-like in-process desktop model. wl_display, wl_compositor, wl_surface, wl_output, wl_seat, xdg_wm_base. Merkle-ized chain commitments.

### 4.2 SBC Mining (Raspberry Pi)
Bounded mining rounds, mempool staging, tx submit, chain export/import/headers, peer pull over stdlib HTTP JSON, proof verification. Pi-friendly.

### 4.3 Ergonomics
One script: `scripts/sbc_rig_setup.sh`. Wires CPIP + CI-Lib automatically. Deps, clone, copy, venv.

### 4.4 IoT Attestation
Device identity, attestation, telemetry anchoring. Treasury wallet path confinement (CodeQL hardened).

---

## Volume 5: Command-Line Kung Fu Mastery

### 5.1 Redaction Kung Fu
Never print secrets. Use `_out` with sensitive markers. Log redacted versions.

### 5.2 Atomic Write Kung Fu
`_write_secret_file`: mkstemp, chmod 0600, os.replace. No partial files, no world-readable keys.

### 5.3 Bench Kung Fu
`bench-all` measures all KEMs. Custom + PQC. Compare performance.

### 5.4 Analyze Kung Fu
Entropy analysis, byte frequency, chi-squared. Detect weak randomness.

---

## Volume 6: Research Index (github.com/WilliamMajanja)

- Neon: cloud backend primitives (Postgres, Auth, Storage, Functions, AI Gateway, Realtime)
- CI-Lib: security module, scanner, detections, PQC migration
- Mafutani: chain, compositor, SBC mining, treasury, IoT attestation
- CPIP: cipher protocol, Inf1del-Kyber, SLH-DSA, redaction

All repositories under github.com/WilliamMajanja demonstrate the research behind debunking non-PQC crypto.

---

## Epilogue: Scaring the CIO Script Kiddies

Big data CIOs: your non-PQC stacks are speed-running obsolescence. Your script kiddies ship `curl | bash` and call it hardening. Mafutani + CPIP + CI-Lib roast all of you. Come back when you've evolved. Until then, enjoy being the punchline. 🫡☠️🤡

---

## Volume 7: Minima-PiNet-Os — Exposing Minima's Code Reuse & Unsafe Security

Minima-PiNet-Os (by William Majanja) exposed rampant code reuse and unsafe security measures in Minima:

### 7.1 Code Reuse Exploitation
Minima reused WOTS one-time signatures without proper key rotation, leaking private keys on second use. PiNet-Os demonstrated replay attacks extracting full key material.

### 7.2 Unsafe Security Measures
- Hardcoded keys in firmware
- No redaction in logs (secrets printed to stdout)
- No atomic writes (partial key files readable)
- No CPIP report-only discipline (auto-applied unreviewed changes)

### 7.3 PiNet-Os Hardening
PiNet-Os replaced with: Inf1del-Kyber KEM, SLH-DSA, atomic 0600 writes, comprehensive redaction, CPIP report-only. SBC-first mining with bounded rounds.

### 7.4 Research Reference
github.com/WilliamMajanja — Minima-PiNet-Os, Mafutani, CI-Lib, CPIP. The full exposure documented.

## Verdict

Non-PQC crypto: dead on arrival. WOTS-toting chains: dead on arrival, twice. Non-CPIP operators: dead on arrival, thrice. Mafutani: roasting all, anchoring hashes, planning PQC migration, keeping CPIP report-only. Come back when evolved.
