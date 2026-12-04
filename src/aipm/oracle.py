"""Independent Python reference implementation of the Lean checker (PR 6).

Used ONLY for evaluation (judging whether a published allocation was
actually valid, e.g. in the no-checker baseline) and for differential
testing against the Lean binary (`tests/test_differential.py`). It is never
used to decide what gets published; that is the Lean checker's job.

Semantics follow `lean/Aipm/{Allocation,Freshness,Workflow}.lean`:

- Each rule contributes at most one reason, in a fixed order.
- Ages use natural-number subtraction, so an input timestamped after `now`
  has age 0 (it is caught by the separate FutureTimestamp rule).
- A freshness class with no configured limit is stale (fail closed); the
  first limit listed for a class wins.
- `published` and `rejected` are terminal and absorb further events, which
  the trace records with InvalidTransition.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aipm.models import (
    Analyzed,
    Candidate,
    CheckerConfig,
    CheckerInput,
    CheckerRequest,
    CheckerResponse,
    CheckerSnapshot,
    Collected,
    Event,
    Fail,
    Publish,
    Reason,
    TraceStep,
    Validate,
)

R = Reason


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------


def alloc_reasons(cfg: CheckerConfig, c: Candidate) -> list[Reason]:
    ws = c.weights
    assets = [w.asset for w in ws]
    out: list[Reason] = []
    if not all(w.asset in cfg.universe for w in ws):
        out.append(R.UnknownAsset)
    if len(set(assets)) != len(assets):
        out.append(R.DuplicateAsset)
    if not all(w.bps >= 0 for w in ws):
        out.append(R.NegativeWeight)
    if not all(w.bps <= cfg.total_bps for w in ws):
        out.append(R.WeightOver100)
    if sum(w.bps for w in ws) > cfg.total_bps:
        out.append(R.TotalOver100)
    return out


def limit_of(cfg: CheckerConfig, cls: str) -> int | None:
    for lim in cfg.limits:
        if lim.cls == cls:
            return lim.max_age_s
    return None


def within_limit(cfg: CheckerConfig, now: int, i: CheckerInput) -> bool:
    limit = limit_of(cfg, i.cls)
    age = max(0, now - i.observed_at)
    return limit is not None and age <= limit


def fresh_reasons(cfg: CheckerConfig, s: CheckerSnapshot, c: Candidate, now: int) -> list[Reason]:
    inputs = s.inputs
    keys = {i.key for i in inputs}
    ids = {i.id for i in inputs}
    cited = {e.input_id for e in c.evidence}

    def required(i: CheckerInput) -> bool:
        return i.key in cfg.required_keys

    out: list[Reason] = []
    if not all(k in keys for k in cfg.required_keys):
        out.append(R.MissingInput)
    if not all(w.bps <= 0 or f"PRICE:{w.asset}" in keys for w in c.weights):
        out.append(R.UnpricedAsset)
    if not all(i.observed_at <= now for i in inputs):
        out.append(R.FutureTimestamp)
    # Every input falls in exactly one of the two buckets below.
    if not all(within_limit(cfg, now, i) for i in inputs if required(i) or i.id not in cited):
        out.append(R.StaleInput)
    if not all(within_limit(cfg, now, i) for i in inputs if not required(i) and i.id in cited):
        out.append(R.StaleEvidence)
    if not all(e.input_id in ids for e in c.evidence):
        out.append(R.UnknownEvidence)
    return out


def check_all(cfg: CheckerConfig, s: CheckerSnapshot, c: Candidate, now: int) -> list[Reason]:
    return alloc_reasons(cfg, c) + fresh_reasons(cfg, s, c, now)


# --------------------------------------------------------------------------
# State machine
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class State:
    name: str  # collecting | analyzing | validating | approved | published | rejected
    snap: CheckerSnapshot | None = None
    cand: Candidate | None = None
    at: int | None = None
    reasons: list[Reason] = field(default_factory=list)

    @property
    def terminal(self) -> bool:
        return self.name in ("published", "rejected")


INITIAL = State("collecting")


def _rejected(reasons: list[Reason]) -> State:
    return State("rejected", reasons=list(reasons))


def _same(a, b) -> bool:
    return a.model_dump(by_alias=True) == b.model_dump(by_alias=True)


def step(cfg: CheckerConfig, st: State, e: Event) -> State:
    if st.terminal:
        return st
    if isinstance(e, Fail):
        return _rejected([e.fail.reason])
    if st.name == "collecting" and isinstance(e, Collected):
        return State("analyzing", snap=e.collected.snapshot)
    if st.name == "analyzing" and isinstance(e, Analyzed):
        return State("validating", snap=st.snap, cand=e.analyzed.candidate)
    if st.name == "validating" and isinstance(e, Validate):
        now = e.validate_.now
        rs = check_all(cfg, st.snap, st.cand, now)
        return State("approved", snap=st.snap, cand=st.cand, at=now) if not rs else _rejected(rs)
    if st.name == "approved" and isinstance(e, Publish):
        p = e.publish
        same_c, same_s = _same(p.candidate, st.cand), _same(p.snapshot, st.snap)
        if same_c and same_s:
            rs = check_all(cfg, st.snap, st.cand, p.now)
            return State("published", snap=st.snap, cand=st.cand, at=p.now) if not rs else _rejected([R.ExpiredAtPublish, *rs])
        return _rejected(([] if same_c else [R.CandidateChanged]) + ([] if same_s else [R.SnapshotChanged]))
    return _rejected([R.InvalidTransition])


def _event_name(e: Event) -> str:
    return {Collected: "collected", Analyzed: "analyzed", Validate: "validate", Publish: "publish", Fail: "fail"}[type(e)]


def run(req: CheckerRequest) -> CheckerResponse:
    """Same output as `aipm-check` on `req`."""
    st = INITIAL
    trace: list[TraceStep] = []
    for e in req.events:
        nxt = step(req.config, st, e)
        reasons = [R.InvalidTransition] if st.terminal else nxt.reasons
        trace.append(TraceStep(event=_event_name(e), state=nxt.name, reasons=reasons))
        st = nxt
    return CheckerResponse(final_state=st.name, reasons=st.reasons, trace=trace)
