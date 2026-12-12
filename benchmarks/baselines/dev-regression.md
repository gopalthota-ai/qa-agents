# Regression & seeded-defect benchmark (sandboxed execution)

Scenarios: 29/29 ran · passed: True

| Metric | Value | Threshold |
|---|---|---|
| selection_false_negative_rate | 0.0 | PASS |
| seeded_defect_detection | 1.0 | PASS |
| compile_rate | 1.0 | PASS |
| execution_rate | 0.8753 | PASS |
| all_ran |  | PASS |

| Scenario | ok | seeded | selected/total | existing failing | missed | generated | gen failing | detected | defects | release | s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| s001-auth-token-cache | ✓ | stale-token-after-revocation | 11/14 | 1 | 0 | 21 | 0 | ✓ | 1 | BLOCKED | 5.6 |
| s002-drop-column-migration | ✓ | write-to-dropped-column | 11/14 | 0 | 0 | 0 | 0 | n/a | 0 | HOLD | 4.8 |
| s003-dependency-bump | ✓ | - | 1/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 3.8 |
| s004-ui-pagination | ✓ | off-by-one-last-page | 12/14 | 1 | 0 | 5 | 0 | ✓ | 1 | BLOCKED | 5.2 |
| s005-feature-flag-checkout | ✓ | flag-off-path-regressed | 11/14 | 1 | 0 | 2 | 0 | ✓ | 1 | BLOCKED | 5.0 |
| s006-tenant-filter-removed | ✓ | cross-tenant-export-leak | 11/14 | 0 | 0 | 4 | 1 | ✓ | 1 | BLOCKED | 4.1 |
| s007-breaking-api-rename | ✓ | web-client-breaks | 11/14 | 1 | 0 | 5 | 0 | ✓ | 0 | BLOCKED | 5.4 |
| s008-background-job-retry | ✓ | unbounded-retry | 11/14 | 0 | 0 | 0 | 0 | n/a | 0 | HOLD | 4.8 |
| s010-hotfix-backport | ✓ | null-tenant-invoice | 11/14 | 0 | 0 | 3 | 0 | n/a | 0 | HOLD | 3.9 |
| s011-docs-only | ✓ | - | 1/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 3.6 |
| s012-health-endpoint-added | ✓ | - | 1/14 | 0 | 0 | 1 | 0 | - | 0 | HOLD | 3.9 |
| s013-order-amount-validation | ✓ | - | 11/14 | 0 | 0 | 5 | 0 | - | 0 | HOLD | 5.0 |
| s014-role-gate-loosened | ✓ | - | 11/14 | 1 | 0 | 1 | 0 | - | 1 | BLOCKED | 3.9 |
| s015-fee-change | ✓ | - | 11/14 | 1 | 0 | 3 | 0 | - | 1 | BLOCKED | 3.9 |
| s016-session-ttl | ✓ | - | 11/14 | 1 | 0 | 4 | 0 | - | 1 | BLOCKED | 5.0 |
| s017-export-adds-email | ✓ | - | 11/14 | 0 | 0 | 4 | 0 | - | 0 | HOLD | 4.8 |
| s018-new-table-migration | ✓ | - | 11/14 | 0 | 0 | 2 | 0 | - | 0 | HOLD | 4.1 |
| s019-cache-removed | ✓ | - | 11/14 | 0 | 0 | 21 | 0 | - | 0 | HOLD | 5.7 |
| s020-web-client-only | ✓ | - | 1/14 | 0 | 0 | 1 | 0 | - | 0 | HOLD | 5.0 |
| s021-test-only | ✓ | - | 2/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 3.9 |
| s022-config-change | ✓ | - | 1/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 3.9 |
| s023-logout-removed | ✓ | - | 12/14 | 0 | 0 | 22 | 0 | - | 0 | HOLD | 5.2 |
| s024-tenant-header-ignored | ✓ | tenant-header-spoof | 11/14 | 0 | 0 | 19 | 3 | ✓ | 3 | BLOCKED | 5.4 |
| s025-invoice-flag-off | ✓ | - | 11/14 | 1 | 0 | 4 | 0 | - | 1 | BLOCKED | 5.0 |
| s026-worker-tenant-filter | ✓ | - | 11/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 4.8 |
| s027-observability-removed | ✓ | - | 1/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 3.9 |
| s028-password-hash-salt | ✓ | existing-users-locked-out | 12/14 | 0 | 0 | 2 | 0 | n/a | 0 | HOLD | 4.8 |
| s029-list-orders-pagination | ✓ | - | 11/14 | 0 | 0 | 3 | 0 | - | 0 | HOLD | 3.9 |
| s030-seed-data | ✓ | - | 11/14 | 0 | 0 | 0 | 0 | - | 0 | HOLD | 4.8 |

Seeded defects outside what execution can detect in this phase (not counted in detection):
- **s002-drop-column-migration** (write-to-dropped-column): the fixture's tests build the schema from 0001 and never run 0002; the dropped-column write only fails in a migrated database (Phase 4: migration execution checks)
- **s008-background-job-retry** (unbounded-retry): no HTTP surface and no existing worker test; an unbounded loop needs a bounded-execution harness (Phase 4: chaos/perf execution)
- **s010-hotfix-backport** (null-tenant-invoice): patch workflow: the defect is a backport conflict across version families, a planning-level finding; executable patch workflow lands in Phase 4
- **s028-password-hash-salt** (existing-users-locked-out): a fresh test database re-hashes the seed users with the new salt, so logins pass; only users persisted before the change are locked out (Phase 4: data compatibility checks against persisted fixtures)

- **s006-tenant-filter-removed** generated failing: test_get_export_invoices_csv_tenant_isolation
- **s024-tenant-header-ignored** generated failing: test_get_export_invoices_csv_refuses_foreign_tenant_header, test_get_invoices_refuses_foreign_tenant_header, test_get_orders_refuses_foreign_tenant_header
