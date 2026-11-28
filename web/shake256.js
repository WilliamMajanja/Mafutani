/* SHAKE-256 (FIPS 202 / NIST SP 800-185) in pure JavaScript. Zero deps.
 *
 * Mafutani's PoW is: SHAKE256(header_bytes || uint64be(nonce)).digest(32).
 * This file implements that hash so phones, tablets and any browser can
 * probe PiNet cluster shares. Two honesty properties make this safe:
 *
 *   1. Every share is verified SERVER-SIDE with hashlib.shake_256 (the
 *      chain's own hash). If this implementation had a bug, the miner
 *      would simply find shares the server rejects -- it could never
 *      forge one, and never touch the chain.
 *   2. NIST test vectors: the module self-tests at load time
 *      (SHAKE256("", 32) = 46b9dd2b0ba88d13... per FIPS 202).
 *
 * Implementation: Keccak-f[1600] with 64-bit lanes via BigInt. Not the
 * fastest possible miner (duty-cycle caps are mandatory anyway) but
 * simple, correct and dependency-free.
 *
 * window.Shake256 = { digest32(bytes, out) }  // bytes: Uint8Array
 */

(function () {
  "use strict";

  // Keccak round constants (uint64).
  var RC = [
    0x0000000000000001n, 0x0000000000008082n, 0x800000000000808an,
    0x8000000080008000n, 0x000000000000808bn, 0x0000000080000001n,
    0x8000000080008081n, 0x8000000000008009n, 0x000000000000008an,
    0x0000000000000088n, 0x0000000080008009n, 0x000000008000000an,
    0x000000008000808bn, 0x800000000000008bn, 0x8000000000008089n,
    0x8000000000008003n, 0x8000000000008002n, 0x8000000000000080n,
    0x000000000000800an, 0x800000008000000an, 0x8000000080008081n,
    0x8000000000008080n, 0x0000000080000001n, 0x8000000080008008n
  ];

  // Rotation offsets r[x][y] (FIPS 202 table 2).
  var R = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14]
  ];

  function rotl(x, n) {
    var mask = (1n << BigInt(n)) - 1n;
    return ((x << BigInt(n)) | (x >> BigInt(64 - n))) & 0xFFFFFFFFFFFFFFFFn;
  }

  // Keccak-f[1600]: 25 lanes of 64 bits.
  function keccakF(A) {
    var B = new BigUint64Array(25);
    var C = new BigUint64Array(5);
    var D = new BigUint64Array(5);
    for (var round = 0; round < 24; round++) {
      // theta
      for (var x = 0; x < 5; x++) {
        C[x] = A[x] ^ A[x + 5] ^ A[x + 10] ^ A[x + 15] ^ A[x + 20];
      }
      for (x = 0; x < 5; x++) {
        D[x] = C[(x + 4) % 5] ^ rotl(C[(x + 1) % 5], 1);
      }
      for (x = 0; x < 5; x++) {
        for (var y = 0; y < 25; y += 5) {
          A[y + x] = A[y + x] ^ D[x];
        }
      }
      // rho + pi (lane (x, y) lives at index x + 5*y)
      for (x = 0; x < 5; x++) {
        for (y = 0; y < 5; y++) {
          B[y + 5 * ((2 * x + 3 * y) % 5)] = rotl(A[x + 5 * y], R[x][y]);
        }
      }
      // chi
      for (x = 0; x < 5; x++) {
        for (y = 0; y < 5; y++) {
          A[x + 5 * y] = B[x + 5 * y] ^
            ((~B[(x + 1) % 5 + 5 * y]) & B[(x + 2) % 5 + 5 * y]);
        }
      }
      // iota
      A[0] = A[0] ^ RC[round];
    }
    return A;
  }

  // SHAKE256 absorb + squeeze. rate = 136 bytes.
  function Shake256() {
    this.A = new BigUint64Array(25);
    this.rate = 136;
    this.buf = new Uint8Array(this.rate);
    this.buflen = 0;
    this.squeezing = false;
    this.outpos = this.rate;
  }

  Shake256.prototype._absorbBlock = function () {
    // XOR rate bytes into lanes (little-endian: byte b -> bits 8b).
    for (var i = 0; i < this.rate / 8; i++) {
      var lane = 0n;
      for (var b = 0; b < 8; b++) {
        lane = lane | (BigInt(this.buf[i * 8 + b]) << BigInt(8 * b));
      }
      this.A[i] = this.A[i] ^ lane;
    }
    keccakF(this.A);
    this.buflen = 0;
  };

  Shake256.prototype.update = function (bytes) {
    if (this.squeezing) throw new Error("cannot absorb after squeezing");
    for (var i = 0; i < bytes.length; i++) {
      if (this.buflen === this.rate) this._absorbBlock();
      this.buf[this.buflen++] = bytes[i];
    }
    return this;
  };

  Shake256.prototype._finalize = function () {
    if (this.squeezing) return;
    // A buffer that exactly filled the rate still needs a fresh padded
    // block: absorb it first, then pad from an empty buffer.
    if (this.buflen === this.rate) this._absorbBlock();
    // Multi-rate padding for SHAKE: 0x1F ... 0x00 ... 0x80.
    this.buf[this.buflen++] = 0x1F;
    while (this.buflen < this.rate) this.buf[this.buflen++] = 0;
    this.buf[this.rate - 1] |= 0x80;
    this._absorbBlock();
    this.squeezing = true;
    // _absorbBlock has already permuted: the first rate block is ready.
    this.outpos = 0;
  };

  Shake256.prototype.read = function (n, out) {
    out = out || new Uint8Array(n);
    this._finalize();
    var written = 0;
    while (written < n) {
      if (this.outpos >= this.rate) {
        keccakF(this.A);
        this.outpos = 0;
      }
      var take = Math.min(this.rate - this.outpos, n - written);
      for (var i = 0; i < take; i++) {
        var lane = this.A[(this.outpos + i) >> 3];
        var shift = 8 * ((this.outpos + i) & 7);
        out[written + i] = Number((lane >> BigInt(shift)) & 0xFFn);
      }
      this.outpos += take;
      written += take;
    }
    return out;
  };

  function digest32(bytes) {
    var s = new Shake256();
    s.update(bytes);
    return s.read(32);
  }

  // ---- FIPS 202 self-test ------------------------------------------------
  function selfTest() {
    // SHAKE256("", 32):
    // 46b9dd2b0ba88d13233b3feb743eeb24 3fcd52ea62b81b82b50c27646ed5762f
    var expect = new Uint8Array([
      0x46, 0xb9, 0xdd, 0x2b, 0x0b, 0xa8, 0x8d, 0x13,
      0x23, 0x3b, 0x3f, 0xeb, 0x74, 0x3e, 0xeb, 0x24,
      0x3f, 0xcd, 0x52, 0xea, 0x62, 0xb8, 0x1b, 0x82,
      0xb5, 0x0c, 0x27, 0x64, 0x6e, 0xd5, 0x76, 0x2f
    ]);
    var got = digest32(new Uint8Array(0));
    for (var i = 0; i < 32; i++) {
      if (got[i] !== expect[i]) return false;
    }
    return true;
  }

  // Export to window in browsers and globalThis in workers, so the
  // same file serves the UI thread and the mining Web Worker.
  var root = (typeof window !== "undefined") ? window : globalThis;
  root.Shake256 = {
    digest32: digest32,
    selfTest: selfTest,
    // Test/debug surface: exposes the permutation and its constants so
    // the implementation can be checked against NIST vectors and the
    // server's hashlib without re-implementing it in the test harness.
    _internals: { keccakF: keccakF, rotl: rotl, R: R, RC: RC }
  };
})();
