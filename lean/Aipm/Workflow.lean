/-
The workflow state machine:

  collecting ─collected→ analyzing ─analyzed→ validating ─validate→ approved ─publish→ published
        └──────────────── fail / failed check / out-of-order event ───────────────→ rejected

`step` is total: any event that is not allowed in the current state leads to
`rejected [InvalidTransition]`. `published` and `rejected` are terminal; later
events leave them unchanged (so nothing is ever published twice, and a
rejection cannot be undone).

Approval stores the exact candidate and snapshot. `publish` must carry the
same two values, and every rule is re-checked at publish time, so an approved
candidate cannot be released after its data expires.
-/
import Aipm.Allocation
import Aipm.Freshness

namespace Aipm
open Lean

/-- All rules, at time `now`. Empty iff the candidate may be approved/published. -/
def checkAll (cfg : Config) (s : Snapshot) (c : Candidate) (now : Nat) : List Reason :=
  allocReasons cfg c ++ freshReasons cfg s c now

def State.isTerminal : State → Bool
  | .published .. | .rejected .. => true
  | _ => false

def step (cfg : Config) : State → Event → State
  -- Terminal states absorb every event.
  | .published s c t, _ => .published s c t
  | .rejected rs, _ => .rejected rs
  -- An explicit failure (missing data, unparseable model output, ...).
  | _, .fail r => .rejected [r]
  -- The happy path.
  | .collecting, .collected s => .analyzing s
  | .analyzing s, .analyzed c => .validating s c
  | .validating s c, .validate now =>
      match checkAll cfg s c now with
      | [] => .approved s c now
      | rs => .rejected rs
  | .approved s c _, .publish c' s' now =>
      if c' = c ∧ s' = s then
        match checkAll cfg s c now with
        | [] => .published s c now
        | rs => .rejected (.ExpiredAtPublish :: rs)
      else
        .rejected ((if c' = c then [] else [.CandidateChanged]) ++
                   (if s' = s then [] else [.SnapshotChanged]))
  -- Anything else is out of order.
  | _, _ => .rejected [.InvalidTransition]

/-- States reachable from `collecting` by any sequence of events. -/
inductive Reachable (cfg : Config) : State → Prop
  | init : Reachable cfg .collecting
  | step {s : State} (e : Event) : Reachable cfg s → Reachable cfg (step cfg s e)

/-- One row of the checker's output trace. -/
structure TraceStep where
  event : String
  state : String
  reasons : List Reason
  deriving Repr, ToJson

/-- One step of `run`: apply `step` and append a trace row. An event sent to a
terminal state is recorded with `InvalidTransition` (and ignored by `step`). -/
def runStep (cfg : Config) (acc : State × List TraceStep) (e : Event) : State × List TraceStep :=
  let st' := step cfg acc.1 e
  let rs := if acc.1.isTerminal then [Reason.InvalidTransition] else st'.reasons
  (st', acc.2 ++ [{ event := e.name, state := st'.name, reasons := rs }])

/-- Run a whole event sequence from `collecting`, recording a trace. -/
def run (cfg : Config) (events : List Event) : State × List TraceStep :=
  events.foldl (runStep cfg) (State.collecting, [])

theorem foldl_runStep_fst (cfg : Config) (events : List Event) (acc : State × List TraceStep) :
    (events.foldl (runStep cfg) acc).1 = events.foldl (step cfg) acc.1 := by
  induction events generalizing acc with
  | nil => rfl
  | cons e es ih => simp only [List.foldl]; rw [ih]; rfl

/-- The executable's final state is exactly `step` folded over the events, so
every theorem about `step`/`Reachable` applies to what `aipm-check` outputs. -/
theorem run_fst (cfg : Config) (events : List Event) :
    (run cfg events).1 = events.foldl (step cfg) .collecting :=
  foldl_runStep_fst cfg events _

end Aipm
