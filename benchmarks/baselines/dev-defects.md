# Defect-detection benchmark

Overall: 31 of 47 deliberate defects caught by the tests generated from the PRDs (mutation score 0.66).

| product | PRD | requirements | gaps found | cases | generated tests run / passed | requirements verified | defects caught | release |
|---|---|---|---|---|---|---|---|---|
| ref-app-py | invoice-export | 3 | 5 | 9 | 25 / 25 | 0 of 3 | 7 of 7 (1.0) | HOLD |
| ref-app-py | orders-and-invoicing | 6 | 6 | 36 | 34 / 34 | 0 of 6 | 24 of 40 (0.6) | HOLD |

## Defects the generated tests missed

- orders-and-invoicing: `app/billing.py:15 fee_for: literal 250 → 251`
- orders-and-invoicing: `app/billing.py:20 issue_invoice: the raise under `if order is None` is removed`
- orders-and-invoicing: `app/billing.py:19 issue_invoice: SQL `WHERE id = ?` matches every row`
- orders-and-invoicing: `app/billing.py:24 issue_invoice: literal 10000 → 10001`
- orders-and-invoicing: `app/billing.py:22 issue_invoice: SQL `WHERE id = ?` matches every row`
- orders-and-invoicing: `app/invoices.py:38 invoice_order: SQL `WHERE id = ?` matches every row`
- orders-and-invoicing: `app/tenants.py:23 get_tenant: literal 403 → 404`
- orders-and-invoicing: `app/billing.py:20 issue_invoice: the raise under `if order is None` is removed`
- orders-and-invoicing: `app/billing.py:19 issue_invoice: SQL `WHERE id = ?` matches every row`
- orders-and-invoicing: `app/billing.py:24 issue_invoice: literal 10000 → 10001`

## Requirement coverage after the run

- invoice-export: R1 PARTIAL, R2 PARTIAL, R3 NOT_RUN
- orders-and-invoicing: OR-1 PARTIAL, OR-2 NOT_RUN, OR-3 PARTIAL, OR-4 PARTIAL, OR-5 PARTIAL, OR-6 NOT_RUN
