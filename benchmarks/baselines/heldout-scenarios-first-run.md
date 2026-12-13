# Scenario benchmark (quick profile)

Scenarios: 5/5 ran · passed: False

| Metric | Value | Threshold |
|---|---|---|
| critical_impact_recall | 0.6 | FAIL (0.6 < 0.9) |
| impact_precision | None | n/a |
| mandatory_recall | 1.0 | PASS |
| unsupported_not_applicable | 0 | PASS |
| grounding | 1.0 | PASS |
| requirement_coverage | None | n/a |
| undecided_capabilities | 0 | PASS |
| all_ran |  | PASS |

| Scenario | ok | crit recall | precision | mandatory | appl | unsupported N/A | cases | items | regression | audit | s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| h001-export-tenant-filter | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 6 | 20 | 11/11 | PASS | 0.35 |
| h002-delete-role-gate | ✓ | 1.0 | - | 1.0 | 2/2 | 0 | 5 | 14 | 11/11 | PASS | 0.32 |
| h003-bulk-edit-default-on | ✓ | 0.0 | - | 1.0 | 1/2 | 0 | 0 | 3 | 1/11 | PASS | 0.32 |
| h004-notify-timeout-removed | ✓ | 0.0 | - | 1.0 | 3/3 | 0 | 1 | 6 | 1/11 | PASS | 0.32 |
| h005-pagination-offset | ✓ | 1.0 | - | 1.0 | 1/1 | 0 | 6 | 11 | 11/11 | PASS | 0.32 |

- **h003-bulk-edit-default-on** missed impact: flag:bulk_edit, symbol:src/routes/tasks.ts:bulkClose, endpoint:POST /tasks/bulk-close · applicability: feature_flag_states: expected ['MANDATORY', 'RECOMMENDED'], got UNKNOWN
- **h004-notify-timeout-removed** missed impact: symbol:src/routes/tasks.ts:createTask, endpoint:POST /tasks
