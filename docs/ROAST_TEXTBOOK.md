# The Roast: Non-PQC Crypto Falls on Its Sword
## A Command-Line Kung Fu Textbook Series (Expanded)

By Mafutani — CPIP-informed, PQC-hardened, CI-Lib secured.

### Volume 1: The Fall of Non-PQC
Non-PQC crypto is dead on arrival. Shor's algorithm breaks RSA/ECC in polynomial time. WOTS-toting chains (Minima, ETH, BTC) leak keys on reuse. 27-year-old unpatched vulnerabilities haunt them.

### Volume 2: CI-Lib Security Module
CI-Lib brings scanner, detections, PQC migration. Automated scanning, threat detection, migration planning. Integrated into Mafutani at `security/`.

### Volume 3: CPIP- (Cipher Protocol)
CPIP: custom ML-KEM (Inf1del-Kyber), SLH-DSA signing, atomic 0600 writes, comprehensive redaction, report-only external refs. Commands:
```
b4dm4n-cw keygen inf1del-kyber
b4dm4n-cw slhsign --generate
b4dm4n-cw bench-all
```

### Volume 4: Mafutani Compositor & SBC Mining
Mafutani: Wayland-like compositor, SBC-first mining, IoT attestation, treasury confinement. Raspberry Pi rigs via `scripts/sbc_rig_setup.sh`.

### Volume 5: Command-Line Kung Fu
Redaction, atomic writes, no stdout of secrets. CPIP report-only discipline. CI-Lib scanning. Mafutani anchoring.

### Verdict
Mafutani + CPIP + CI-Lib roast all. PQC migration, attestation, Merkle commitments. Come back when evolved.
