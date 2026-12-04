/-
Axiom audit. Each `#guard_msgs` pins the exact `#print axioms` output, so
`lake build` FAILS if a headline theorem ever depends on anything beyond
Lean's three standard axioms: for example `sorryAx` (an unfinished proof)
or a newly introduced `axiom`.
-/
import Aipm.Proofs.Workflow

/-- info: 'Aipm.published_sound' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aipm.published_sound

/-- info: 'Aipm.run_published_sound' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aipm.run_published_sound

/-- info: 'Aipm.reachable_inv' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aipm.reachable_inv

/-- info: 'Aipm.publish_requires_match' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aipm.publish_requires_match

/-- info: 'Aipm.allocReasons_eq_nil_iff' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aipm.allocReasons_eq_nil_iff

/-- info: 'Aipm.freshReasons_eq_nil_iff' depends on axioms: [propext, Classical.choice, Quot.sound] -/
#guard_msgs in
#print axioms Aipm.freshReasons_eq_nil_iff
