# Lean checker and state machine

Lean 4 (toolchain pinned in `lean-toolchain`), no Mathlib.

```bash
curl -sSf https://elan.lean-lang.org/elan-init.sh | sh -s -- -y   # once
cd lean && lake build          # type-checks everything and runs the #guard tests
echo '<CheckerRequest JSON>' | .lake/build/bin/aipm-check
```

## Files

| File | Contents |
|---|---|
| `Aipm/Types.lean` | Data types mirroring `src/aipm/models.py`. Derived JSON gives the wire format directly. `Config.assets` (the universe tickers) is serialized as `"universe"` because `universe` is a Lean keyword. |
| `Aipm/Allocation.lean` | `ValidAlloc` (the specification, a `Prop`) and `allocReasons` (the executable checker). Rules: known asset, no duplicates, 0 ≤ weight ≤ 100%, total ≤ 100%. No position or asset-class caps (see `docs/PLAN.md`). |
| `Aipm/Freshness.lean` | `Fresh` (the specification) and `freshReasons` (the checker). Rules: required keys present, every held asset priced, no future timestamps, every input within its age limit, every citation in the snapshot. Fails closed: a class with no configured limit counts as stale. |
| `Aipm/Workflow.lean` | `checkAll`, the state machine `step`, `Reachable`, and `run` (the fold with a trace). `run_fst` proves the executable's final state equals `step` folded over the events. |
| `Aipm/Tests.lean` | `#guard` unit checks covering every rejection reason and the accept edge cases (100% cash, exactly 10,000 bps, 100% in one asset, input exactly at its age limit, an unheld asset with no price) |
| `Main.lean` | The `aipm-check` executable: request JSON on stdin, response JSON on stdout. Exits with 2 if the request can't be parsed. |

## Design notes

- **Terminal states absorb events.** `published` and `rejected` ignore later events, so nothing is published twice and a rejection can't be undone. `run` records an ignored event in the trace as `InvalidTransition`.
- **Approval stores the exact candidate and snapshot.** `publish` must carry structurally equal values (`DecidableEq`, no hashing), and `checkAll` runs again at the publish time, so data that expires after approval gives `ExpiredAtPublish`.
- **Freshness covers every input in the checker's snapshot.** Python sends only the latest observation of each required key, the latest price of each held asset, and the cited inputs (`CheckerSnapshot.from_manifest`), so older history used for features doesn't count against freshness.

## Proofs (`Aipm/Proofs/`)

All machine-checked by `lake build`, with no `sorry`, no custom axioms and no `native_decide`. `Proofs/Axioms.lean` pins `#print axioms` for the headline theorems to `[propext, Classical.choice, Quot.sound]`, so the build fails if any of them ever depends on `sorryAx` or a new axiom. See [docs/lean_spec.md](../docs/lean_spec.md) for the properties in plain language.

| File | Theorems |
|---|---|
| `Proofs/Allocation.lean` | `noDup_iff`, `allocReasons_eq_nil_iff` (with `allocReasons_sound`, `allocReasons_complete`) |
| `Proofs/Freshness.lean` | `withinLimit_iff`, `stale_clauses_iff`, `freshReasons_eq_nil_iff` (with `freshReasons_sound`, `freshReasons_complete`) |
| `Proofs/Workflow.lean` | `checkAll_eq_nil_iff`, `Inv`, `approved_only_via_validate`, `published_only_via_publish`, `publish_requires_match`, `inv_init`, `step_preserves`, `reachable_inv`, `published_sound`, `foldl_step_reachable`, `run_published_sound` |
| `Proofs/Axioms.lean` | Axiom audit (`#guard_msgs` on `#print axioms`) |
