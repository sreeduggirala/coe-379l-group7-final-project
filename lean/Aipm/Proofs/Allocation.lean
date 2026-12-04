/-
Soundness and completeness of the allocation checker:
`allocReasons cfg c = [] ↔ ValidAlloc cfg c`.
-/
import Aipm.Allocation

namespace Aipm

/-- A single checker clause contributes no reason iff its condition holds. -/
theorem ite_nil_iff {α : Type} {p : Prop} [Decidable p] {r : α} :
    (if p then ([] : List α) else [r]) = [] ↔ p := by
  by_cases h : p <;> simp [h]

theorem noDup_iff (l : List String) : noDup l = true ↔ l.Nodup := by
  induction l with
  | nil => simp [noDup]
  | cons x xs ih => simp [noDup, List.nodup_cons, ih]

theorem allocReasons_eq_nil_iff (cfg : Config) (c : Candidate) :
    allocReasons cfg c = [] ↔ ValidAlloc cfg c := by
  simp only [allocReasons, List.append_eq_nil_iff, ite_nil_iff, noDup_iff, List.all_eq_true,
    List.contains_iff_mem, decide_eq_true_eq]
  constructor
  · rintro ⟨⟨⟨⟨h1, h2⟩, h3⟩, h4⟩, h5⟩
    exact ⟨h1, h2, h3, h4, h5⟩
  · rintro ⟨h1, h2, h3, h4, h5⟩
    exact ⟨⟨⟨⟨h1, h2⟩, h3⟩, h4⟩, h5⟩

theorem allocReasons_sound {cfg : Config} {c : Candidate} (h : allocReasons cfg c = []) :
    ValidAlloc cfg c := (allocReasons_eq_nil_iff cfg c).1 h

theorem allocReasons_complete {cfg : Config} {c : Candidate} (h : ValidAlloc cfg c) :
    allocReasons cfg c = [] := (allocReasons_eq_nil_iff cfg c).2 h

end Aipm
