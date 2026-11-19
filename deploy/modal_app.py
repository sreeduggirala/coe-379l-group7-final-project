"""Modal deployment: the daily run loop (snapshot -> draft -> verify ->
publish -> distribute) on a schedule, replacing the local launchd job
described in docs/scheduling.md.

Secrets are read from the repo's .env at *deploy* time via
modal.Secret.from_dotenv and uploaded as this app's Secret -- there's no
separate `modal secret create` step; re-run `modal deploy` after editing
.env to push new values.

`config/`, `docs/` (regime_state.md, book.md), and `src/` are baked into
the image from your local working tree at deploy time -- edit locally,
commit, and redeploy to pick up changes. `issues/` is the one directory
the pipeline itself writes to at runtime (published issues, plus the
last-2-issues continuity read by context.py), so it lives on a Modal
Volume instead, persisted across runs rather than baked into the image.

Deploy:
    uv run modal deploy deploy/modal_app.py

Run the daily pipeline once by hand, without waiting for the schedule:
    uv run modal run deploy/modal_app.py::daily_pipeline

Run the intraday trigger sweep once by hand (not on a schedule -- see
docs/scheduling.md for why):
    uv run modal run deploy/modal_app.py::trigger_alert

Fetch a published issue back out of the volume:
    uv run modal volume get fable-macro-issues 2026-08-05.md .
"""

from __future__ import annotations

import pathlib
import sys

import modal

REPO_ROOT = pathlib.Path(__file__).parents[1]

app = modal.App("fable-macro")

image = (
    modal.Image.debian_slim(python_version="3.12")
    .pip_install_from_pyproject(str(REPO_ROOT / "pyproject.toml"))
    .add_local_dir(str(REPO_ROOT / "src"), remote_path="/root/src")
    .add_local_dir(str(REPO_ROOT / "scripts"), remote_path="/root/scripts")
    .add_local_dir(str(REPO_ROOT / "config"), remote_path="/root/config")
    .add_local_dir(str(REPO_ROOT / "docs"), remote_path="/root/docs")
)

secrets = [modal.Secret.from_dotenv(REPO_ROOT)]
issues_volume = modal.Volume.from_name("fable-macro-issues", create_if_missing=True)


def _run_script(name: str):
    """Import scripts/<name>.py as a top-level module and call its main().

    scripts/*.py are plain argv-driven CLIs (argparse over sys.argv), not
    package modules -- reset sys.argv first so Modal's own invocation args
    don't leak into their argument parsers.
    """
    sys.path.insert(0, "/root/scripts")
    sys.argv = [f"{name}.py"]
    import importlib

    module = importlib.import_module(name)
    return module.main()


@app.function(
    image=image,
    secrets=secrets,
    volumes={"/root/issues": issues_volume},
    timeout=1800,  # generous headroom -- a live end-to-end run takes ~2 min
    schedule=modal.Cron("0 7 * * *", timezone="America/New_York"),
)
def daily_pipeline() -> dict:
    snapshot_rc = _run_script("run_snapshot")
    issue_rc = _run_script("run_issue")
    issues_volume.commit()
    return {"snapshot_rc": snapshot_rc, "issue_rc": issue_rc}


@app.function(
    image=image,
    secrets=secrets,
    timeout=300,
)
def trigger_alert() -> int:
    return _run_script("trigger_alert")
