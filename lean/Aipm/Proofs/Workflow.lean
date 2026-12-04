/-
Safety of the workflow state machine.

Main results:
* `checkAll_eq_nil_iff`: the combined checker accepts iff the allocation is
  valid and the data is fresh.
* `approved_only_via_validate`, `published_only_via_publish`,
  `publish_requires_match`: the only ways into `approved`/`published`.
* `inv_init`, `step_preserves`, `reachable_inv`: the invariant `Inv` holds
  initially and is preserved by every transition (any event, including
  adversarial ones), hence holds in every reachable state.
* `published_sound`: every reachable `published` state carries a valid
  allocation whose data was fresh at publication time.
* `run_published_sound`: the same guarantee for the output of `aipm-check`.
-/
import Aipm.Workflow
import Aipm.Proofs.Allocation
import Aipm.Proofs.Freshness

namespace Aipm

theorem checkAll_eq_nil_iff (cfg : Config) (s : Snapshot) (c : Candidate) (now : Nat) :
    checkAll cfg s c now = [] ↔ ValidAlloc cfg c ∧ Fresh cfg s c now := by
  simp only [checkAll, List.append_eq_nil_iff, allocReasons_eq_nil_iff, freshReasons_eq_nil_iff]

/-- The safety invariant: an approved or published state carries a valid
allocation whose data is fresh at the state's recorded time. -/
def Inv (cfg : Config) : State → Prop
  | .approved s c t => ValidAlloc cfg c ∧ Fresh cfg s c t
  | .published s c t => ValidAlloc cfg c ∧ Fresh cfg s c t
  | _ => True

/-- The only way to reach `approved` is a `validate` event, from `validating`
with the same candidate and snapshot, when every check passes at that time. -/
theorem approved_only_via_validate {cfg : Config} {st : State} {e : Event}
    {s : Snapshot} {c : Candidate} {t : Nat} (h : step cfg st e = .approved s c t) :
    st = .validating s c ∧ e = .validate t ∧ checkAll cfg s c t = [] := by
  cases st <;> cases e <;> simp only [step, reduceCtorEq] at h
  case validating.validate s0 c0 now =>
    split at h
    · next hc => cases h; exact ⟨rfl, rfl, hc⟩
    · cases h
  case approved.publish s0 c0 t0 c' s' now =>
    split at h
    · split at h <;> cases h
    · cases h

/-- The only ways to be `published` after a step: it already was (terminal
states absorb events), or the step was a `publish` of exactly the approved
candidate and snapshot, and every check passed again at publish time. -/
theorem published_only_via_publish {cfg : Config} {st : State} {e : Event}
    {s : Snapshot} {c : Candidate} {t : Nat} (h : step cfg st e = .published s c t) :
    st = .published s c t ∨
      (∃ t0, st = .approved s c t0 ∧ e = .publish c s t ∧ checkAll cfg s c t = []) := by
  cases st <;> cases e <;> simp only [step, reduceCtorEq] at h
  all_goals first
    | (cases h; exact Or.inl rfl)
    | skip
  case validating.validate s0 c0 now =>
    split at h <;> cases h
  case approved.publish s0 c0 t0 c' s' now =>
    split at h
    · next hm =>
      obtain ⟨rfl, rfl⟩ := hm
      split at h
      · next hc => cases h; exact Or.inr ⟨t0, rfl, rfl, hc⟩
      · cases h
    · cases h

/-- Publishing from `approved` succeeds only with the exact approved candidate
and snapshot: changing either one after approval can never be published. -/
theorem publish_requires_match {cfg : Config} {s s' s2 : Snapshot} {c c' c2 : Candidate}
    {t now t2 : Nat} (h : step cfg (.approved s c t) (.publish c' s' now) = .published s2 c2 t2) :
    c' = c ∧ s' = s ∧ s2 = s ∧ c2 = c ∧ t2 = now := by
  simp only [step] at h
  split at h
  · next hm =>
    obtain ⟨rfl, rfl⟩ := hm
    split at h
    · cases h; exact ⟨rfl, rfl, rfl, rfl, rfl⟩
    · cases h
  · cases h

theorem inv_init (cfg : Config) : Inv cfg .collecting := trivial

/-- Every transition preserves the invariant, whatever the event. -/
theorem step_preserves (cfg : Config) (st : State) (e : Event) (h : Inv cfg st) :
    Inv cfg (step cfg st e) := by
  generalize hr : step cfg st e = r
  cases r with
  | approved s c t =>
    have ⟨_, _, hc⟩ := approved_only_via_validate hr
    exact (checkAll_eq_nil_iff cfg s c t).1 hc
  | published s c t =>
    rcases published_only_via_publish hr with rfl | ⟨_, _, _, hc⟩
    · exact h
    · exact (checkAll_eq_nil_iff cfg s c t).1 hc
  | _ => trivial

theorem reachable_inv {cfg : Config} {st : State} (h : Reachable cfg st) : Inv cfg st := by
  induction h with
  | init => exact inv_init cfg
  | step e _ ih => exact step_preserves cfg _ e ih

/-- **Safety.** Every reachable published state carries a valid allocation
(known assets, no duplicates, each weight in [0, 100%], total ≤ 100%) whose
data was present and fresh at the time it was published. -/
theorem published_sound {cfg : Config} {s : Snapshot} {c : Candidate} {t : Nat}
    (h : Reachable cfg (.published s c t)) : ValidAlloc cfg c ∧ Fresh cfg s c t :=
  reachable_inv h

theorem foldl_step_reachable (cfg : Config) (es : List Event) {st : State}
    (h : Reachable cfg st) : Reachable cfg (es.foldl (step cfg) st) := by
  induction es generalizing st with
  | nil => exact h
  | cons e es ih => exact ih (Reachable.step e h)

/-- The same guarantee for the executable: if `aipm-check` ends in
`published`, the published allocation is valid and its data was fresh at
publication time, for any sequence of events. -/
theorem run_published_sound {cfg : Config} {es : List Event} {s : Snapshot} {c : Candidate}
    {t : Nat} (h : (run cfg es).1 = .published s c t) : ValidAlloc cfg c ∧ Fresh cfg s c t := by
  rw [run_fst] at h
  have hr := foldl_step_reachable cfg es (Reachable.init (cfg := cfg))
  rw [h] at hr
  exact published_sound hr

end Aipm
