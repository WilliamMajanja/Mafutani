# Payments routing notes (updated 2026-12-08)

- `PaymentGateway.available_providers()` is the single source of truth for availability.
- Environment-gated providers: `stripe`, `paypal`, `wise`, `razorpay`, `coinbase` require `*_API_KEY` to be set.
- Always-on (dev) providers included explicitly: `mpesa`, `crypto`, `mafutani_chain`.
- `PaymentGateway.route()` selects the first candidate from the routing table that is in `available_providers()`; if none match, it falls back to the first candidate in the table (documented behavior).
