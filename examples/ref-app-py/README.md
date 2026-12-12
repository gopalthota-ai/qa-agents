# Reference app 1: ref-app-py

A deliberately small multi-tenant SaaS API used by tutorials and benchmarks. Everything is tenant-scoped through
`app/tenants.py`; raw SQL is used on purpose so analyzers learn table access from code.

| Area | Module | Tests | Notes |
|---|---|---|---|
| Auth, sessions, refresh | `app/auth.py` | `tests/test_auth.py` | token cache in `app/cache.py` (scenario s001) |
| Orders | `app/orders.py` | `tests/test_orders.py` | `legacy_status` column (s002), role gate on transitions |
| Invoices + pagination | `app/invoices.py` | `tests/test_invoices.py` | `customerId` field (s007), `invoice_pagination` flag (s004) |
| Billing | `app/billing.py` | none | nullable tenant (s010) |
| Checkout + flag | `app/checkout.py` | `tests/test_checkout.py` | `new_checkout` flag (s005) |
| CSV export | `app/export.py` | none | tenant filter (s006) |
| Webhook worker | `app/worker.py` | none | retry (s008) |
| Web client | `web/src/*.ts` | `web/src/invoices.test.ts` | consumes `/invoices`, `/orders` |

Run: `uv run --with fastapi --with httpx pytest` from this directory.
