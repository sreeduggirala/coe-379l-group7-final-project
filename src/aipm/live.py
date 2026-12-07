"""Readable, presentation-friendly narration of one controller run.

    uv run python -m aipm.controller --as-of 2026-12-03 --temperature 0.7 --live

`LiveView.on_event` is passed to `controller.run` as its `progress` hook and
prints each stage as it happens, with a spinner and timer while the model
works. `finish` prints the verdict, the allocation, the rationale and the
run's cost. It only observes the run; the RunResult is the same either way.
"""

from __future__ import annotations

import time
from typing import Any

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.status import Status
from rich.table import Table
from rich.text import Text

from aipm.models import Candidate, RunResult, load_portfolio_config

REASON_TEXT = {
    "MissingInput": "a required data input is missing from the snapshot",
    "StaleInput": "a required data input is too old",
    "FutureTimestamp": "an input is dated after the judgment time",
    "UnknownAsset": "it holds an asset outside the allowed universe",
    "DuplicateAsset": "it lists the same asset more than once",
    "NegativeWeight": "it has a negative weight",
    "WeightOver100": "one weight is over 100%",
    "TotalOver100": "the weights add up to more than 100%",
    "UnpricedAsset": "it holds an asset with no price in the snapshot",
    "UnknownEvidence": "it cites evidence that is not in the snapshot",
    "StaleEvidence": "it cites evidence that is stale or future-dated",
    "MalformedCandidate": "the model's answer did not parse as a valid allocation",
    "CandidateChanged": "the allocation changed between approval and publication",
    "SnapshotChanged": "the data snapshot changed between approval and publication",
    "ExpiredAtPublish": "data was fresh at approval but stale at publication",
    "InvalidTransition": "an event arrived out of order",
}
STAGE_TEXT = {
    "research": "is deciding what to look up",
    "answer": "is writing the allocation",
}


def _secs(ms: float) -> str:
    s = ms / 1000
    return f"{s:.1f}s" if s < 60 else f"{int(s // 60)}m {int(s % 60):02d}s"


def _args(args: dict | None) -> str:
    shown = {k: v for k, v in (args or {}).items() if v not in (None, "", [], {})}
    return ", ".join(f"{k}={v!r}" for k, v in shown.items())


class _Elapsed:
    """Spinner text that re-renders with the elapsed time on every refresh."""

    def __init__(self, label: str):
        self.label, self.t0 = label, time.monotonic()

    def __rich__(self) -> Text:
        return Text.assemble((self.label, "bold"), (f"  {time.monotonic() - self.t0:.0f}s", "dim"))


class LiveView:
    def __init__(self, console: Console | None = None):
        self.c = console or Console(highlight=False)
        self.model = "model"
        self.status: Status | None = None
        self.section = 0
        self.t0 = time.monotonic()
        self.n_tools = 0

    # -- lifecycle -----------------------------------------------------------

    def start(self, target: str, model: str | None, temperature: float, sources: list[str], checker: bool) -> None:
        self.model = model or "model"
        self.t0 = time.monotonic()
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="dim")
        grid.add_column()
        grid.add_row("Snapshot", str(target))
        grid.add_row("Model", f"{self.model}  (temperature {temperature:g})")
        grid.add_row("Data", ", ".join(s.strip() for s in sources))
        grid.add_row("Checker", "Lean 4: decides what may be published" if checker
                     else Text("OFF: baseline, publishes anything that parses", style="yellow"))
        self.c.print()
        self.c.print(Panel(grid, title="[bold]AI Portfolio Manager[/]  live run", title_align="left",
                           border_style="cyan", expand=False, padding=(1, 2)))

    def stop(self) -> None:
        if self.status is not None:
            self.status.stop()
            self.status = None

    def _header(self, n: int, title: str, note: str = "") -> None:
        if self.section >= n:
            return
        self.section = n
        self.c.print()
        self.c.print(Text.assemble((f" {n} ", "bold black on cyan"), " ", (title, "bold cyan"),
                                   (f"   {note}" if note else "", "dim")))

    # -- progress hook ---------------------------------------------------------

    def on_event(self, event: str, d: dict[str, Any]) -> None:
        handler = getattr(self, f"_on_{event}", None)
        if handler is not None:
            handler(d)

    def _on_servers_started(self, d: dict) -> None:
        self._header(1, "Collect", "the model sees only this frozen snapshot, through tools")
        self.c.print(f"   [green]✓[/] started {len(d['servers'])} MCP data servers "
                     f"({', '.join(d['servers'])}) with {d['tools']} tools  [dim]{_secs(d['ms'])}[/]")

    def _on_model_start(self, d: dict) -> None:
        if d["stage"] == "research":
            self._header(2, "Research", "the model chooses which data to read")
            label = f"   Round {d.get('round', '?')}: {self.model} {STAGE_TEXT['research']}"
        else:
            self._header(3, "Answer", "the model proposes weights with cited evidence")
            label = f"   {self.model} {STAGE_TEXT['answer']}"
            if d.get("attempt", 1) > 1:
                label += f" (retry {d['attempt'] - 1})"
        self.stop()
        self.status = self.c.status(_Elapsed(label), spinner="dots")
        self.status.start()

    def _on_model_end(self, d: dict) -> None:
        self.stop()
        self.c.print(f"   [dim]model call {_secs(d['ms'])}[/]")

    def _on_tool_call(self, d: dict) -> None:
        self.n_tools += 1
        name = f"{d['server'] or '?'}.{d['tool']}({_args(d['args'])})"
        if d["budget"]:
            self.c.print(f"   [yellow]↳ {name}[/]  [dim]skipped: context budget reached[/]")
        elif d["error"]:
            self.c.print(f"   [red]↳ {name}[/]  [dim]tool error[/]")
        else:
            self.c.print(f"   [green]↳[/] {name}  [dim]{d['ids']} citable data points[/]")

    def _on_analysis(self, d: dict) -> None:
        text = (d.get("text") or "").strip()
        if not text:
            return
        if len(text) > 700:
            text = text[:700].rsplit(" ", 1)[0] + " …"
        self.c.print(Panel(Text(text), title="model's view after research", title_align="left",
                           border_style="dim", padding=(0, 1)))

    def _on_answer_invalid(self, d: dict) -> None:
        err = d["error"] if len(d["error"]) < 160 else d["error"][:160] + " …"
        self.c.print(f"   [red]✗ answer {d['attempt']} was not a valid allocation:[/] [dim]{err}[/]")

    def _on_candidate(self, d: dict) -> None:
        cand: Candidate = d["candidate"]
        total = sum(w.bps for w in cand.weights)
        self.c.print(f"   [green]✓[/] parsed: {len(cand.weights)} positions, {total / 100:.2f}% allocated, "
                     f"{len(cand.evidence)} pieces of evidence cited")

    def _on_checking(self, d: dict) -> None:
        if d["checker"]:
            self._header(4, "Verify", "the Lean 4 checker decides whether this may be published")
        else:
            self._header(4, "Verify", "checker OFF: baseline publishes anything that parses")

    # -- final summary ---------------------------------------------------------

    def finish(self, res: RunResult, report: str | None = None) -> None:
        self.stop()
        self._header(4, "Verify")
        if res.checker is not None:
            steps = []
            for t in res.checker.trace:
                ok = t.state != "rejected"
                steps.append(Text.assemble(("✓ " if ok else "✗ ", "green" if ok else "red"), t.event))
            self.c.print(Text("   Lean trace:  ").append(Text(" → ").join(steps)))
        elif res.use_checker:
            self.c.print(f"   [red]✗ checker could not run:[/] {res.checker_error}  [dim](treated as rejection)[/]")
        else:
            would = res.oracle.final_state if res.oracle else "?"
            why = ", ".join(r.value for r in res.oracle.reasons) if res.oracle and res.oracle.reasons else ""
            self.c.print(f"   [yellow]checker skipped.[/] Lean's rules would have said: "
                         f"[bold]{would}[/]{f' ({why})' if why else ''}")

        self.c.print()
        self.c.print(self._verdict(res))
        if res.candidate is not None:
            self.c.print(self._allocation(res))
            if res.candidate.rationale.strip():
                self.c.print(Panel(Text(res.candidate.rationale.strip()), title="the model's rationale",
                                   title_align="left", border_style="dim", padding=(0, 1)))

        tokens = res.usage.get("total_tokens", 0)
        self.c.print(f"[dim]{len(res.tool_calls)} tool calls · {res.llm_calls} model calls · "
                     f"{tokens:,} tokens · {_secs(res.latency.total_ms)} total · run {res.run_id}[/]")
        if report:
            self.c.print(f"[bold]Report:[/] {report}")
        self.c.print()

    def _verdict(self, res: RunResult) -> Panel:
        if res.published and res.use_checker:
            body = Text("Lean approved this allocation: every rule passed, so it is published.")
            return Panel(body, title="[bold] ✓ PUBLISHED [/]", title_align="left", border_style="green",
                         padding=(0, 1))
        if res.published:
            body = Text("Published without checking (baseline mode).")
            if res.oracle and res.oracle.final_state != "published":
                body.append("\nLean would have blocked it: ", style="bold")
                body.append("; ".join(REASON_TEXT.get(r.value, r.value) for r in res.oracle.reasons))
            return Panel(body, title="[bold] ! PUBLISHED WITHOUT CHECKS [/]", title_align="left",
                         border_style="yellow", padding=(0, 1))
        body = Text("Lean blocked publication because:\n" if res.reasons else
                    "Rejected: the checker gave no verdict, so nothing is published.\n")
        for r in res.reasons:
            body.append(f"  • {REASON_TEXT.get(r.value, r.value)}  ", style="")
            body.append(f"({r.value})\n", style="dim")
        body.rstrip()
        return Panel(body, title="[bold] ✗ REJECTED [/]", title_align="left",
                     border_style="red", padding=(0, 1))

    def _allocation(self, res: RunResult) -> Table:
        cfg = load_portfolio_config()
        cand = res.candidate
        assert cand is not None
        seen: set[str] = set()
        t = Table(box=box.SIMPLE_HEAD, title="Proposed allocation", title_justify="left",
                  title_style="bold", pad_edge=False)
        t.add_column("Asset", style="bold")
        t.add_column("Class", style="dim")
        t.add_column("Weight", justify="right")
        t.add_column("", min_width=20)
        for w in cand.weights:
            group = cfg.group_of(w.asset)
            problems = []
            if w.asset in seen:
                problems.append("duplicate")
            if group is None:
                problems.append("not allowed")
            seen.add(w.asset)
            bar = Text("█" * max(1, round(w.bps / 200)) if w.bps > 0 else "", style="red" if problems else "cyan")
            if problems:
                bar.append("  " + ", ".join(problems), style="bold red")
            t.add_row(Text(w.asset, style="red" if problems else ""), (group or "?").replace("_", " "),
                      f"{w.bps / 100:.2f}%", bar)
        cash = 10000 - sum(w.bps for w in cand.weights)
        if cash >= 0:
            t.add_row("CASH", "remainder", f"{cash / 100:.2f}%", Text("░" * round(cash / 200), style="dim"))
        else:
            t.add_row(Text("TOTAL", style="red"), "", Text(f"{(10000 - cash) / 100:.2f}%", style="bold red"),
                      Text("over 100%", style="bold red"))
        return t
