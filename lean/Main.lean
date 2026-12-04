/-
`aipm-check`: reads a CheckerRequest (JSON) on stdin, runs the state machine,
and writes a CheckerResponse (JSON) on stdout. See `src/aipm/models.py`.

Exit codes: 0 = response written (published or rejected),
            2 = the request itself could not be parsed (integration error;
                the Python bridge treats this as a rejection).
-/
import Aipm

open Lean Aipm

structure Request where
  config : Config
  events : List Event
  deriving FromJson

structure Response where
  final_state : String
  reasons : List Reason
  trace : List TraceStep
  deriving ToJson

partial def readAll (h : IO.FS.Stream) (acc : String := "") : IO String := do
  let line ← h.getLine
  if line.isEmpty then return acc else readAll h (acc ++ line)

def main : IO UInt32 := do
  let input ← readAll (← IO.getStdin)
  match Json.parse input >>= fromJson? (α := Request) with
  | .error err =>
    IO.eprintln s!"aipm-check: invalid request: {err}"
    return 2
  | .ok req =>
    let (st, trace) := run req.config req.events
    let resp : Response := { final_state := st.name, reasons := st.reasons, trace := trace }
    IO.println (toJson resp).compress
    return 0
