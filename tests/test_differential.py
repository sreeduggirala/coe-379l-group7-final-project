"""Differential testing: the Lean `aipm-check` binary vs the Python oracle.

Hypothesis generates small configs, snapshots, candidates and event
sequences concentrated around every rule boundary (ages at limit-1/limit/
limit+1, future timestamps, weights near 0 and the total, duplicate and
unknown assets, present/absent citations, duplicate freshness limits) and
mutated workflows (tampered publish candidate/snapshot, dropped, swapped or
extra events, fail events, random sequences). Lean and the oracle were
written independently from the same spec; every example must produce an
identical CheckerResponse (final state, reasons in order, full trace).

Skipped when the Lean binary has not been built.
"""

from __future__ import annotations

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from aipm import oracle
from aipm.checker import checker_bin, run_checker
from aipm.models import (
    Candidate,
    CheckerConfig,
    CheckerInput,
    CheckerRequest,
    CheckerSnapshot,
    FreshnessLimit,
    Reason,
    analyzed,
    collected,
    fail,
    publish,
    validate,
)

pytestmark = pytest.mark.skipif(not checker_bin().exists(), reason="Lean checker not built")

NOW = 1_000_000
TICKERS = ["A", "B", "C"]
CLASSES = ["daily", "news", "weekly", "monthly", "quarterly", "reference"]
LIMITS = [0, 10, 100]
KEYS = [f"PRICE:{t}" for t in TICKERS] + ["FRED:X", "NEWS:FED"]
IDS = ["i1", "i2", "i3", "i4", "i5"]

# Offsets from NOW that straddle every configured limit and the future.
AGES = sorted({a + d for a in LIMITS for d in (-1, 0, 1)} | {-5, -1, 0, 1000})
OBSERVED = st.sampled_from([NOW - a for a in AGES])
TIMES = st.sampled_from([NOW, NOW - 1, NOW + 1, NOW + 9, NOW + 10, NOW + 11, NOW + 100, NOW + 1000])

configs = st.builds(
    CheckerConfig,
    universe=st.lists(st.sampled_from(TICKERS), unique=True, max_size=3),
    total_bps=st.sampled_from([0, 100, 10000]),
    limits=st.lists(
        st.builds(FreshnessLimit, cls=st.sampled_from(CLASSES), max_age_s=st.sampled_from(LIMITS)),
        max_size=5,  # may repeat a class (first wins) or omit one (fail closed)
    ),
    required_keys=st.lists(st.sampled_from(KEYS), unique=True, max_size=3),
)

inputs = st.builds(
    CheckerInput,
    id=st.sampled_from(IDS),
    key=st.sampled_from(KEYS),
    cls=st.sampled_from(CLASSES[:3]),
    observed_at=OBSERVED,
    sha256=st.sampled_from(["h1", "h2"]),
)

snapshots = st.builds(
    CheckerSnapshot,
    snapshot_id=st.sampled_from(["s1", "s2"]),
    inputs=st.lists(inputs, max_size=6),
)

BPS = st.one_of(
    st.sampled_from([-1, 0, 1, 50, 99, 100, 101, 5000, 9999, 10000, 10001]),
    st.integers(-200, 10200),
)

candidates = st.builds(
    lambda ws, ev, r: Candidate.model_validate(
        {
            "as_of": "2026-11-20",
            "weights": [{"asset": a, "bps": b} for a, b in ws],
            "rationale": r,
            "evidence": [{"input_id": i, "claim": "c"} for i in ev],
        }
    ),
    st.lists(st.tuples(st.sampled_from(TICKERS + ["Z"]), BPS), max_size=4),
    st.lists(st.sampled_from(IDS + ["missing"]), max_size=3),
    st.sampled_from(["r1", "r2"]),
)

reasons = st.sampled_from(list(Reason))


def random_event(draw):
    kind = draw(st.sampled_from(["collected", "analyzed", "validate", "publish", "fail"]))
    if kind == "collected":
        return collected(draw(snapshots))
    if kind == "analyzed":
        return analyzed(draw(candidates))
    if kind == "validate":
        return validate(draw(TIMES))
    if kind == "publish":
        return publish(draw(candidates), draw(snapshots), draw(TIMES))
    return fail(draw(reasons))


@st.composite
def coherent_worlds(draw):
    """A config, snapshot and candidate that mostly satisfy every rule, with
    inputs aged near the limit so validate/publish times straddle expiry."""
    cfg = CheckerConfig(
        universe=TICKERS,
        total_bps=10000,
        limits=[FreshnessLimit(cls=c, max_age_s=100) for c in CLASSES],
        required_keys=draw(st.lists(st.sampled_from(KEYS), unique=True, max_size=3)),
    )
    held = draw(st.lists(st.sampled_from(TICKERS), unique=True, max_size=3))
    weights = [(t, draw(st.sampled_from([0, 1, 1000, 3000, 3333, 3334]))) for t in held]
    needed = list(dict.fromkeys(cfg.required_keys + [f"PRICE:{t}" for t, b in weights if b > 0]))
    if needed and draw(st.booleans()):
        needed.pop(draw(st.integers(0, len(needed) - 1)))  # occasionally missing
    ages = st.sampled_from([0, 50, 90, 99, 100, 101])
    snap_inputs = [
        CheckerInput(id=f"i{n}", key=k, cls=draw(st.sampled_from(["daily", "news", "weekly"])),
                     observed_at=NOW - draw(ages), sha256="h")
        for n, k in enumerate(needed)
    ]
    snap_inputs += draw(st.lists(st.builds(
        CheckerInput, id=st.sampled_from(["o1", "o2"]), key=st.just("OPT:Y"), cls=st.just("news"),
        observed_at=st.sampled_from([NOW - 50, NOW - 101, NOW + 1]), sha256=st.just("h")), max_size=2))
    snap = CheckerSnapshot(snapshot_id="s", inputs=snap_inputs)
    cite_pool = [i.id for i in snap_inputs] + ["missing"]
    cited = draw(st.lists(st.sampled_from(cite_pool), max_size=3)) if cite_pool else []
    cand = Candidate.model_validate({
        "as_of": "2026-11-20",
        "weights": [{"asset": a, "bps": b} for a, b in weights],
        "rationale": "r",
        "evidence": [{"input_id": i, "claim": "c"} for i in cited],
    })
    return cfg, snap, cand


@st.composite
def random_worlds(draw):
    return draw(configs), draw(snapshots), draw(candidates)


@st.composite
def requests(draw):
    world = draw(st.sampled_from(["coherent", "coherent", "random"]))
    cfg, s, c = draw(coherent_worlds() if world == "coherent" else random_worlds())
    tv = draw(st.sampled_from([NOW, NOW, NOW + 1, NOW + 10]) if world == "coherent" else TIMES)
    tp = draw(st.sampled_from([tv, tv + 1, tv + 10, tv + 60, tv + 101]))
    pub_c, pub_s = c, s
    mode = draw(
        st.sampled_from(
            ["normal", "normal", "normal", "tamper_c", "tamper_s", "drop", "swap", "fail", "extra", "random"]
        )
    )
    if mode == "tamper_c":
        pub_c = c.model_copy(update={"rationale": c.rationale + " (edited)"}) if draw(st.booleans()) else draw(candidates)
    if mode == "tamper_s":
        pub_s = s.model_copy(update={"snapshot_id": s.snapshot_id + "'"}) if draw(st.booleans()) else draw(snapshots)
    events = [collected(s), analyzed(c), validate(tv), publish(pub_c, pub_s, tp)]
    if mode == "drop":
        events.pop(draw(st.integers(0, 3)))
    elif mode == "swap":
        i, j = draw(st.integers(0, 3)), draw(st.integers(0, 3))
        events[i], events[j] = events[j], events[i]
    elif mode == "fail":
        events.insert(draw(st.integers(0, 4)), fail(draw(reasons)))
    elif mode == "extra":
        events += [random_event(draw) for _ in range(draw(st.integers(1, 3)))]
    elif mode == "random":
        events = [random_event(draw) for _ in range(draw(st.integers(0, 6)))]
    event(f"world={world}")
    event(f"mode={mode}")
    return CheckerRequest(config=cfg, events=events)


@settings(
    max_examples=1000,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(req=requests())
def test_lean_matches_oracle(req):
    lean = run_checker(req).response
    ref = oracle.run(req)
    event(f"final={ref.final_state}")
    for r in ref.reasons:
        event(f"reason={r.value}")
    assert lean == ref, (
        f"\nrequest: {req.model_dump_json(by_alias=True)}\nlean:   {lean.model_dump_json()}\noracle: {ref.model_dump_json()}"
    )
