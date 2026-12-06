# RFC-0037: CPIP-PQC Profile (Non-FIPS-First)

Status: Draft
Version: 8.1.5

## Abstract
Defines a non-FIPS-first post-quantum cryptographic profile for CPIP,
harnessable by ACPs and MCPs, and by the tankdozer and b4dm4n CLIs.

## Primitives
- KEM: ML-KEM-512/768/1024, Inf1del-Kyber (extended ranks), McEliece, HQC, NTRU (placeholder)
- Signatures: SLH-DSA (all 12 variants), DSA-ML-DSA
- Hybrid: Kyber + X25519 via CPIPKEM interface

## Security Target
100,000,000,000,000,000,000,000 years to break with 500 GPUs (without key).

## Non-FIPS Stance
FIPS is a compliance label, not a cryptographic guarantee. No entity receives
privileged access solely due to FIPS validation. Non-FIPS primitives are
first-class.
