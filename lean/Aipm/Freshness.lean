/-
Data freshness and evidence: the specification (`Fresh`, a `Prop`) and the
executable checker (`freshReasons`). PR 5 proves
`freshReasons cfg s c now = [] ↔ Fresh cfg s c now`.

Age is measured from each input's source timestamp (`observed_at`), never
from download time. The checker is fail-closed: an input whose freshness
class has no configured limit is treated as stale.
-/
import Aipm.Types

namespace Aipm

/-- The configured maximum age for a freshness class, if any. -/
def limitOf (cfg : Config) (cls : FreshnessClass) : Option Nat :=
  (cfg.limits.find? (fun l => l.cls == cls)).map (·.max_age_s)

/-- `i` is no older than its class limit at time `now` (and has a limit). -/
def withinLimit (cfg : Config) (now : Nat) (i : Input) : Bool :=
  match limitOf cfg i.cls with
  | some l => decide (now - i.observed_at ≤ l)
  | none => false

/-- The input key carrying an asset's closing price. -/
def priceKey (ticker : String) : String := "PRICE:" ++ ticker

/-- Specification: everything the checker needs to be true of the data. -/
structure Fresh (cfg : Config) (s : Snapshot) (c : Candidate) (now : Nat) : Prop where
  /-- Every required key has at least one input. -/
  present : ∀ k ∈ cfg.required_keys, ∃ i ∈ s.inputs, i.key = k
  /-- Every asset actually held has a price input (and so, by `in_limit`, a fresh one). -/
  priced : ∀ w ∈ c.weights, 0 < w.bps → ∃ i ∈ s.inputs, i.key = priceKey w.asset
  /-- No input is timestamped in the future. -/
  not_future : ∀ i ∈ s.inputs, i.observed_at ≤ now
  /-- Every input is within its class's limit. -/
  in_limit : ∀ i ∈ s.inputs, ∃ l, limitOf cfg i.cls = some l ∧ now - i.observed_at ≤ l
  /-- Every cited input is in the snapshot (and so, by `in_limit`, fresh). -/
  cited : ∀ e ∈ c.evidence, ∃ i ∈ s.inputs, i.id = e.input_id

def isCited (c : Candidate) (i : Input) : Bool :=
  c.evidence.any (fun e => e.input_id == i.id)

def isRequired (cfg : Config) (i : Input) : Bool :=
  cfg.required_keys.contains i.key

/-- Checker: violated rules, empty iff `Fresh`. A stale input is reported as
`StaleEvidence` when it is cited and optional, otherwise as `StaleInput`. -/
def freshReasons (cfg : Config) (s : Snapshot) (c : Candidate) (now : Nat) : List Reason :=
  (if cfg.required_keys.all (fun k => s.inputs.any (fun i => i.key == k)) then [] else [.MissingInput]) ++
  (if c.weights.all (fun w => !decide (0 < w.bps) || s.inputs.any (fun i => i.key == priceKey w.asset))
    then [] else [.UnpricedAsset]) ++
  (if s.inputs.all (fun i => decide (i.observed_at ≤ now)) then [] else [.FutureTimestamp]) ++
  (if (s.inputs.filter (fun i => isRequired cfg i || !isCited c i)).all (withinLimit cfg now)
    then [] else [.StaleInput]) ++
  (if (s.inputs.filter (fun i => !isRequired cfg i && isCited c i)).all (withinLimit cfg now)
    then [] else [.StaleEvidence]) ++
  (if c.evidence.all (fun e => s.inputs.any (fun i => i.id == e.input_id)) then [] else [.UnknownEvidence])

end Aipm
