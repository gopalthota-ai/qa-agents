# Held-out split

Scenarios on `examples/ref-app-ts`, a TypeScript application the platform was not tuned on. The goldens were
written from the code before the system was run on them, and they are not edited to fit results. A miss here is
reported, not fixed in the golden. Run them with:

```bash
qa bench scenarios --folder benchmarks/heldout/scenarios --out benchmarks/baselines/heldout-scenarios
```
