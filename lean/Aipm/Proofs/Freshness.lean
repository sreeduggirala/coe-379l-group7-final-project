/-
Soundness and completeness of the freshness/evidence checker:
`freshReasons cfg s c now = [] ↔ Fresh cfg s c now`.
-/
import Aipm.Freshness
import Aipm.Proofs.Allocation

namespace Aipm

theorem withinLimit_iff (cfg : Config) (now : Nat) (i : Input) :
    withinLimit cfg now i = true ↔ ∃ l, limitOf cfg i.cls = some l ∧ now - i.observed_at ≤ l := by
  unfold withinLimit
  cases limitOf cfg i.cls <;> simp

/-- The two stale-input clauses split the inputs by `isRequired || !isCited`;
together they cover every input, so both pass iff every input is in limit. -/
theorem stale_clauses_iff (cfg : Config) (s : Snapshot) (c : Candidate) (now : Nat) :
    ((s.inputs.filter (fun i => isRequired cfg i || !isCited c i)).all (withinLimit cfg now) = true ∧
     (s.inputs.filter (fun i => !isRequired cfg i && isCited c i)).all (withinLimit cfg now) = true) ↔
    ∀ i ∈ s.inputs, withinLimit cfg now i = true := by
  simp only [List.all_eq_true, List.mem_filter]
  constructor
  · rintro ⟨h1, h2⟩ i hi
    cases hr : isRequired cfg i <;> cases hc : isCited c i
    · exact h1 i ⟨hi, by simp [hr, hc]⟩
    · exact h2 i ⟨hi, by simp [hr, hc]⟩
    · exact h1 i ⟨hi, by simp [hr, hc]⟩
    · exact h1 i ⟨hi, by simp [hr, hc]⟩
  · intro h
    exact ⟨fun i hi => h i hi.1, fun i hi => h i hi.1⟩

theorem freshReasons_eq_nil_iff (cfg : Config) (s : Snapshot) (c : Candidate) (now : Nat) :
    freshReasons cfg s c now = [] ↔ Fresh cfg s c now := by
  unfold freshReasons
  simp only [List.append_eq_nil_iff, ite_nil_iff]
  have hstale := stale_clauses_iff cfg s c now
  simp only [withinLimit_iff] at hstale
  constructor
  · rintro ⟨⟨⟨⟨⟨h1, h2⟩, h3⟩, h4a⟩, h4b⟩, h5⟩
    have h4 := hstale.1 ⟨h4a, h4b⟩
    simp only [List.all_eq_true, List.any_eq_true, beq_iff_eq, decide_eq_true_eq,
      Bool.or_eq_true, Bool.not_eq_true', decide_eq_false_iff_not] at h1 h2 h3 h5
    refine ⟨h1, fun w hw hpos => ?_, h3, h4, h5⟩
    rcases h2 w hw with h | h
    · exact absurd hpos h
    · exact h
  · rintro ⟨h1, h2, h3, h4, h5⟩
    have ⟨h4a, h4b⟩ := hstale.2 h4
    refine ⟨⟨⟨⟨⟨?_, ?_⟩, ?_⟩, h4a⟩, h4b⟩, ?_⟩
    · simpa only [List.all_eq_true, List.any_eq_true, beq_iff_eq] using h1
    · simp only [List.all_eq_true, Bool.or_eq_true, Bool.not_eq_true', decide_eq_false_iff_not,
        List.any_eq_true, beq_iff_eq]
      intro w hw
      by_cases hpos : 0 < w.bps
      · exact Or.inr (h2 w hw hpos)
      · exact Or.inl hpos
    · simpa only [List.all_eq_true, decide_eq_true_eq] using h3
    · simpa only [List.all_eq_true, List.any_eq_true, beq_iff_eq] using h5

theorem freshReasons_sound {cfg : Config} {s : Snapshot} {c : Candidate} {now : Nat}
    (h : freshReasons cfg s c now = []) : Fresh cfg s c now :=
  (freshReasons_eq_nil_iff cfg s c now).1 h

theorem freshReasons_complete {cfg : Config} {s : Snapshot} {c : Candidate} {now : Nat}
    (h : Fresh cfg s c now) : freshReasons cfg s c now = [] :=
  (freshReasons_eq_nil_iff cfg s c now).2 h

end Aipm
