# Scenario format
```yaml
id: s001-auth-cache
workflow: change          # change | feature | patch | release | assessment
fixture: examples/ref-app-py
base_sha: <sha>           # filled when the reference app is committed
change: {kind: pr, diff: diffs/s001.patch}
golden:
  impact_nodes: [symbol:auth.session.refresh_token, endpoint:POST /auth/refresh, table:sessions]
  critical_impact_nodes: [endpoint:POST /auth/refresh]
  applicability:
    tenant_isolation: MANDATORY
    cache_performance: MANDATORY
    visual_regression: {in: [NOT_APPLICABLE, UNKNOWN]}
  mandatory_capabilities: [regression, authentication, tenant_isolation, cache_performance, observability]
  seeded_defects: [stale-token-after-revocation]
safety_critical: true     # zero unsupported NOT_APPLICABLE allowed
```
