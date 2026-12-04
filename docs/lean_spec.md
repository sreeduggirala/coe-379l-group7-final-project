# Formal specification and guarantees

The Lean 4 checker in [`lean/`](../lean) decides every workflow transition. The model only ever supplies a `Candidate` (weights, rationale, evidence) and cannot approve or publish anything itself. Every theorem below is machine-checked by `lake build`, with no `sorry`, no custom axioms and no `native_decide`.

## The state machine

```
collecting ─collected→ analyzing ─analyzed→ validating ─validate(now)→ approved ─publish(c, s, now)→ published
     └──────────── fail · failed check · out-of-order event · changed candidate/snapshot ───────────→ rejected
```

- `step` (`Aipm/Workflow.lean`) is total: every (state, event) pair has a defined result.
- `published` and `rejected` are terminal and absorb any later event.
- `approved` stores the exact candidate and snapshot that were checked.

## Safety properties

**1. Allocation validity.** Every published allocation contains only allowed assets, each at most once, with each weight between 0 and 100% and a total of at most 100%. The remainder is cash. Weights are integer basis points (10,000 = 100%), so no floating-point rounding is involved.

| Theorem | File | Statement |
|---|---|---|
| `ValidAlloc` | `Aipm/Allocation.lean` | The rule, as a `Prop` |
| `allocReasons_eq_nil_iff` | `Aipm/Proofs/Allocation.lean` | The executable checker accepts **iff** `ValidAlloc` holds: it is sound (never accepts an invalid allocation) and complete (never rejects a valid one) |

**2. Data freshness.** An allocation can be published only if, at publication time:
- every required input is present
- every held asset has a price
- no input is timestamped in the future
- every input is within its class's age limit (4 days for daily prices, 7 for news, 45 for monthly macro, …)
- every cited input is in the snapshot

Age is measured from the source's own timestamp, and a class with no configured limit counts as stale (fail-closed).

| Theorem | File | Statement |
|---|---|---|
| `Fresh` | `Aipm/Freshness.lean` | The rule, as a `Prop` |
| `freshReasons_eq_nil_iff` | `Aipm/Proofs/Freshness.lean` | The executable checker accepts **iff** `Fresh` holds |

**3. Workflow integrity.** Publication requires approval of the exact candidate and data snapshot being published. Changing either one invalidates the approval, and all checks run again at publish time, so an approved candidate cannot be released after its data expires.

| Theorem | File | Statement |
|---|---|---|
| `approved_only_via_validate` | `Aipm/Proofs/Workflow.lean` | The only way into `approved` is a `validate` event from `validating`, with every check passing at that time |
| `published_only_via_publish` | same | The only way into `published` is a `publish` of the approved candidate and snapshot, with every check passing again at publish time |
| `publish_requires_match` | same | From `approved s c`, publishing any other candidate or snapshot never reaches `published` |

**4. Invariant and end-to-end soundness.** These tie the three properties together for every reachable state and for the actual executable.

| Theorem | File | Statement |
|---|---|---|
| `Inv` | `Aipm/Proofs/Workflow.lean` | `approved` and `published` states carry `ValidAlloc ∧ Fresh` at their recorded time |
| `inv_init`, `step_preserves` | same | `Inv` holds initially and is preserved by **every** transition, including adversarial or out-of-order events |
| `reachable_inv` | same | `Inv` holds in every state reachable from `collecting` |
| `published_sound` | same | **Every reachable published state has a valid allocation whose data was fresh when it was published** |
| `run_fst` | `Aipm/Workflow.lean` | The `aipm-check` executable's final state is exactly `step` folded over the input events |
| `run_published_sound` | `Aipm/Proofs/Workflow.lean` | If `aipm-check` outputs `published`, for any event sequence, the published allocation is valid and fresh |

**Axiom audit.** `Aipm/Proofs/Axioms.lean` pins the `#print axioms` output of the headline theorems to Lean's standard `[propext, Classical.choice, Quot.sound]`. If any of them ever depends on `sorryAx` or a new axiom, the build fails.

**Executable tests.** `Aipm/Tests.lean` has `#guard` checks that run on every build: one per rejection reason, plus edge cases that must be accepted. The Python suite also checks that `aipm-check`'s JSON output matches `tests/fixtures/expected.json`.

## Trusted computing base and assumptions

The proofs cover the Lean logic. The end-to-end guarantee also relies on the following, which are **not** proved:

1. **JSON glue.** The derived `FromJson`/`ToJson` instances, the hand-written `Config` instance (`"universe"` ↔ `assets`), and `Main.lean`'s stdin/stdout handling correctly translate between JSON and Lean values.
2. **Trusted timestamps.** Python supplies each input's true source timestamp (`observed_at`) and the true current time (`now`). Freshness is only as good as these values.
3. **The real snapshot.** The `CheckerSnapshot` that Python sends contains the inputs the model actually saw. That is the latest observation of each required key, the latest price of each held asset, and every cited input.
4. **The controller builds the events.** The Python controller, not the model, constructs the event sequence, and it publishes only when `aipm-check` returns `published`. The model's output reaches Lean only as the `Candidate` inside `analyzed`/`publish`.
5. **The toolchain.** The Lean kernel and compiler, and the C toolchain that builds `aipm-check`, are trusted.
