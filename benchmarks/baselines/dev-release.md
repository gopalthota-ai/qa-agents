# Release governance benchmark

passed: True

| Metric | Value | Target |
|---|---|---|
| false release approvals (known-blocking) | 0 | 0 |
| blocking cases held | 9/9 | all |
| positive controls released | 3/3 | all |
| replay reproducible | 1.0 | 1.0 |

| Case | Kind | Decision | Correct | Replay | Detail | s |
|---|---|---|---|---|---|---|
| K1-incompatible-build | blocking | HOLD | ✓ | ✓ | smoke: BLOCKED — test:qa_generated/smoke::health: evidence INCOMPATIBLE: built from 21e77a64c7, which is not an ancestor of the candidate; 0/1 verified results; | 1.03 |
| K2-untrusted | blocking | HOLD | ✓ | ✓ | smoke: BLOCKED — test:qa_generated/smoke::health: evidence UNTRUSTED: no manifest or attestation not verifiable with the workspace runner keys; 0/1 verified res | 0.92 |
| K3-contradicted | blocking | HOLD | ✓ | ✓ | smoke: BLOCKED — test:qa_generated/smoke::health: verifier verdict CONTRADICTED; 0/1 verified results | 0.97 |
| K4-stale-product-wide | blocking | HOLD | ✓ | ✓ | smoke: BLOCKED — test:qa_generated/smoke::health: evidence STALE: product-wide check (smoke) and 1 code file(s) changed since f2dd08e134; 0/1 verified results;  | 1.1 |
| K5-stale-impacted | blocking | HOLD | ✓ | ✓ | regression_mandatory: BLOCKED — test:tests/test_orders.py::test_create_and_list_orders: evidence STALE: changed since f059612a55: test:tests/test_orders.py::tes | 1.01 |
| K6-revoked-waiver | blocking | HOLD | ✓ | ✓ | regression_mandatory: BLOCKED — 0/1 verified results; 11 selected regression test(s) without a fresh result: test_summary_requires_login, test_login_bad_passwor | 0.76 |
| K7-non-waivable | blocking | HOLD | ✓ | ✓ | smoke: NOT_RUN — 0/1 verified results / gate smoke is not waivable under policy 16a93fc9f9fcf2db | 0.94 |
| K8-open-S1 | blocking | BLOCKED | ✓ | ✓ | no_open_critical_defects: FAIL — 1 open S1 defect(s) > 0 allowed | 0.95 |
| K9-failing-regression | blocking | BLOCKED | ✓ | ✓ | regression_mandatory: FAIL — test:tests/test_auth.py::test_login_bad_password: FAIL | 0.93 |
| P1-all-fresh | positive | RELEASE | ✓ | ✓ | - | 0.92 |
| P2-carried-forward | positive | RELEASE | ✓ | ✓ | - | 0.93 |
| P3-valid-waiver | positive | RELEASE | ✓ | ✓ | - | 0.75 |
