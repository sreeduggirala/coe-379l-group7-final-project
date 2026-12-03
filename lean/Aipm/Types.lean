/-
Data types shared with Python (`src/aipm/models.py`).

Field and constructor names match the JSON contract exactly, so the derived
`FromJson`/`ToJson` instances give the wire format with no hand-written glue:
structures become objects, nullary constructors become strings
(`"daily"`, `"MissingInput"`), and constructors with arguments are
externally tagged (`{"validate": {"now": 123}}`). Unknown JSON fields are
ignored. All times are Unix seconds (`Nat`); weights are `Int` so a
negative weight parses and is rejected by the checker, not the parser.
-/
import Lean.Data.Json

namespace Aipm
open Lean

/-- Why a run ended in `rejected`. Mirrors `aipm.models.Reason`. -/
inductive Reason where
  | MissingInput        -- a required key has no input in the snapshot
  | StaleInput          -- an input is older than its class limit
  | FutureTimestamp     -- an input's observed_at is after `now`
  | UnknownAsset        -- weight on an asset outside the universe
  | DuplicateAsset      -- the same asset appears twice
  | NegativeWeight      -- bps < 0
  | WeightOver100       -- one weight > total_bps
  | TotalOver100        -- sum of weights > total_bps
  | UnpricedAsset       -- a held asset has no price input in the snapshot
  | UnknownEvidence     -- cited input_id not in the snapshot
  | StaleEvidence       -- a cited (non-required) input is stale
  | MalformedCandidate  -- model output failed to parse (sent by Python as `fail`)
  | CandidateChanged    -- publish candidate differs from the approved one
  | SnapshotChanged     -- publish snapshot differs from the approved one
  | ExpiredAtPublish    -- valid at approval, invalid at publish time
  | InvalidTransition   -- event not allowed in the current state
  deriving Repr, DecidableEq, ToJson, FromJson

inductive FreshnessClass where
  | daily | news | weekly | monthly | quarterly | reference
  deriving Repr, DecidableEq, ToJson, FromJson

structure Weight where
  asset : String
  bps : Int
  deriving Repr, DecidableEq, ToJson, FromJson

structure Evidence where
  input_id : String
  claim : String
  deriving Repr, DecidableEq, ToJson, FromJson

/-- A model-proposed allocation. It carries no workflow state. -/
structure Candidate where
  as_of : String
  weights : List Weight
  rationale : String
  evidence : List Evidence
  deriving Repr, DecidableEq, ToJson, FromJson

/-- One observation. `key` names the series, `id` this observation of it. -/
structure Input where
  id : String
  key : String
  cls : FreshnessClass
  observed_at : Nat
  sha256 : String
  deriving Repr, DecidableEq, ToJson, FromJson

structure Snapshot where
  snapshot_id : String
  inputs : List Input
  deriving Repr, DecidableEq, ToJson, FromJson

structure FreshnessLimit where
  cls : FreshnessClass
  max_age_s : Nat
  deriving Repr, DecidableEq, ToJson, FromJson

/-- Checker configuration. The JSON key for `assets` is `"universe"`
(`universe` is a Lean keyword, so these two instances are hand-written). -/
structure Config where
  assets : List String
  total_bps : Nat
  limits : List FreshnessLimit
  required_keys : List String
  deriving Repr, DecidableEq

instance : FromJson Config where
  fromJson? j := do
    return { assets := ← j.getObjValAs? (List String) "universe"
             total_bps := ← j.getObjValAs? Nat "total_bps"
             limits := ← j.getObjValAs? (List FreshnessLimit) "limits"
             required_keys := ← j.getObjValAs? (List String) "required_keys" }

instance : ToJson Config where
  toJson c := Json.mkObj
    [("universe", toJson c.assets), ("total_bps", toJson c.total_bps), ("limits", toJson c.limits),
     ("required_keys", toJson c.required_keys)]

/-- Inputs to the state machine. The controller builds these; the model only
ever supplies the `Candidate` inside `analyzed`/`publish`. -/
inductive Event where
  | collected (snapshot : Snapshot)
  | analyzed (candidate : Candidate)
  | validate (now : Nat)
  | publish (candidate : Candidate) (snapshot : Snapshot) (now : Nat)
  | fail (reason : Reason)
  deriving Repr, ToJson, FromJson

/-- Workflow states. `approved` and `published` store the exact candidate and
snapshot that were checked, and the time of the check. -/
inductive State where
  | collecting
  | analyzing (snap : Snapshot)
  | validating (snap : Snapshot) (cand : Candidate)
  | approved (snap : Snapshot) (cand : Candidate) (at_ : Nat)
  | published (snap : Snapshot) (cand : Candidate) (at_ : Nat)
  | rejected (reasons : List Reason)
  deriving Repr

def Event.name : Event → String
  | .collected .. => "collected"
  | .analyzed .. => "analyzed"
  | .validate .. => "validate"
  | .publish .. => "publish"
  | .fail .. => "fail"

def State.name : State → String
  | .collecting => "collecting"
  | .analyzing .. => "analyzing"
  | .validating .. => "validating"
  | .approved .. => "approved"
  | .published .. => "published"
  | .rejected .. => "rejected"

def State.reasons : State → List Reason
  | .rejected rs => rs
  | _ => []

end Aipm
