"""End-to-end proof that browser devices can mine real shares.

The phone/tablet mining path is: web/shake256.js (pure-JS SHAKE-256)
searches nonces for a published job; the server verifies with
hashlib/consensus. This test closes the loop across the two runtimes:

  1. builds a REAL share job header from the chain's own
     block_header_bytes (same bytes a live cluster publishes);
  2. runs node against web/shake256.js to search a nonce that meets the
     share target -- exactly what the browser Web Worker does;
  3. verifies the nonce with consensus.meets_target, proving a JS-side
     hash bug could only waste the miner's time, never forge a share.

Requires `node` on the test host (the repo's frontend already depends on
it for the Netlify port). Skips cleanly when node is absent.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

from chain import consensus, shares

WORKDIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE_SEARCH = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = { window: {} };
vm.createContext(sandbox);
vm.runInContext(src, sandbox);
const S = sandbox.window.Shake256;
const job = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const header = new Uint8Array(job.header_hex.length / 2);
for (let i = 0; i < job.header_hex.length; i += 2)
  header[i / 2] = parseInt(job.header_hex.substr(i, 2), 16);
const target = (1n << BigInt(256 - Math.max(1, Math.min(248, job.share_bits)))) - 1n;
let nonce = 0n, found = -1n;
while (nonce < 2000000n) {
  const input = new Uint8Array(header.length + 8);
  input.set(header, 0);
  const big = nonce & 0xFFFFFFFFFFFFFFFFn;
  for (let b = 0; b < 8; b++)
    input[header.length + b] = Number((big >> BigInt(8 * (7 - b))) & 0xFFn);
  const d = S.digest32(input);
  let v = 0n;
  for (let j = 0; j < 32; j++) v = (v << 8n) | BigInt(d[j]);
  if (v < target) { found = nonce; break; }
  nonce++;
}
console.log(found.toString());
"""


class BrowserShareTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.node = shutil.which("node")

    def _search_with_js(self, job):
        with tempfile.TemporaryDirectory() as d:
            job_path = os.path.join(d, "job.json")
            with open(job_path, "w") as fh:
                json.dump(job, fh)
            proc = subprocess.run(
                [self.node, "-e", NODE_SEARCH,
                 os.path.join(WORKDIR, "web", "shake256.js"), job_path],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0,
                             "node search failed: {}".format(proc.stderr))
            return int(proc.stdout.strip())

    def test_js_share_verified_by_chain_consensus(self):
        if self.node is None:
            self.skipTest("node not available")
        from chain.ledger import block_header_bytes
        # A real header, exactly the shape the cluster publishes.
        block = {"v": 1, "h": 3, "prev": "ab" * 32, "mrkl": "cd" * 32,
                 "ts": 1900000000, "bits": 16, "epoch": 0, "txs": []}
        header = block_header_bytes(block)
        share_bits = 8  # easy target: ~256 expected hashes in JS
        job = {"header_hex": header.hex(), "share_bits": share_bits,
               "block_bits": 16}
        nonce = self._search_with_js(job)
        self.assertGreaterEqual(nonce, 0)
        # The moment of truth: the chain's own verifier accepts it.
        self.assertTrue(shares.share_meets(header, nonce, share_bits))
        self.assertTrue(shares.verify_share(job, nonce)["ok"])
        # And a forged nonce is refused.
        if not shares.share_meets(header, nonce + 1, share_bits):
            self.assertFalse(shares.verify_share(job, nonce + 1)["ok"])

    def test_js_digest_matches_python_for_nonce_input(self):
        if self.node is None:
            self.skipTest("node not available")
        import hashlib
        import struct
        header = b"mft-header-bytes-for-parity"
        nonce = 123456789
        js_script = r"""
const fs = require('fs'); const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const sandbox = { window: {} }; vm.createContext(sandbox); vm.runInContext(src, sandbox);
const S = sandbox.window.Shake256;
const header = Buffer.from(process.argv[2], 'hex');
const nonce = BigInt(process.argv[3]);
const input = new Uint8Array(header.length + 8); input.set(header, 0);
for (let b = 0; b < 8; b++)
  input[header.length + b] = Number((nonce >> BigInt(8 * (7 - b))) & 0xFFn);
console.log(Buffer.from(S.digest32(input)).toString('hex'));
"""
        proc = subprocess.run(
            [self.node, "-e", js_script,
             os.path.join(WORKDIR, "web", "shake256.js"), header.hex(),
             str(nonce)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0)
        h = hashlib.shake_256()
        h.update(header)
        h.update(struct.pack(">Q", nonce & 0xFFFFFFFFFFFFFFFF))
        expected = h.digest(32).hex()
        self.assertEqual(proc.stdout.strip(), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
