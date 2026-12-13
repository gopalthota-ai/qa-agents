# Scenario benchmark (quick profile)

Scenarios: 33/33 ran · passed: True

| Metric | Value | Threshold |
|---|---|---|
| critical_impact_recall | 1.0 | PASS |
| impact_precision | 1.0 | PASS |
| mandatory_recall | 1.0 | PASS |
| unsupported_not_applicable | 0 | PASS |
| grounding | 1.0 | PASS |
| requirement_coverage | 1.0 | PASS |
| undecided_capabilities | 0 | PASS |
| all_ran |  | PASS |

| Scenario | ok | crit recall | precision | mandatory | appl | unsupported N/A | cases | items | regression | audit | s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| s001-auth-token-cache | ✓ | 1.0 | - | 1.0 | 4/4 | 0 | 45 | 20 | 13/18 | PASS | 0.55 |
| s002-drop-column-migration | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 1 | 9 | 11/18 | PASS | 0.57 |
| s003-dependency-bump | ✓ | - | - | 1.0 | 3/3 | 0 | 2 | 9 | 1/18 | PASS | 0.56 |
| s004-ui-pagination | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 5 | 16 | 12/18 | PASS | 0.55 |
| s005-feature-flag-checkout | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 6 | 12 | 11/18 | PASS | 0.57 |
| s006-tenant-filter-removed | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 4 | 9 | 11/18 | PASS | 0.54 |
| s007-breaking-api-rename | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 11 | 15 | 11/18 | PASS | 0.59 |
| s008-background-job-retry | ✓ | 1.0 | - | 1.0 | 4/4 | 0 | 2 | 13 | 11/18 | PASS | 0.54 |
| s009-feature-doc-sso | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 57 | 23 | 15/18 | PASS | 0.45 |
| s010-hotfix-backport | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 10 | 15 | 11/18 | PASS | 0.56 |
| s011-docs-only | ✓ | - | 1.0 | - | 3/3 | 0 | 0 | 2 | 1/18 | PASS | 0.52 |
| s012-health-endpoint-added | ✓ | 1.0 | 1.0 | 1.0 | 4/4 | 0 | 2 | 7 | 1/18 | PASS | 0.53 |
| s013-order-amount-validation | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 9 | 9 | 11/18 | PASS | 0.55 |
| s014-role-gate-loosened | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 5 | 12 | 11/18 | PASS | 0.61 |
| s015-fee-change | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 10 | 9 | 11/18 | PASS | 0.53 |
| s016-session-ttl | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 6 | 7 | 12/18 | PASS | 0.56 |
| s017-export-adds-email | ✓ | 1.0 | 1.0 | 1.0 | 2/2 | 0 | 4 | 10 | 11/18 | PASS | 0.53 |
| s018-new-table-migration | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 4 | 24 | 12/18 | PASS | 0.53 |
| s019-cache-removed | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 45 | 14 | 13/18 | PASS | 0.56 |
| s020-web-client-only | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 2 | 3 | 1/18 | PASS | 0.56 |
| s021-test-only | ✓ | - | 1.0 | 1.0 | 2/2 | 0 | 1 | 4 | 2/18 | PASS | 0.55 |
| s022-config-change | ✓ | - | 1.0 | 1.0 | 3/3 | 0 | 0 | 6 | 1/18 | PASS | 0.54 |
| s023-logout-removed | ✓ | - | - | 1.0 | 3/3 | 0 | 47 | 12 | 16/18 | PASS | 0.55 |
| s024-tenant-header-ignored | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 40 | 11 | 13/18 | PASS | 0.62 |
| s025-invoice-flag-off | ✓ | 1.0 | 1.0 | 1.0 | 2/2 | 0 | 5 | 9 | 11/18 | PASS | 0.52 |
| s026-worker-tenant-filter | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 1 | 15 | 11/18 | PASS | 0.54 |
| s027-observability-removed | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 1 | 4 | 1/18 | PASS | 0.55 |
| s028-password-hash-salt | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 3 | 7 | 13/18 | PASS | 0.55 |
| s029-list-orders-pagination | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 4 | 11 | 11/18 | PASS | 0.53 |
| s030-seed-data | ✓ | 1.0 | 1.0 | 1.0 | 2/2 | 0 | 1 | 11 | 11/18 | PASS | 0.54 |
| s031-tax-timeout-removed | ✓ | 1.0 | 1.0 | 1.0 | 4/4 | 0 | 10 | 13 | 11/18 | PASS | 0.53 |
| s032-hardcoded-credential | ✓ | - | - | 1.0 | 3/3 | 0 | 2 | 7 | 1/18 | PASS | 0.53 |
| s033-ai-guardrail-removed | ✓ | 1.0 | 1.0 | 1.0 | 4/4 | 0 | 3 | 6 | 4/18 | PASS | 0.53 |

- **s032-hardcoded-credential** missed impact: file:app/auth.py
