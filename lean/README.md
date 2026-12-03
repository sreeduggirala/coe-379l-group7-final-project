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
- **Freshness covers every input in the checker's snapshot.** Python sends only the latest observation of each required key plus the cited inputs (`CheckerSnapshot.from_manifest`), so older history used for features doesn't count against freshness.

## PR 5: proofs to add in `Aipm/Proofs/`

1. `allocReasons_eq_nil_iff : allocReasons cfg c = [] ↔ ValidAlloc cfg c` (soundness and completeness). This needs `noDup l = true ↔ l.Nodup`, using `List.nodup_cons`.
2. `freshReasons_eq_nil_iff : freshReasons cfg s c now = [] ↔ Fresh cfg s c now`. The two stale-input filters together cover every input: split on `isRequired cfg i || !isCited c i`.
3. `checkAll_eq_nil_iff`, which combines 1 and 2.
4. `Inv`: `approved s c t` and `published s c t` both satisfy `ValidAlloc cfg c ∧ Fresh cfg s c t`.
5. `inv_init`, `step_preserves`, and `reachable_inv` (by induction on `Reachable`).
6. `published_sound : Reachable cfg (.published s c t) → ValidAlloc cfg c ∧ Fresh cfg s c t`.
7. `publish_requires_match`: if `step cfg (.approved s c t) (.publish c' s' now) = .published ..` then `c' = c ∧ s' = s`.
8. `approved_only_via_validate` and `published_only_via_publish`.
9. A corollary combining `run_fst` and `reachable_inv`: if `aipm-check` outputs `published`, the allocation is valid and fresh at publish time.
