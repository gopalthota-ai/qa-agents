# Benchmarks

Three splits: `dev/` (tune rules and prompts), `validation/` (select models and thresholds), `heldout/` (never
tuned against; reported). Scenarios are YAML files pointing at a fixture repository and SHA, a change or document,
and golden expectations. Baselines (`baselines/`) hold model scorecards and single-model / static-only comparisons.

Alpha/Beta/GA thresholds are defined in `docs/plan.md` §16.

## Scenario harness

`qa bench scenarios` (or `benchmarks/harness.py`) copies the fixture into a temporary git repository, applies the
scenario's edits, runs the planning workflow without side effects and scores the package against `golden`.
Scenario format: `dev/scenarios/SCHEMA.md`. Latest dev result: `baselines/dev-scenarios-quick.md`.
