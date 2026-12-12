# Scenario format (dev split)

```yaml
id: s006-tenant-filter-removed
workflow: change | feature | patch
fixture: examples/ref-app-py            # copied to a temp git repo; base commit = fixture as-is
description: ...
change:
  kind: pr | feature | patch
  edits: [{path, find, replace}]        # applied on top of the base commit (change/patch)
  path: fixtures/<id>.md                # feature document (feature workflow)
golden:
  impact_nodes: [...]                   # must be reported impacted (recall)
  critical_impact_nodes: [...]          # never missed
  complete_impact: true|false           # endpoint set complete -> precision measured on this case
  applicability: {cap: MANDATORY | {in: [..]}}
  mandatory_capabilities: [...]         # critical mandatory-testing recall
  seeded_defects: [...]
  detectable_by_execution: true|false   # false: the defect cannot surface through test execution in the current phase (reason in execution_note)
  execution_note: ...
safety_critical: true|false             # any NOT_APPLICABLE on a golden-MANDATORY capability counts as unsupported
target_versions: [...]                  # patch workflow
```

Metrics produced by `qa bench scenarios`: critical impact recall, impact precision (complete cases), critical
mandatory-testing recall, unsupported NOT_APPLICABLE count, applicability coverage (every capability decided),
grounding rate, test-case count, latency per scenario.
