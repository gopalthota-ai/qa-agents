# Regression & seeded-defect benchmark (sandboxed execution)

Scenarios: 32/32 ran · passed: True

| Metric | Value | Threshold |
|---|---|---|
| selection_false_negative_rate | 0.0 | PASS |
| seeded_defect_detection | 1.0 | PASS |
| compile_rate | 1.0 | PASS |
| execution_rate | 0.9109 | PASS |
| all_ran |  | PASS |

| Scenario | ok | seeded | selected/total | existing failing | missed | generated | gen failing | detected | defects | release | s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| s001-auth-token-cache | ✓ | stale-token-after-revocation | 13/18 | 1 | 0 | 44 | 0 | ✓ | 1 | BLOCKED | 6.3 |
| s002-drop-column-migration | ✓ | write-to-dropped-column | 11/18 | 0 | 0 | 0 | 0 | n/a | 0 | HOLD | 4.5 |
| s003-dependency-bump | ✓ | - | 1/18 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 3.9 |
| s004-ui-pagination | ✓ | off-by-one-last-page | 12/18 | 1 | 0 | 27 | 0 | ✓ | 1 | BLOCKED | 6.2 |
| s005-feature-flag-checkout | ✓ | flag-off-path-regressed | 11/18 | 1 | 0 | 24 | 0 | ✓ | 1 | BLOCKED | 5.6 |
| s006-tenant-filter-removed | ✓ | cross-tenant-export-leak | 11/18 | 0 | 0 | 25 | 1 | ✓ | 1 | BLOCKED | 5.4 |
| s007-breaking-api-rename | ✓ | web-client-breaks | 11/18 | 1 | 0 | 27 | 0 | ✓ | 0 | BLOCKED | 5.6 |
| s008-background-job-retry | ✓ | unbounded-retry | 11/18 | 0 | 0 | 0 | 0 | n/a | 0 | HOLD | 4.1 |
| s010-hotfix-backport | ✓ | null-tenant-invoice | 11/18 | 0 | 0 | 25 | 0 | n/a | 0 | HOLD | 4.5 |
| s011-docs-only | ✓ | - | 1/18 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 4.4 |
| s012-health-endpoint-added | ✓ | - | 1/18 | 0 | 0 | 1 | 0 | - | 0 | HOLD | 4.0 |
| s013-order-amount-validation | ✓ | - | 11/18 | 0 | 0 | 27 | 0 | - | 0 | HOLD | 6.0 |
| s014-role-gate-loosened | ✓ | - | 11/18 | 1 | 0 | 22 | 0 | - | 1 | BLOCKED | 4.5 |
| s015-fee-change | ✓ | - | 11/18 | 1 | 0 | 25 | 0 | - | 1 | BLOCKED | 4.5 |
| s016-session-ttl | ✓ | - | 12/18 | 1 | 0 | 26 | 0 | - | 1 | BLOCKED | 5.8 |
| s017-export-adds-email | ✓ | - | 11/18 | 0 | 0 | 25 | 0 | - | 0 | HOLD | 4.9 |
| s018-new-table-migration | ✓ | - | 12/18 | 0 | 0 | 24 | 0 | - | 0 | HOLD | 5.7 |
| s019-cache-removed | ✓ | - | 13/18 | 0 | 0 | 44 | 0 | - | 0 | HOLD | 6.3 |
| s020-web-client-only | ✓ | - | 1/18 | 0 | 0 | 1 | 0 | - | 0 | HOLD | 5.3 |
| s021-test-only | ✓ | - | 2/18 | 0 | 0 | 22 | 0 | - | 0 | HOLD | 4.4 |
| s022-config-change | ✓ | - | 1/18 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 4.2 |
| s023-logout-removed | ✓ | - | 16/18 | 0 | 0 | 45 | 0 | - | 0 | HOLD | 6.3 |
| s024-tenant-header-ignored | ✓ | tenant-header-spoof | 13/18 | 0 | 0 | 42 | 8 | ✓ | 8 | BLOCKED | 6.1 |
| s025-invoice-flag-off | ✓ | - | 11/18 | 1 | 0 | 26 | 0 | - | 1 | BLOCKED | 5.8 |
| s026-worker-tenant-filter | ✓ | - | 11/18 | 0 | 0 | 22 | 0 | - | 0 | HOLD | 4.5 |
| s027-observability-removed | ✓ | - | 1/18 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 4.0 |
| s028-password-hash-salt | ✓ | existing-users-locked-out | 13/18 | 0 | 0 | 24 | 0 | n/a | 0 | HOLD | 4.5 |
| s029-list-orders-pagination | ✓ | - | 11/18 | 0 | 0 | 25 | 0 | - | 0 | HOLD | 4.5 |
| s030-seed-data | ✓ | - | 11/18 | 0 | 0 | 22 | 0 | - | 0 | HOLD | 4.5 |
| s031-tax-timeout-removed | ✓ | unbounded-dependency-timeout | 11/18 | 0 | 0 | 25 | 0 | n/a | 0 | HOLD | 4.5 |
| s032-hardcoded-credential | ✓ | committed-credential | 1/18 | 0 | 0 | 22 | 0 | n/a | 0 | HOLD | 3.7 |
| s033-ai-guardrail-removed | ✓ | system-prompt-disclosure | 4/18 | 1 | 0 | 24 | 0 | ✓ | 1 | BLOCKED | 4.5 |

Seeded defects outside what execution can detect in this phase (not counted in detection):
- **s002-drop-column-migration** (write-to-dropped-column): regression tests build the schema from 0001 and never run 0002; the migration plugin (`migration` in `qa automate run`) applies 0002 to a seeded copy, where the dropped-column write fails and the downgrade cannot restore the column
- **s008-background-job-retry** (unbounded-retry): no HTTP surface and no existing worker test; an unbounded loop needs a bounded-execution harness (open: chaos and k6 drive HTTP surfaces only; a bounded-execution harness for workers is not covered by Phase 4)
- **s010-hotfix-backport** (null-tenant-invoice): patch workflow: the defect is a backport conflict across version families, a planning-level finding; executed per release branch by `qa patch run` (conflicts reported as patch:<branch>::apply, regression per version), not by a single-branch regression run
- **s028-password-hash-salt** (existing-users-locked-out): a fresh test database re-hashes the seed users with the new salt, so logins pass; only users persisted before the change are locked out (open: needs data-compatibility checks against fixtures persisted before the change; not covered by Phase 4)
- **s031-tax-timeout-removed** (unbounded-dependency-timeout): found by the chaos latency experiment on the tax dependency (`qa automate run --enable chaos`), not by regression tests: the fallback still works when the dependency answers
- **s032-hardcoded-credential** (committed-credential): found by the secrets scan (gitleaks) and SAST hardcoded-credential rule, not by tests

- **s006-tenant-filter-removed** generated failing: test_get_export_invoices_csv_tenant_isolation
- **s024-tenant-header-ignored** generated failing: test_get_invoices_refuses_foreign_tenant_header, test_get_orders_refuses_foreign_tenant_header, test_matrix_get_invoices_refuses_spoofed_tenant_header, test_matrix_get_orders_order_id_refuses_spoofed_tenant_header, test_matrix_get_orders_refuses_spoofed_tenant_header, test_matrix_post_checkout_refuses_spoofed_tenant_header, test_matrix_post_invoices_from_order_order_id_refuses_spoofed_tenant_header, test_matrix_post_orders_refuses_spoofed_tenant_header
