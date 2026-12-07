"""The controller (PR 10): snapshot -> MCP tools -> model -> Lean checker.

    uv run python -m aipm.controller --as-of 2026-11-20
    uv run python -m aipm.controller --snapshot snapshots/2026-11-20 --sources prices --no-checker

Stages (the Lean state machine is the authority; these are just phases of
the Python run):

COLLECTING  Load the snapshot manifest and start the requested MCP servers
            (prices, news, macro) as stdio subprocesses with AIPM_SNAPSHOT
            pointing at the snapshot. The model can see nothing else.
ANALYZING   Tool loop (at most `max_tool_rounds` rounds), then one final
            call constrained to the Candidate JSON schema with thinking off.
            The reply is validated with `Candidate.model_validate`; on failure
            the error is shown to the model once and the call retried, after
            which the run is a MalformedCandidate.
CHECKING    use_checker=True: send [collected, analyzed, validate, publish]
            (or [collected, fail(MalformedCandidate)]) to the Lean binary and
            publish only if Lean answers `published`. A CheckerError (no
            verdict) is a rejection. use_checker=False is the evaluation
            baseline: anything that parsed is "published". In both modes the
            Python oracle's verdict on the same events is recorded so the
            evaluation can count invalid publications.

Judgment time: `now` defaults to 23:59:59 America/New_York on the snapshot's
as_of date, so replaying a historical snapshot is judged as of its own date,
not today. Pass `now` (Unix seconds) to override, e.g. to test expiry. The
publish event is stamped `now + publish_delay_s` (the measured seconds from
receiving the candidate to publishing, at least 1), so the publish-time
freshness recheck runs at a distinct, later instant.

Every run is written to <out_dir>/<as_of>/<run_id>.json as a RunResult.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import uuid
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from string import Template
from typing import Any, Callable, Protocol

import anyio
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters, get_default_environment
from pydantic import ValidationError

from aipm import llm as llm_mod
from aipm import oracle
from aipm.checker import CheckerError, malformed_request, normal_path_request, run_checker
from aipm.config import REPO_ROOT
from aipm.mcp_servers import SERVERS
from aipm.mcp_servers._store import ENV_VAR, LOG_LEVEL_VAR
from aipm.models import (
    Candidate,
    CheckerRequest,
    PortfolioConfig,
    Reason,
    RunResult,
    SnapshotManifest,
    StageLatency,
    ToolCallRecord,
    load_portfolio_config,
)
from aipm.snapshot import as_of_cutoff

PROMPTS_DIR = REPO_ROOT / "prompts"
SNAPSHOTS_DIR = REPO_ROOT / "snapshots"
ALL_SOURCES = ("prices", "news", "macro")
SOURCE_DESCRIPTIONS = {
    "prices": "prices, returns and volatility, market context, crypto, prediction markets",
    "news": "news headlines, Fed communications, regulatory actions, the event calendar",
    "macro": "macro and rates series, CFTC positioning, funding liquidity",
}
SOURCE_SURVEY = {
    "prices": "price trends and volatility across asset classes (one list_assets call with no group "
              "returns the whole universe)",
    "news": "Fed communications and other news",
    "macro": "rates, inflation and labor data, and positioning or liquidity",
}
MAX_TOOL_CHARS = 12_000  # per tool result sent to the model (~3k tokens)
# Total context budget. Tokens are estimated conservatively at 3 chars/token
# (JSON-heavy text tokenizes densely). RESERVE_TOKENS is held back for the
# final instruction, the Candidate JSON, and one retry with its error.
# LLM_CONTEXT_TOKENS should match the server's --max-model-len.
DEFAULT_CONTEXT_TOKENS = 16_384
RESERVE_TOKENS = 3_000
BUDGET_NOTE = "[omitted: context budget reached. Stop calling tools and give your final answer with the evidence you already have.]"
# "input_id", and variants such as list_assets' "price_input_id".
_INPUT_ID_RE = re.compile(r'"[a-z_]*input_id"\s*:\s*"([^"]+)"')

# Optional live-progress hook: called as progress(event, data). Events:
#   servers_started {servers, tools, ms}
#   model_start     {stage: "research" | "answer", round, attempt}
#   model_end       {ms}
#   tool_call       {server, tool, args, ids, error, budget}
#   analysis        {text}: the model's plain-text view after the tool loop
#   answer_invalid  {attempt, error}
#   candidate       {candidate}
#   checking        {checker: bool}
# It only observes; the run is the same with or without it.
Progress = Callable[[str, dict[str, Any]], None]


def _no_progress(event: str, data: dict[str, Any]) -> None:
    pass


# ---------------------------------------------------------------------------
# Model interface
# ---------------------------------------------------------------------------


class LLM(Protocol):
    """What the controller needs from a model. `OpenAICompatLLM` is the real
    one; tests pass a scripted fake with the same two members."""

    model: str | None

    def chat(self, messages: list[dict], tools: list[dict] | None = None, schema: Any = None,
             thinking: bool = False) -> llm_mod.ChatResult: ...


@dataclass
class OpenAICompatLLM:
    """Any OpenAI-compatible endpoint, configured by LLM_BASE_URL/LLM_MODEL/LLM_API_KEY."""

    settings: llm_mod.LLMSettings | None = None
    chat_kwargs: dict = field(default_factory=lambda: {"temperature": 0.0})

    def __post_init__(self) -> None:
        self.settings = self.settings or llm_mod.LLMSettings.from_env()
        self.client = llm_mod.get_client(self.settings)

    @property
    def model(self) -> str | None:
        return self.settings.model if self.settings else None

    def chat(self, messages, tools=None, schema=None, thinking=False):
        return llm_mod.chat(messages, tools=tools, schema=schema, thinking=thinking,
                            client=self.client, settings=self.settings, **self.chat_kwargs)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def resolve_snapshot(target: str | Path) -> Path:
    """A snapshot directory, or an as_of date meaning snapshots/<date>."""
    p = Path(target)
    if (p / "manifest.json").exists():
        return p
    try:
        d = date.fromisoformat(str(target))
    except ValueError:
        raise FileNotFoundError(f"{target}: not a snapshot directory (no manifest.json) or a YYYY-MM-DD date")
    p = SNAPSHOTS_DIR / d.isoformat()
    if not (p / "manifest.json").exists():
        raise FileNotFoundError(f"no snapshot for {d} at {p}; build it with `python -m aipm.snapshot --as-of {d}`")
    return p


def default_now(as_of: str) -> int:
    """23:59:59 America/New_York on the as_of date, in Unix seconds."""
    return int(as_of_cutoff(date.fromisoformat(as_of)).timestamp())


def _template(name: str, **values: Any) -> str:
    return Template((PROMPTS_DIR / name).read_text()).substitute(**values)


def _universe_text(cfg: PortfolioConfig) -> str:
    return "\n".join(
        f"- {gname}: " + ", ".join(f"{t} ({desc})" for t, desc in g.assets.items())
        for gname, g in cfg.groups.items()
    )


def _sum_usage(total: dict[str, int], usage: dict[str, int] | None) -> None:
    for k, v in (usage or {}).items():
        total[k] = total.get(k, 0) + int(v or 0)


def _tool_text(result: Any) -> str:
    parts = [getattr(c, "text", "") for c in (result.content or [])]
    return "\n".join(p for p in parts if p)


def _est_tokens(obj: Any) -> int:
    text = obj if isinstance(obj, str) else json.dumps(obj, default=str)
    return len(text) // 3 + 1


def context_tokens() -> int:
    return int(os.environ.get("LLM_CONTEXT_TOKENS", DEFAULT_CONTEXT_TOKENS))


def _truncate(text: str) -> str:
    if len(text) <= MAX_TOOL_CHARS:
        return text
    return text[:MAX_TOOL_CHARS] + f"\n...[truncated {len(text) - MAX_TOOL_CHARS} chars; narrow the query]"


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------


@dataclass
class _Analysis:
    candidate: Candidate | None = None
    raw_output: str | None = None
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    llm_calls: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    model_ms: float = 0.0
    tools_ms: float = 0.0
    collect_ms: float = 0.0
    servers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    model: str | None = None


async def _analyze(snapshot_dir: Path, manifest: SnapshotManifest, cfg: PortfolioConfig,
                   sources: list[str], model: LLM, max_tool_rounds: int,
                   progress: Progress = _no_progress) -> _Analysis:
    out = _Analysis(model=getattr(model, "model", None))

    def call_model(messages, stage: str, **kw) -> llm_mod.ChatResult:
        progress("model_start", {"stage": stage, **kw.pop("_info", {})})
        t0 = time.perf_counter()
        try:
            return model.chat(messages, **kw)
        finally:
            ms = (time.perf_counter() - t0) * 1000
            out.model_ms += ms
            out.llm_calls += 1
            progress("model_end", {"ms": ms})

    async with AsyncExitStack() as stack:
        # COLLECTING: start one stdio server per requested source.
        t0 = time.perf_counter()
        env = {**get_default_environment(), ENV_VAR: str(snapshot_dir.resolve())}
        if LOG_LEVEL_VAR in os.environ:
            env[LOG_LEVEL_VAR] = os.environ[LOG_LEVEL_VAR]
        clients: dict[str, Client] = {}
        tools: list[dict] = []
        for name in sources:
            params = StdioServerParameters(command=sys.executable, args=["-m", SERVERS[name]], env=env,
                                           cwd=str(REPO_ROOT))
            client = await stack.enter_async_context(Client(params))
            clients[name] = client
            listing = await client.list_tools()
            tools += llm_mod.mcp_tools_to_openai(listing.tools, prefix=name)
        out.servers = list(clients)
        out.collect_ms = (time.perf_counter() - t0) * 1000
        progress("servers_started", {"servers": out.servers, "tools": len(tools), "ms": out.collect_ms})

        # ANALYZING: tool loop.
        messages: list[dict] = [
            {"role": "system", "content": _template("system.md", universe=_universe_text(cfg))},
            {"role": "user", "content": _template(
                "analyze.md", as_of=manifest.as_of, max_rounds=max_tool_rounds,
                sources="; ".join(SOURCE_DESCRIPTIONS[s] for s in sources),
                survey="; ".join(SOURCE_SURVEY[s] for s in sources))},
        ]
        # Tool definitions are re-sent on every call, so they count against the budget.
        budget = context_tokens() - RESERVE_TOKENS - _est_tokens(tools)
        exhausted = False
        for rnd in range(max_tool_rounds):
            res = call_model(messages, "research", tools=tools or None, _info={"round": rnd + 1})
            _sum_usage(out.usage, res.usage)
            out.model = res.model or out.model
            if not res.tool_calls:
                messages.append({"role": "assistant", "content": res.content or ""})
                progress("analysis", {"text": res.content or ""})
                break
            messages.append(llm_mod.assistant_message(res))
            for tc in res.tool_calls:
                server, tool = llm_mod.split_tool_name(tc.function.name)
                rec = ToolCallRecord(server=server if server in clients else None, tool=tool)
                try:
                    rec.args = llm_mod.tool_arguments(tc)
                except llm_mod.LLMOutputError as e:
                    rec.is_error, text = True, f"error: {e}"
                else:
                    if server not in clients:
                        rec.is_error = True
                        text = f"error: unknown tool {tc.function.name!r}; available: {', '.join(sorted(t['function']['name'] for t in tools))}"
                    else:
                        t1 = time.perf_counter()
                        try:
                            r = await clients[server].call_tool(tool, rec.args)
                            text, rec.is_error = _tool_text(r), bool(r.is_error)
                        except Exception as e:  # a crashed/odd tool must not kill the run
                            text, rec.is_error = f"error: {type(e).__name__}: {e}", True
                        out.tools_ms += (time.perf_counter() - t1) * 1000
                text = _truncate(text)
                if exhausted or _est_tokens(messages) + _est_tokens(text) > budget:
                    exhausted, rec.is_error, text = True, True, BUDGET_NOTE
                rec.chars = len(text)
                rec.input_ids = list(dict.fromkeys(_INPUT_ID_RE.findall(text)))
                out.tool_calls.append(rec)
                messages.append(llm_mod.tool_message(tc.id, text))
                progress("tool_call", {"server": rec.server, "tool": rec.tool, "args": rec.args,
                                       "ids": len(rec.input_ids), "error": rec.is_error,
                                       "budget": text == BUDGET_NOTE})
            if exhausted:
                out.errors.append("tool loop stopped: context budget reached")
                break
        else:
            out.errors.append(f"tool loop hit the {max_tool_rounds}-round limit")

    # Final structured answer: one try plus one retry with the error shown.
    messages.append({"role": "user", "content": _template("final.md", as_of=manifest.as_of)})
    for attempt in range(2):
        raw = None
        try:
            res = call_model(messages, "answer", schema=Candidate, thinking=False,
                             _info={"attempt": attempt + 1})
            _sum_usage(out.usage, res.usage)
            out.model = res.model or out.model
            raw = res.message.content if res.message is not None else res.content
            out.candidate = Candidate.model_validate(res.parsed)
            progress("candidate", {"candidate": out.candidate})
            return out
        except llm_mod.LLMOutputError as e:
            raw, err = e.raw, str(e)
        except ValidationError as e:
            err = f"the JSON does not match the schema: {e.errors(include_url=False)}"
        out.raw_output = raw
        out.errors.append(f"final answer attempt {attempt + 1} invalid: {err}")
        progress("answer_invalid", {"attempt": attempt + 1, "error": err})
        messages += [
            {"role": "assistant", "content": raw or ""},
            {"role": "user", "content": f"That reply was invalid ({err}). Reply again with only the JSON object."},
        ]
    return out


def run(
    target: str | Path,
    sources: set[str] | list[str] | tuple[str, ...] = ALL_SOURCES,
    use_checker: bool = True,
    llm: LLM | None = None,
    now: int | None = None,
    out_dir: str | Path | None = REPO_ROOT / "runs",
    max_tool_rounds: int = 8,
    progress: Progress | None = None,
) -> RunResult:
    """One end-to-end run on one snapshot. See the module docstring."""
    t_start = time.perf_counter()
    requested = {s.strip() for s in sources if s.strip()}
    if not requested or requested - set(ALL_SOURCES):
        raise ValueError(f"sources must be a non-empty subset of {ALL_SOURCES}, got {sorted(requested)}")
    sources = [s for s in ALL_SOURCES if s in requested]
    snapshot_dir = resolve_snapshot(target)
    manifest = SnapshotManifest.model_validate_json((snapshot_dir / "manifest.json").read_text())
    cfg = load_portfolio_config()
    model = llm or OpenAICompatLLM()
    judge_at = now if now is not None else default_now(manifest.as_of)

    progress = progress or _no_progress
    a = anyio.run(_analyze, snapshot_dir, manifest, cfg, sources, model, max_tool_rounds, progress)
    t_candidate = time.perf_counter()

    # CHECKING. Validate at `judge_at`; publish at judge_at + the wall-clock
    # seconds from receiving the candidate to building the publish event
    # (at least 1), so validate and publish are distinct instants and the
    # publish-time freshness recheck is a real second check.
    errors = list(a.errors)
    checker_resp = checker_error = None
    check_ms = 0.0
    if a.candidate is not None:
        delay = max(1, math.ceil(time.perf_counter() - t_candidate))
        request = normal_path_request(cfg, manifest, a.candidate, judge_at, judge_at + delay)
    else:
        request = malformed_request(cfg, manifest, Reason.MalformedCandidate)

    progress("checking", {"checker": use_checker})
    if use_checker:
        try:
            result = run_checker(request)
            checker_resp, check_ms = result.response, result.latency_ms
        except CheckerError as e:
            checker_error = str(e)
            errors.append(f"checker error (treated as rejection): {e}")
    publish_delay_s = _publish_delay(request)
    oracle_resp = oracle.run(request)

    if use_checker:
        if checker_resp is not None:
            final_state, reasons, published = checker_resp.final_state, list(checker_resp.reasons), checker_resp.published
        else:
            final_state, reasons, published = "rejected", [], False
    else:
        published = a.candidate is not None
        final_state = "published" if published else "rejected"
        reasons = [] if published else [Reason.MalformedCandidate]

    created = datetime.now(timezone.utc)
    result = RunResult(
        run_id=f"{created:%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}",
        created_at=created,
        as_of=manifest.as_of,
        snapshot_id=manifest.snapshot_id,
        snapshot_dir=str(snapshot_dir),
        sources=sources,
        servers=a.servers,
        use_checker=use_checker,
        model=a.model,
        now=judge_at,
        publish_delay_s=publish_delay_s,
        candidate=a.candidate,
        raw_output=a.raw_output if a.candidate is None else None,
        checker=checker_resp,
        checker_error=checker_error,
        oracle=oracle_resp,
        final_state=final_state,
        reasons=reasons,
        published=published,
        tool_calls=a.tool_calls,
        llm_calls=a.llm_calls,
        usage=a.usage,
        latency=StageLatency(collect_ms=a.collect_ms, model_ms=a.model_ms, tools_ms=a.tools_ms,
                             check_ms=check_ms, total_ms=(time.perf_counter() - t_start) * 1000),
        errors=errors,
    )
    if out_dir is not None:
        path = Path(out_dir) / result.as_of / f"{result.run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(result.model_dump_json(indent=2, by_alias=True) + "\n")
    return result


def _publish_delay(request: CheckerRequest) -> int:
    ev = request.events
    if len(ev) == 4:
        return ev[3].publish.now - ev[2].validate_.now
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the AI portfolio manager on one snapshot.")
    tgt = ap.add_mutually_exclusive_group(required=True)
    tgt.add_argument("--snapshot", help="snapshot directory (contains manifest.json)")
    tgt.add_argument("--as-of", help="YYYY-MM-DD, meaning snapshots/<date>")
    ap.add_argument("--sources", default=",".join(ALL_SOURCES), help="comma-separated subset of prices,news,macro")
    ap.add_argument("--no-checker", action="store_true", help="baseline: publish anything that parses")
    ap.add_argument("--now", type=int, help="judgment time in Unix seconds (default: as_of 23:59:59 ET)")
    ap.add_argument("--max-tool-rounds", type=int, default=8)
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--out", default=str(REPO_ROOT / "runs"), help="output directory for RunResult JSON")
    ap.add_argument("--report", action="store_true", help="also render reports/<as_of>/<run_id>.{html,md}")
    ap.add_argument("--live", action="store_true",
                    help="narrate the run as it happens and end with a readable summary instead of JSON")
    args = ap.parse_args(argv)

    live = None
    if args.live:
        from aipm.live import LiveView

        live = LiveView()
        os.environ.setdefault(LOG_LEVEL_VAR, "ERROR")  # server INFO logs would interleave with the view
    try:
        model = OpenAICompatLLM(chat_kwargs={"temperature": args.temperature})
        if live:
            live.start(args.snapshot or args.as_of, model.model, args.temperature, args.sources.split(","),
                       not args.no_checker)
        res = run(args.snapshot or args.as_of, sources=args.sources.split(","), use_checker=not args.no_checker,
                  llm=model, now=args.now, out_dir=args.out, max_tool_rounds=args.max_tool_rounds,
                  progress=live.on_event if live else None)
    except (llm_mod.LLMConfigError, FileNotFoundError, ValueError) as e:
        if live:
            live.stop()
        print(f"error: {e}", file=sys.stderr)
        return 2
    except BaseException:
        if live:
            live.stop()  # don't leave a spinner running over the traceback
        raise
    summary = {
        "run_id": res.run_id, "as_of": res.as_of, "final_state": res.final_state,
        "reasons": [r.value for r in res.reasons], "published": res.published,
        "checker": "lean" if res.use_checker else "off (baseline: publishes anything that parses)",
        "oracle": res.oracle.final_state if res.oracle else None,
        "oracle_reasons": [r.value for r in res.oracle.reasons] if res.oracle else [],
        # A list, not a dict: a dict would hide the duplicates DuplicateAsset is about.
        "weights": [f"{w.asset} {w.bps}" for w in res.candidate.weights] if res.candidate else None,
        "total_bps": sum(w.bps for w in res.candidate.weights) if res.candidate else None,
        "tool_calls": len(res.tool_calls), "total_ms": round(res.latency.total_ms),
        "errors": res.errors,
    }
    if args.report:
        from aipm.report import render_run

        summary["report"] = str(render_run(res)["html"])
    if live:
        live.finish(res, summary.get("report"))
    else:
        print(json.dumps(summary, indent=2))
    return 0 if res.published else 1


if __name__ == "__main__":
    raise SystemExit(main())
