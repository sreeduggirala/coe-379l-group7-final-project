/-
Allocation validity: the specification (`ValidAlloc`, a `Prop`) and the
executable checker (`allocReasons`). PR 5 proves
`allocReasons cfg c = [] ↔ ValidAlloc cfg c`.

Weights are integer basis points: 10,000 bps = 100%. Cash is the
remainder `total_bps - Σ bps`, so it is never listed as an asset.
-/
import Aipm.Types

namespace Aipm

/-- Specification: what a publishable allocation must satisfy. -/
structure ValidAlloc (cfg : Config) (c : Candidate) : Prop where
  /-- Every asset is in the configured universe. -/
  known : ∀ w ∈ c.weights, w.asset ∈ cfg.assets
  /-- No asset appears twice. -/
  nodup : (c.weights.map (·.asset)).Nodup
  /-- Every weight is between 0 and 100%. -/
  nonneg : ∀ w ∈ c.weights, 0 ≤ w.bps
  le_total : ∀ w ∈ c.weights, w.bps ≤ (cfg.total_bps : Int)
  /-- Weights sum to at most 100%; the remainder is cash. -/
  sum_le : (c.weights.map (·.bps)).sum ≤ (cfg.total_bps : Int)

/-- Executable duplicate check (kept structural so it is easy to reason about). -/
def noDup : List String → Bool
  | [] => true
  | x :: xs => !xs.contains x && noDup xs

/-- Checker: the list of violated rules, empty iff the allocation is valid.
Each rule contributes at most one reason. -/
def allocReasons (cfg : Config) (c : Candidate) : List Reason :=
  (if c.weights.all (fun w => cfg.assets.contains w.asset) then [] else [.UnknownAsset]) ++
  (if noDup (c.weights.map (·.asset)) then [] else [.DuplicateAsset]) ++
  (if c.weights.all (fun w => decide (0 ≤ w.bps)) then [] else [.NegativeWeight]) ++
  (if c.weights.all (fun w => decide (w.bps ≤ (cfg.total_bps : Int))) then [] else [.WeightOver100]) ++
  (if decide ((c.weights.map (·.bps)).sum ≤ (cfg.total_bps : Int)) then [] else [.TotalOver100])

/-- Cash remainder in bps (may be negative for an invalid candidate). -/
def cashBps (cfg : Config) (c : Candidate) : Int :=
  (cfg.total_bps : Int) - (c.weights.map (·.bps)).sum

end Aipm
