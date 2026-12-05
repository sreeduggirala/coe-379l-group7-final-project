"""Evaluation over model runs (eval/model_runs.py): collect, runs, ablation,
labels. Runs are produced offline by the real controller (MCP servers over
stdio, real Lean binary) driven by the scripted fake model, against a copy of
the synthetic tests/fixtures/snapshot_small snapshot."""

import csv
import importlib.util
import json
import math
import shutil
from pathlib import Path

import pytest
from fakes import MANIFEST, SNAP, ScriptedLLM, candidate_json, needs_lean

ROOT = Path(__file__).parents[1]


def _load_module(name: str):
    spec = importlib.util.spec_from_file_location(f"aipm_eval_{name}", ROOT / "eval" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RUN_EVAL = _load_module("run_eval")
MR = RUN_EVAL.model_runs  # the same module object run_eval uses


def _latest(key: str) -> str:
    return max((i for i in MANIFEST.inputs if i.key == key), key=lambda i: i.observed_at).id


SPY_ID, CPI_ID, FED_ID = _latest("PRICE:SPY"), _latest("FRED:CPIAUCSL"), _latest("NEWS:FED")


def numeric_candidate() -> str:
    """Valid candidate whose evidence states one correct number (SPY's close
    from the snapshot) and one wrong one (CPI 999.9)."""
    close = MR.value_index(str(SNAP))[SPY_ID]
    return json.dumps({
        "as_of": "2026-11-20",
        "weights": [{"asset": "SPY", "bps": 5000}, {"asset": "TLT", "bps": 3000}, {"asset": "GLD", "bps": 500}],
        "rationale": "Synthetic.",
        "evidence": [
            {"input_id": SPY_ID, "claim": f"SPY closed at {close[0]:.2f} on 2026-11-20."},
            {"input_id": CPI_ID, "claim": "CPI printed 999.9 in October."},
            {"input_id": FED_ID, "claim": "The Fed held rates."},
        ],
    })


INVALID = candidate_json({"SPY": 6000, "TLT": 5000})  # TotalOver100
SCRIPTS = {
    "checker": [["ok", numeric_candidate()], ["ok", INVALID]],  # rep 1 valid, rep 2 invalid
    "baseline": [["ok", INVALID]],
    "prices": [[[("prices__list_assets", {"group": "crypto"})], "ok", candidate_json({"SPY": 5000})]],
    "prices_macro": [["ok", "not json", "still not json"]],  # malformed twice
}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("evalruns")
    snaps = root / "snapshots"
    shutil.copytree(SNAP, snaps / "2026-11-20")
    runs = root / "runs"
    used = {a: 0 for a in SCRIPTS}

    def factory(arm, snap):
        script = SCRIPTS[arm.name][used[arm.name]]
        used[arm.name] += 1
        return ScriptedLLM(*script)

    snap_dir = snaps / "2026-11-20"
    counts = MR.collect([snap_dir], arms=["baseline", "prices", "prices_macro"], reps=1, runs_dir=runs,
                        llm_factory=factory, log=lambda s: None)
    counts2 = MR.collect([snap_dir], arms=["checker"], reps=2, runs_dir=runs, llm_factory=factory, log=lambda s: None)
    return {"root": root, "snap": snap_dir, "runs": runs, "counts": (counts, counts2), "results": root / "results",
            "labels": root / "labels"}


# --------------------------------------------------------------------------
# collect
# --------------------------------------------------------------------------


@needs_lean
def test_collect_writes_one_record_per_run(world):
    c1, c2 = world["counts"]
    assert c1 == {"ok": 3} and c2 == {"ok": 2}
    for arm, n in {"checker": 2, "baseline": 1, "prices": 1, "prices_macro": 1}.items():
        assert len(list((world["runs"] / arm / "2026-11-20").glob("*.json"))) == n


@needs_lean
def test_collect_is_resumable(world):
    def boom(arm, snap):
        raise AssertionError("must not call the model for runs that already exist")

    counts = MR.collect([world["snap"]], arms=list(MR.ARMS), reps=1, runs_dir=world["runs"], llm_factory=boom,
                        log=lambda s: None)
    assert counts == {"skipped": 4}


def test_collect_records_failures_and_continues(tmp_path):
    class Broken:
        model = "broken"

        def chat(self, *a, **k):
            raise RuntimeError("endpoint down")

    counts = MR.collect([SNAP], arms=["baseline"], reps=2, runs_dir=tmp_path, llm_factory=lambda a, s: Broken(),
                        log=lambda s: None)
    assert counts == {"failed": 2}
    fails = MR.load_failures(tmp_path)
    assert len(fails) == 2 and fails[0]["arm"] == "baseline" and "endpoint down" in fails[0]["error"]


def test_collect_rejects_unknown_arm(tmp_path):
    with pytest.raises(ValueError):
        MR.collect([SNAP], arms=["nope"], runs_dir=tmp_path, llm_factory=lambda a, s: None)


def test_collect_cli_without_snapshots_exits_2(tmp_path):
    assert RUN_EVAL.main(["collect", "--snapshots-root", str(tmp_path)]) == 2


# --------------------------------------------------------------------------
# runs: E1 + E3
# --------------------------------------------------------------------------


@needs_lean
def test_runs_numbers(world):
    out = MR.cmd_runs(world["runs"], world["results"])
    rows = {(r["arm"], r["final_state"], r["reasons"]): r for r in out["rows"]}
    by_arm = {}
    for r in out["rows"]:
        by_arm.setdefault(r["arm"], []).append(r)

    # E1: the baseline published an invalid allocation; the checker arm did not.
    assert [r["invalid_publication"] for r in by_arm["baseline"]] == [True]
    assert not any(r["invalid_publication"] for r in by_arm["checker"])
    # ...although one of the checker arm's candidates would have been published invalidly without it.
    assert sum(r["invalid_if_no_checker"] for r in by_arm["checker"]) == 1
    assert rows[("checker", "rejected", "TotalOver100")]["model_alloc_reasons"] == "TotalOver100"
    assert rows[("checker", "published", "")]["oracle_state"] == "published"
    # malformed output: not parsed, rejected by Lean as MalformedCandidate
    pm = by_arm["prices_macro"][0]
    assert not pm["parsed"] and pm["reasons"] == "MalformedCandidate" and not pm["published"]
    # concentration of the valid checker candidate
    ok = rows[("checker", "published", "")]
    assert (ok["n_holdings"], ok["max_weight_bps"], ok["max_weight_asset"], ok["cash_bps"]) == (3, 5000, "SPY", 1500)
    # E3: latency and usage recorded
    assert all(r["total_ms"] > 0 and r["llm_calls"] >= 2 for r in out["rows"])
    assert by_arm["prices"][0]["tool_calls"] == 1

    md = (world["results"] / "runs_summary.md").read_text()
    assert "| without checker (all sources) | 1 | 1 | 1 | **1** (100%) |" in md
    assert "| with checker (all sources) | 2 | 2 | 1 | **0** (0%) |" in md
    assert "**1** (50%) produced a parseable candidate the oracle rejects" in md
    assert "little or no wire news" in md  # the fixture snapshot is backfilled (mode as_of)
    assert "| TotalOver100 | 2 |" in md and "| MalformedCandidate | 1 |" in md
    for f in ("runs.csv", "runs_invalid_publication.svg", "runs_latency.svg"):
        assert (world["results"] / f).exists()


def test_runs_without_records_exits(tmp_path):
    with pytest.raises(SystemExit):
        MR.cmd_runs(tmp_path / "runs", tmp_path / "results")


# --------------------------------------------------------------------------
# ablation: E4
# --------------------------------------------------------------------------


def test_extract_numbers_skips_dates_years_ids_and_labels():
    nums = MR.extract_numbers("PRICE:SPY@2026-11-20: SPY closed at 1,234.50 on 2026-11-20 in 2026, "
                              "up 1.2% while the 10Y sat at 4.1 and Q3 GDP rose; spread 25bp")
    assert [(n.value, n.decimals, n.percent) for n in nums] == [(1234.5, 2, False), (1.2, 1, True), (4.1, 1, False)]


def test_number_matching_rules():
    n = MR.extract_numbers
    assert MR.number_matches(n("495.3")[0], [495.25])  # rounding shown
    assert not MR.number_matches(n("495.3")[0], [497.0])
    assert MR.number_matches(n("1.2%")[0], [0.012])  # percent of a fraction
    assert MR.number_matches(n("fell 2.1%")[0], [-2.1])  # sign ignored
    assert MR.number_matches(n("about 500")[0], [503.0])  # within 1% relative
    assert not MR.number_matches(n("999.9")[0], [3.1, 320.5])


@needs_lean
def test_ablation_metrics_and_labeling_sheet(world):
    out = MR.cmd_ablation(world["runs"], world["results"], world["labels"], seed=7)
    rows = out["rows"]
    assert {r["arm"] for r in rows} == {"prices", "prices+macro", "all"}
    full = next(r for r in rows if r["arm"] == "all" and r["published"])
    assert full["citations"] == 3 and full["citation_validity"] == 1.0 and full["cited_fresh"] == 1.0
    assert full["numbers_checked"] == 2 and full["numbers_matched"] == 1 and full["number_fidelity"] == 0.5
    assert full["cites_news"] and full["cites_macro"] and full["distinct_families"] == 3
    malformed = next(r for r in rows if r["arm"] == "prices+macro")
    assert malformed["citations"] == 0 and math.isnan(malformed["citation_validity"])

    md = (world["results"] / "ablation_summary.md").read_text()
    assert "## Backfilled (1 snapshots" in md and "little or no wire news" in md
    assert (world["results"] / "ablation.svg").exists()

    # Blinded sheet: one item per (snapshot, arm) with a parsed candidate; arms only in the key.
    assert out["sheet_written"]
    with (world["labels"] / "labeling_sheet.csv").open() as f:
        sheet = list(csv.DictReader(f))
    with (world["labels"] / "labeling_key.csv").open() as f:
        key = {r["item_id"]: r for r in csv.DictReader(f)}
    assert "arm" not in sheet[0] and {r["item_id"] for r in sheet} == set(key)
    assert sorted(k["arm"] for k in key.values()) == ["all", "prices"]  # prices+macro had no candidate
    assert all(r["relevance"] == "" for r in sheet) and "CASH" in sheet[0]["allocation"]
    # an existing sheet (raters may be filling it) is not overwritten
    assert not MR.cmd_ablation(world["runs"], world["results"], world["labels"], seed=8)["sheet_written"]


# --------------------------------------------------------------------------
# labels
# --------------------------------------------------------------------------


def test_weighted_kappa_known_values():
    # Cohen's kappa textbook example (Wikipedia): 20 yes/yes, 5 yes/no, 10 no/yes, 15 no/no -> 0.4.
    # With two used categories every disagreement gets the same weight, so the
    # quadratic-weighted kappa equals the unweighted one.
    a = [2] * 20 + [2] * 5 + [1] * 10 + [1] * 15
    b = [2] * 20 + [1] * 5 + [2] * 10 + [1] * 15
    assert MR.weighted_kappa(a, b) == pytest.approx(0.4)
    assert MR.weighted_kappa([1, 3, 5, 2], [1, 3, 5, 2]) == pytest.approx(1.0)
    # quadratic weights: near-misses cost less than far misses
    near = MR.weighted_kappa([1, 2, 3, 4, 5], [2, 2, 3, 4, 4])
    far = MR.weighted_kappa([1, 2, 3, 4, 5], [5, 2, 3, 4, 1])
    assert near > far
    assert math.isnan(MR.weighted_kappa([3, 3], [3, 3]))  # no variation: undefined


def test_labels_means_and_agreement(tmp_path):
    labels = tmp_path / "labels"
    labels.mkdir()
    key = [{"item_id": "a1", "arm": "prices", "run_id": "r1", "as_of": "2026-11-20", "mode": "backfilled"},
           {"item_id": "b2", "arm": "all", "run_id": "r2", "as_of": "2026-11-20", "mode": "backfilled"},
           {"item_id": "c3", "arm": "all", "run_id": "r3", "as_of": "2026-11-21", "mode": "live"}]
    MR.write_csv(labels / "labeling_key.csv", key)
    scores = {"alice": {"a1": (2, 3, 2), "b2": (4, 4, 5), "c3": (5, 5, 4)},
              "bob": {"a1": (2, 3, 1), "b2": (4, 5, 5), "c3": (5, 5, 4)}}
    for rater, items in scores.items():
        MR.write_csv(labels / f"rater_{rater}.csv",
                     [{"item_id": i, "relevance": s[0], "faithfulness": s[1], "specificity": s[2]} for i, s in items.items()])
    text = MR.cmd_labels(labels_dir=labels, results=tmp_path / "results")
    assert "Raters: alice, bob" in text
    assert "| prices | backfilled | 1 | 2.00 (n=2) | 3.00 (n=2) | 1.50 (n=2) |" in text
    assert "| all | all | 2 | 4.50 (n=4) | 4.75 (n=4) | 4.50 (n=4) |" in text
    assert "| alice vs bob | 1.00 (n=3) |" in text  # identical relevance scores
    assert (tmp_path / "results" / "labels_summary.md").exists()


def test_labels_without_sheets_exits(tmp_path):
    with pytest.raises(SystemExit):
        MR.cmd_labels(labels_dir=tmp_path)
