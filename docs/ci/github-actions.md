# GitHub Actions

```yaml
# .github/workflows/quality.yml
on: pull_request
permissions: {contents: read, pull-requests: write}
jobs:
  qa:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {fetch-depth: 0}            # history is needed for impact and test mapping
      - uses: gopalthota-ai/qa-agents/.github/actions/qa-agents@main
        with:
          publish-comment: "true"         # quality package as a PR comment
          automate: "true"                # generated + selected tests in the Docker sandbox (ubuntu runners have Docker)
          release-gate: "false"           # set true on release branches
```

Exit codes from `qa ci run`:

| Code | Meaning |
|---|---|
| 0 | analysis done; execution, if any, was green |
| 3 | the release gate is not RELEASE |
| 4 | sandbox results are failing |

The Markdown summary goes to the job page through `GITHUB_STEP_SUMMARY`, and the reports are uploaded as
the `qa-agents-reports` artifact. No model is called in CI. Planning is deterministic unless you configure a
model endpoint (`QA_SHARED_BASE_URL`).
