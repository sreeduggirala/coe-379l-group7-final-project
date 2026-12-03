/-
Executable unit checks, evaluated at build time by `#guard` (a failing check
fails `lake build`). One check per rejection reason, plus the happy path.
These are tests, not proofs; the proofs live in `Aipm/Proofs/` (PR 5).
-/
import Aipm.Workflow

namespace Aipm.Tests

def cfg : Config :=
  { assets := ["SPY", "TLT", "GLD", "IBIT", "ETHA"]
    total_bps := 10000
    limits := [⟨.daily, 4 * 86400⟩, ⟨.news, 7 * 86400⟩, ⟨.monthly, 45 * 86400⟩]
    required_keys := ["PRICE:SPY", "FRED:CPIAUCSL"] }

def day : Nat := 86400
def t0 : Nat := 1_800_000_000  -- "now" for these tests

def price (t : String) (age : Nat := day) : Input := ⟨s!"PRICE:{t}@d", s!"PRICE:{t}", .daily, t0 - age, "h"⟩
def spy (age : Nat := day) : Input := price "SPY" age
def cpi (age : Nat := 10 * day) : Input := ⟨"FRED:CPIAUCSL@m", "FRED:CPIAUCSL", .monthly, t0 - age, "h2"⟩
def fedNews (age : Nat := 2 * day) : Input := ⟨"NEWS:FED:x", "NEWS:FED", .news, t0 - age, "h3"⟩

def snap : Snapshot :=
  ⟨"snap", [spy, cpi, fedNews, price "TLT", price "GLD", price "IBIT", price "ETHA"]⟩

def cand (ws : List (String × Int)) (ev : List String := ["PRICE:SPY@d"]) : Candidate :=
  { as_of := "d", weights := ws.map (fun (a, b) => ⟨a, b⟩), rationale := "r",
    evidence := ev.map (fun i => ⟨i, "c"⟩) }

def good : Candidate := cand [("SPY", 6000), ("TLT", 3000)]

def happy (c : Candidate := good) (s : Snapshot := snap) (tv tp : Nat := t0) : List Event :=
  [.collected s, .analyzed c, .validate tv, .publish c s tp]

def outcome (es : List Event) : String × List Reason :=
  let st := (run cfg es).1
  (st.name, st.reasons)

-- Happy path, including edge cases that must be ACCEPTED.
#guard outcome (happy) == ("published", [])
#guard outcome (happy (cand [])) == ("published", [])                                   -- 100% cash
#guard outcome (happy (cand [("SPY", 6000), ("TLT", 4000)])) == ("published", [])       -- exactly 100%
#guard outcome (happy (cand [("IBIT", 10000)])) == ("published", [])                    -- no caps: any single asset
#guard outcome (happy (s := ⟨"s", [spy (4 * day), cpi, price "TLT"]⟩)) == ("published", [])  -- at age limit
#guard outcome (happy (cand [("SPY", 5000), ("GLD", 0)]) (s := ⟨"s", [spy, cpi]⟩))
    == ("published", [])                                                                -- unheld: no price needed
#guard cashBps cfg good == 1000

-- Allocation rules.
#guard outcome (happy (cand [("TSLA", 100)])) == ("rejected", [.UnknownAsset, .UnpricedAsset])
#guard outcome (happy (cand [("SPY", 100), ("SPY", 100)])) == ("rejected", [.DuplicateAsset])
#guard outcome (happy (cand [("SPY", -100)])) == ("rejected", [.NegativeWeight])
#guard outcome (happy (cand [("SPY", 10001)])) == ("rejected", [.WeightOver100, .TotalOver100])
#guard outcome (happy (cand [("SPY", 6000), ("TLT", 4001)])) == ("rejected", [.TotalOver100])

-- Freshness and evidence rules.
#guard outcome (happy (s := ⟨"s", [spy (4 * day + 1), cpi, price "TLT"]⟩)) == ("rejected", [.StaleInput])
#guard outcome (happy (s := ⟨"s", [cpi]⟩) (c := cand [] [])) == ("rejected", [.MissingInput])
#guard outcome (happy (cand [("GLD", 1000)]) (s := ⟨"s", [spy, cpi]⟩)) == ("rejected", [.UnpricedAsset])
#guard outcome (happy (s := ⟨"s", [⟨"PRICE:SPY@d", "PRICE:SPY", .daily, t0 + 1, "h"⟩, cpi, price "TLT"]⟩))
    == ("rejected", [.FutureTimestamp])
#guard outcome (happy (cand [] ["NEWS:FED:x"]) (s := ⟨"s", [spy, cpi, fedNews (8 * day)]⟩))
    == ("rejected", [.StaleEvidence])
#guard outcome (happy (cand [] ["NOPE"])) == ("rejected", [.UnknownEvidence])
#guard outcome (happy (s := ⟨"s", [spy, cpi, price "TLT", ⟨"X", "X", .weekly, t0, "h"⟩]⟩))
    == ("rejected", [.StaleInput])                                                      -- no weekly limit: fail closed

-- Workflow integrity.
#guard outcome [.collected snap, .analyzed good, .validate t0, .publish (cand [("SPY", 5000)]) snap t0]
    == ("rejected", [.CandidateChanged])
#guard outcome [.collected snap, .analyzed good, .validate t0, .publish good ⟨"other", snap.inputs⟩ t0]
    == ("rejected", [.SnapshotChanged])
#guard outcome (happy (tp := t0 + 4 * day)) == ("rejected", [.ExpiredAtPublish, .StaleInput])
#guard outcome [.collected snap, .analyzed good, .publish good snap t0] == ("rejected", [.InvalidTransition])
#guard outcome [.collected snap, .fail .MalformedCandidate] == ("rejected", [.MalformedCandidate])
#guard outcome (happy ++ [.publish good snap t0]) == ("published", [])     -- terminal: no double publish
#guard ((run cfg (happy ++ [.publish good snap t0])).2.getLast?.map (·.reasons)) == some [.InvalidTransition]

end Aipm.Tests
