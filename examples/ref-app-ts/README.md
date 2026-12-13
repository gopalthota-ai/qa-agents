# ref-app-ts: reference app #2

A multi-tenant projects and tasks API in TypeScript, using Express and SQLite through `sql.js`, with no
native build. It is used for portability and as the **held-out** benchmark split. Its scenarios
(`benchmarks/heldout/scenarios/`) were not used to tune prompts, rules or thresholds.

| Area | Module | Tests | Notes |
|---|---|---|---|
| Auth, tenant scope, roles | `src/auth.ts` | all | bearer tokens, `x-tenant-id` spoof check, `requireRole` |
| Projects | `src/routes/projects.ts` | `tests/projects.test.ts` | pagination (h005) |
| Tasks | `src/routes/tasks.ts` | `tests/tasks.test.ts` | role gate on delete (h002), `bulk_edit` flag (h003) |
| Notifications | `src/notify.ts` | none | external service with timeout and fallback (h004) |
| CSV export | `src/routes/export.ts` | `tests/export.test.ts` | tenant filter (h001) |

```bash
npm install && npm test        # or: npm start  (PORT=3000)
```
