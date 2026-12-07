#!/usr/bin/env bash
# End-to-end demo: preflight checks, model warm-up, existing reports, then a live run.
#
#   ./demo.sh                  warm up, show existing reports, then a live run on the latest snapshot
#   ./demo.sh 2026-12-02       same, on a chosen snapshot date
#   ./demo.sh warmup           preflight and warm-up only (run this before you present)
#   ./demo.sh run [DATE]       skip straight to the live run
#
# Settings come from .env (LLM_BASE_URL, LLM_MODEL). Set TEMPERATURE to override 0.7.

set -euo pipefail
cd "$(dirname "$0")"

TEMPERATURE="${TEMPERATURE:-0.7}"
OLLAMA_URL="http://localhost:11434"
OLLAMA_LOG="${TMPDIR:-/tmp}/aipm-ollama.log"

bold() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
ok()   { printf '    \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '    \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '    \033[31m✗\033[0m %s\n' "$*" >&2; exit 1; }
pause() { printf '\n\033[2m[Enter] %s\033[0m' "$*"; read -r _ || true; }

env_value() { grep -E "^$1=" .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'"; }

LLM_BASE_URL="$(env_value LLM_BASE_URL)"
LLM_MODEL="$(env_value LLM_MODEL)"

latest_snapshot() { ls -1 snapshots | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | tail -1; }

preflight() {
  bold "Preflight"
  command -v uv >/dev/null || die "uv not found"
  [[ -n "$LLM_BASE_URL" && -n "$LLM_MODEL" ]] || die ".env is missing LLM_BASE_URL or LLM_MODEL"
  ok "model: $LLM_MODEL at $LLM_BASE_URL"
  [[ -x lean/.lake/build/bin/aipm-check ]] || die "Lean checker not built: cd lean && lake build"
  ok "Lean checker built"
  [[ -d "snapshots/$AS_OF" ]] || die "no snapshot for $AS_OF: uv run python -m aipm.snapshot --as-of $AS_OF"
  ok "snapshot $AS_OF present"
}

is_ollama() { [[ "$LLM_BASE_URL" == *"localhost:11434"* || "$LLM_BASE_URL" == *"127.0.0.1:11434"* ]]; }

warmup() {
  bold "Warm-up"
  if ! is_ollama; then
    warn "not an Ollama endpoint; skipping warm-up"
    [[ "$LLM_BASE_URL" == *modal.run* ]] && warn "for Modal, run: uv run modal run deploy/vllm_qwen.py"
    return
  fi

  if curl -sf -m 3 "$OLLAMA_URL/api/version" >/dev/null; then
    ok "Ollama server running"
  else
    warn "Ollama not running; starting it with a 16384-token context (log: $OLLAMA_LOG)"
    OLLAMA_CONTEXT_LENGTH=16384 OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 \
      nohup ollama serve >"$OLLAMA_LOG" 2>&1 &
    for _ in $(seq 1 30); do
      curl -sf -m 2 "$OLLAMA_URL/api/version" >/dev/null && break
      sleep 1
    done
    curl -sf -m 2 "$OLLAMA_URL/api/version" >/dev/null || die "Ollama did not start; see $OLLAMA_LOG"
    ok "Ollama server started"
  fi

  ollama list | awk 'NR>1 {print $1}' | grep -qx "$LLM_MODEL" || die "model not pulled: ollama pull $LLM_MODEL"

  printf '    loading %s into memory (kept for 2h)...\n' "$LLM_MODEL"
  curl -sf -m 300 "$OLLAMA_URL/api/generate" \
    -d "{\"model\": \"$LLM_MODEL\", \"keep_alive\": \"2h\"}" >/dev/null || die "model failed to load"
  ok "model loaded"

  local ctx
  ctx="$(ollama ps | awk -v m="$LLM_MODEL" '$1 == m {for (i = 1; i <= NF; i++) if ($i ~ /^[0-9]+$/ && $i >= 1024) c = $i} END {print c}')"
  if [[ "$ctx" == "16384" ]]; then
    ok "context length 16384"
  else
    warn "context length is '${ctx:-unknown}', not 16384; long prompts may be cut off."
    warn "restart with: pkill ollama; OLLAMA_CONTEXT_LENGTH=16384 ollama serve"
  fi
}

show_reports() {
  bold "Rendering existing reports"
  uv run python -m aipm.report --all runs/ >/dev/null
  ok "reports/index.html updated"
  open reports/index.html
  ok "opened the report index in your browser"
}

live_run() {
  bold "Live run: $AS_OF at temperature $TEMPERATURE (usually 2 to 5 minutes)"
  local marker
  marker="$(mktemp)"
  uv run python -m aipm.controller --as-of "$AS_OF" --temperature "$TEMPERATURE" --report --live || true

  local report
  report="$(find "reports/$AS_OF" -name '*.html' -newer "$marker" 2>/dev/null | head -1)"
  rm -f "$marker"
  if [[ -n "$report" ]]; then
    pause "open the report in the browser"
    open "$report"
  else
    warn "no new report found in reports/$AS_OF"
  fi
}

case "${1:-}" in
  warmup)
    AS_OF="${2:-$(latest_snapshot)}"
    preflight; warmup
    bold "Ready. Run ./demo.sh when you present." ;;
  run)
    AS_OF="${2:-$(latest_snapshot)}"
    preflight; live_run ;;
  -h|--help)
    sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//' ;;
  *)
    AS_OF="${1:-$(latest_snapshot)}"
    preflight; warmup; show_reports
    pause "start the live run (talk through the reports while it works)"
    live_run
    bold "Demo complete" ;;
esac
