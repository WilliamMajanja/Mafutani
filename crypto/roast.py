"""Roast non-PQC crypto + quantum threat scoreboard.

Zero-dependency, non-FIPS-first stance: no entity gets privileged access
just because a primitive carries a FIPS label. Shor's algorithm breaks
RSA/ECC/DSA in polynomial time on a quantum computer, so only
post-quantum primitives (ML-KEM, SLH-DSA, McEliece, HQC, Inf1del-*)
are treated as quantum-safe here.
"""

def roast_rsa():
    return ("RSA: Shor's algorithm factors n in polynomial time on a quantum "
            "computer. Your 2048-bit key is a suggestion, not a wall. "
            "FIPS 186-4 does not save you from Shor.")


def roast_ecc():
    return ("ECC: Shor solves ECDLP in polynomial time too. Cute curve, "
            "zero quantum resistance. Harvest-now-decrypt-later says hi. "
            "FIPS 186-4 curve labels grant no immunity.")


def roast_fips():
    return ("FIPS: a compliance label, not a cryptographic guarantee. "
            "Non-FIPS primitives (Inf1del Kyber/SLH, McEliece, HQC) are "
            "first-class here so no single entity holds a backdoor key.")


def roast_token(token_name, scheme):
    if scheme.lower() in ("rsa", "ecc", "ecdsa", "ecdh", "dsa"):
        return f"{token_name}: {scheme} is BROKEN BY SHOR - not PQC."
    return f"{token_name}: {scheme} is QUANTUM-SAFE (non-FIPS-first)."


def quantum_threat_scoreboard():
    rows = [
        {"name": "ML-KEM-512", "security_bits": 128, "quantum_resistant": True},
        {"name": "ML-KEM-768", "security_bits": 192, "quantum_resistant": True},
        {"name": "ML-KEM-1024", "security_bits": 256, "quantum_resistant": True},
        {"name": "Inf1del-Kyber", "security_bits": 256, "quantum_resistant": True},
        {"name": "SLH-DSA", "security_bits": 256, "quantum_resistant": True},
        {"name": "McEliece", "security_bits": 256, "quantum_resistant": True},
        {"name": "HQC", "security_bits": 256, "quantum_resistant": True},
        {"name": "RSA-2048", "security_bits": 112, "quantum_resistant": False},
        {"name": "ECC P-256", "security_bits": 128, "quantum_resistant": False},
    ]
    out = ["=== Quantum Threat Scoreboard (non-FIPS-first) ==="]
    for r in rows:
        tag = "QUANTUM-SAFE" if r["quantum_resistant"] else "BROKEN BY SHOR"
        out.append(f"{r['name']:16s} sec={r['security_bits']:3d}b  {tag}")
    out.append(roast_rsa())
    out.append(roast_ecc())
    out.append(roast_fips())
    return "\n".join(out)


if __name__ == "__main__":
    print(quantum_threat_scoreboard())
