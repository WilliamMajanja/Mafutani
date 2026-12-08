# Banking API notes (updated 2026-12-08)

Endpoints under `/api/banking/*` (current behavior):

- `POST /api/banking/tenants` — requires authenticated user and valid CSRF (same pattern as other protected mutating APIs).
- `POST /api/banking/compliance` — requires authenticated user and valid CSRF.
- `POST /api/banking/reconcile` — requires authenticated user and valid CSRF.
- `GET /api/banking/audit` — requires authenticated user.

Notes:
- `banking.core.BankingModule.audit` is bounded in memory (`deque(maxlen=10000)`) to avoid unbounded growth.
- Tenant scoping is **not yet enforced** from user identity in handlers (see code TODO). Treat as follow-up hardening before broad multi-tenant use.
