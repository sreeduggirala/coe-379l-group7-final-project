"""Regenerate reports/samples/: `uv run python tests/fixtures/build_sample_reports.py`.

Two SYNTHETIC runs on tests/fixtures/snapshot_small (made-up data, scripted
fake model, real MCP servers and real Lean checker), so graders can open a
published and a rejected report before real snapshot runs exist. Requires
the Lean checker to be built (`cd lean && lake build`).
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))  # tests/ (for test_controller helpers)

from aipm import controller, report  # noqa: E402
from aipm.config import REPO_ROOT  # noqa: E402
from test_controller import SNAP, ScriptedLLM, _latest  # noqa: E402

OUT = REPO_ROOT / "reports" / "samples"


def _candidate(weights: dict[str, int], rationale: str) -> str:
    return json.dumps({
        "as_of": "2026-11-20",
        "weights": [{"asset": a, "bps": b} for a, b in weights.items()],
        "rationale": rationale,
        "evidence": [
            {"input_id": _latest("PRICE:SPY"), "claim": "SPY's latest close in the snapshot (synthetic)."},
            {"input_id": _latest("FRED:CPIAUCSL"), "claim": "Latest CPI release in the snapshot (synthetic)."},
            {"input_id": _latest("NEWS:FED"), "claim": "Most recent Fed communication in the snapshot (synthetic)."},
        ],
    })


def main() -> None:
    published = ScriptedLLM(
        [("prices__list_assets", {"group": "fixed_income"}), ("news__get_fed_communications", {})],
        [("macro__get_macro_dashboard", {})],
        "Research done.",
        # Only assets the synthetic snapshot prices (SPY, SMH, TLT, GLD, IBIT);
        # holding anything else would be rejected as UnpricedAsset.
        _candidate({"SPY": 3500, "SMH": 800, "TLT": 2500, "GLD": 1200, "IBIT": 300},
                   "SYNTHETIC SAMPLE. Equities are held at a moderate weight with a semiconductor tilt; "
                   "long Treasuries hedge growth risk; gold and a small bitcoin position diversify; "
                   "the rest is cash."),
    )
    rejected = ScriptedLLM(
        "Going big.",
        _candidate({"SPY": 6000, "TLT": 3000, "GLD": 2000},
                   "SYNTHETIC SAMPLE. An over-allocated candidate (110% invested) that the Lean checker rejects."),
    )
    with tempfile.TemporaryDirectory() as tmp:
        for llm in (published, rejected):
            controller.run(SNAP, llm=llm, sources={"prices", "news", "macro"}, out_dir=tmp)
        if OUT.exists():
            shutil.rmtree(OUT)
        report.render_all(tmp, OUT)
    print(f"wrote {OUT / 'index.html'}")


if __name__ == "__main__":
    main()
