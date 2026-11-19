# Scheduling (Modal)

The daily run loop (snapshot -> draft -> verify -> publish -> distribute)
runs on [Modal](https://modal.com), defined in `deploy/modal_app.py`:

| Function | Schedule | Runs | Purpose |
|---|---|---|---|
| `daily_pipeline` | 7:00 AM America/New_York, daily | `scripts/run_snapshot.py` then `scripts/run_issue.py`, in sequence | The full run loop |
| `trigger_alert` | not scheduled -- invoke by hand | `scripts/trigger_alert.py` (refresh prices+crypto, re-check triggers, Telegram-alert on a new fire) | Intraday trigger sweep |

`trigger_alert` mirrors `scripts/trigger_alert.py` / `scripts/intraday.sh`
and works fine invoked manually (`modal run deploy/modal_app.py::trigger_alert`);
it's just not on a schedule -- ask to have it added as a second
`modal.Cron` (e.g. every couple hours during market hours) if you want
that back.

## Deploy

```bash
uv run modal token new         # one-time browser login, if not already done
uv run modal deploy deploy/modal_app.py
```

Secrets are pushed from your local `.env` at deploy time (`modal.Secret.from_dotenv`) --
there's no separate `modal secret create` step, but you do need to re-run
`modal deploy` after editing `.env`, `docs/regime_state.md`, `docs/book.md`,
or any code under `src/`/`config/`/`scripts/`, since those are all baked
into the image from your local working tree at deploy time.

`issues/` is the one directory the pipeline writes to at runtime
(published issues, plus the last-2-issues continuity `context.py` reads)
-- it lives on a Modal Volume (`fable-macro-issues`) instead, so it
persists across scheduled runs without needing a redeploy.

## Check status / logs / past issues

```bash
uv run modal app list                                    # confirm fable-macro is deployed
uv run modal app logs fable-macro                        # tail logs
uv run modal volume ls fable-macro-issues                 # list published issues
uv run modal volume get fable-macro-issues 2026-08-05.md . # pull one down
```

## Run once by hand (without waiting for the schedule)

```bash
uv run modal run deploy/modal_app.py::daily_pipeline
uv run modal run deploy/modal_app.py::trigger_alert
```

## Before this actually does anything

- `daily_pipeline` needs `GROK_API_KEY` in `.env` (draft/verify pass), plus
  credits purchased in the xAI console -- without either, `run_issue.py`
  fails cleanly and logs the error; nothing gets published or sent.
- It's silent on Slack/Telegram until `SLACK_BOT_TOKEN` + `SLACK_CHANNEL_ID` /
  `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` are configured -- see `.env.example`.
- `docs/regime_state.md` and `docs/book.md` are still the one
  human-maintained piece of this pipeline -- edit them locally, commit,
  and redeploy to have the next run pick up your standing view.

## Local launchd (superseded)

This pipeline previously ran via a local launchd job
(`launchd/com.fable-macro.daily.plist`), unloaded now that Modal owns the
schedule -- the plist and the install/uninstall commands are still in
this repo's git history (see an older revision of this file) if you ever
want to go back to running this from a single Mac instead of Modal's
cloud scheduler.
