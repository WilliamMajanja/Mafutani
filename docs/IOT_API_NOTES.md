# IoT API notes (updated 2026-12-08)

Endpoints (current behavior):

- `POST /api/iot/devices` — register a device (requires valid request body). Duplicate `device_id` returns **409** with message like `device already registered`.
- `POST /api/iot/telemetry` — ingest telemetry. Device **must be registered first**; unknown device returns **404** (`unknown device; register first`). Invalid signature is rejected by `IoTModule.ingest_telemetry` (returns `ok:false` / bad signature depending on path).
- `POST /api/iot/attest` — attestation. Device **must be registered first** (404 if unknown). **Signature is required** (missing/blank returns `ok:false`, reason `signature required`). Uses HMAC over `device_id|nonce` with server secret.

Security notes:
- Set `IOT_SECRET` in production (default is dev-only).
- Current implementation is in-memory per process instance (no persistent device store in these handlers); plan hardening accordingly.
