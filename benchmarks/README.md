# Benchmarks

Three splits: `dev/` (tune rules and prompts), `validation/` (select models and thresholds), `heldout/` (never
tuned against; reported). Scenarios are YAML files pointing at a fixture repository and SHA, a change or document,
and golden expectations. Baselines (`baselines/`) hold model scorecards and single-model / static-only comparisons.

Alpha/Beta/GA thresholds are defined in `docs/plan.md` §16.
