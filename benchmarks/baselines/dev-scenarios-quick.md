# Scenario benchmark (quick profile)

Scenarios: 30/30 ran · passed: True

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
| s001-auth-token-cache | ✓ | 1.0 | - | 1.0 | 4/4 | 0 | 42 | 20 | 11/14 | PASS | 0.42 |
| s002-drop-column-migration | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 1 | 9 | 11/14 | PASS | 0.41 |
| s003-dependency-bump | ✓ | - | - | 1.0 | 3/3 | 0 | 2 | 9 | 1/14 | PASS | 0.5 |
| s004-ui-pagination | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 5 | 16 | 12/14 | PASS | 0.43 |
| s005-feature-flag-checkout | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 6 | 12 | 11/14 | PASS | 0.47 |
| s006-tenant-filter-removed | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 4 | 9 | 11/14 | PASS | 0.48 |
| s007-breaking-api-rename | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 11 | 15 | 11/14 | PASS | 0.46 |
| s008-background-job-retry | ✓ | 1.0 | - | 1.0 | 4/4 | 0 | 2 | 13 | 11/14 | PASS | 0.43 |
| s009-feature-doc-sso | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 54 | 23 | 12/14 | PASS | 0.31 |
| s010-hotfix-backport | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 10 | 15 | 11/14 | PASS | 0.42 |
| s011-docs-only | ✓ | - | 1.0 | - | 3/3 | 0 | 0 | 2 | 1/14 | PASS | 0.43 |
| s012-health-endpoint-added | ✓ | 1.0 | 1.0 | 1.0 | 4/4 | 0 | 2 | 7 | 1/14 | PASS | 0.41 |
| s013-order-amount-validation | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 9 | 9 | 11/14 | PASS | 0.41 |
| s014-role-gate-loosened | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 5 | 12 | 11/14 | PASS | 0.42 |
| s015-fee-change | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 10 | 9 | 11/14 | PASS | 0.41 |
| s016-session-ttl | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 6 | 7 | 11/14 | PASS | 0.45 |
| s017-export-adds-email | ✓ | 1.0 | 1.0 | 1.0 | 2/2 | 0 | 4 | 10 | 11/14 | PASS | 0.4 |
| s018-new-table-migration | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 4 | 24 | 11/14 | PASS | 0.45 |
| s019-cache-removed | ✓ | 1.0 | - | 1.0 | 3/3 | 0 | 42 | 14 | 11/14 | PASS | 0.42 |
| s020-web-client-only | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 2 | 3 | 1/14 | PASS | 0.44 |
| s021-test-only | ✓ | - | 1.0 | 1.0 | 2/2 | 0 | 1 | 4 | 2/14 | PASS | 0.45 |
| s022-config-change | ✓ | - | 1.0 | 1.0 | 3/3 | 0 | 0 | 6 | 1/14 | PASS | 0.44 |
| s023-logout-removed | ✓ | - | - | 1.0 | 3/3 | 0 | 44 | 12 | 12/14 | PASS | 0.44 |
| s024-tenant-header-ignored | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 37 | 11 | 11/14 | PASS | 0.47 |
| s025-invoice-flag-off | ✓ | 1.0 | 1.0 | 1.0 | 2/2 | 0 | 5 | 9 | 11/14 | PASS | 0.39 |
| s026-worker-tenant-filter | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 1 | 15 | 11/14 | PASS | 0.4 |
| s027-observability-removed | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 1 | 4 | 1/14 | PASS | 0.42 |
| s028-password-hash-salt | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 3 | 7 | 12/14 | PASS | 0.44 |
| s029-list-orders-pagination | ✓ | 1.0 | 1.0 | 1.0 | 3/3 | 0 | 4 | 11 | 11/14 | PASS | 0.42 |
| s030-seed-data | ✓ | 1.0 | 1.0 | 1.0 | 2/2 | 0 | 1 | 11 | 11/14 | PASS | 0.47 |

