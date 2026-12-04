"""Provider-agnostic LLM client over the OpenAI-compatible Chat Completions API.

Configured only by environment variables (loaded from .env by aipm.config):

    LLM_BASE_URL   e.g. https://<ws>--aipm-vllm-qwen3-serve.modal.run/v1  (vLLM on Modal)
                        http://localhost:11434/v1                         (Ollama)
                        https://router.huggingface.co/v1                  (HF router)
    LLM_MODEL      e.g. Qwen/Qwen3-8B, or qwen3:8b on Ollama
    LLM_API_KEY    bearer token; any non-empty string for servers without auth
    LLM_THINKING_CONTROL  optional, how to turn off Qwen3's <think> phase:
                   "chat_template_kwargs" (default; vLLM/SGLang),
                   "reasoning_effort" (Ollama: sends reasoning_effort="none";
                   Ollama ignores chat_template_kwargs, think=false and the
                   /no_think prompt marker, verified on 0.40.19), or
                   "none" (send nothing, for providers that reject unknown
                   request fields)

Swapping models is a change to LLM_BASE_URL and LLM_MODEL only.

What this module guarantees, and what it does not: with `schema=...` the
server is asked for schema-constrained JSON and the reply is parsed with
`json.loads`. That only guarantees *shape*. Whether the allocation is valid,
fresh and unchanged is decided by the Lean checker, never here.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from openai import OpenAI
from pydantic import BaseModel

import aipm.config  # noqa: F401 -- side effect: loads .env

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_TOOL_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]")


class LLMConfigError(RuntimeError):
    """LLM_* environment variables are missing or invalid."""


class LLMOutputError(ValueError):
    """The model's reply could not be parsed as the requested JSON."""

    def __init__(self, message: str, raw: str | None):
        super().__init__(message)
        self.raw = raw


THINKING_CONTROLS = ("chat_template_kwargs", "reasoning_effort", "none")


@dataclass(frozen=True)
class LLMSettings:
    base_url: str
    model: str
    api_key: str
    thinking_control: str = "chat_template_kwargs"

    @classmethod
    def from_env(cls) -> LLMSettings:
        base_url = os.environ.get("LLM_BASE_URL", "").strip()
        model = os.environ.get("LLM_MODEL", "").strip()
        if not base_url or not model:
            raise LLMConfigError(
                "LLM_BASE_URL and LLM_MODEL must be set (see .env.example and README 'Model endpoint')."
            )
        control = os.environ.get("LLM_THINKING_CONTROL", "chat_template_kwargs").strip()
        if control not in THINKING_CONTROLS:
            raise LLMConfigError(f"LLM_THINKING_CONTROL must be one of {', '.join(THINKING_CONTROLS)}, got {control!r}")
        # Servers without auth (local vLLM/Ollama) still need a non-empty key for the SDK.
        api_key = os.environ.get("LLM_API_KEY", "").strip() or "EMPTY"
        return cls(base_url=base_url, model=model, api_key=api_key, thinking_control=control)


def get_client(settings: LLMSettings | None = None, *, timeout: float = 600.0, max_retries: int = 2) -> OpenAI:
    """An `openai.OpenAI` client pointed at the configured endpoint.

    The long default timeout covers a Modal cold start (weights loading).
    """
    s = settings or LLMSettings.from_env()
    return OpenAI(base_url=s.base_url, api_key=s.api_key, timeout=timeout, max_retries=max_retries)


@dataclass
class ChatResult:
    message: Any  # openai ChatCompletionMessage
    content: str | None  # text with any <think> block removed
    parsed: Any | None  # json.loads(content) when a schema was requested
    tool_calls: list[Any] = field(default_factory=list)
    reasoning: str | None = None
    finish_reason: str | None = None
    usage: dict[str, int] | None = None
    latency_ms: float = 0.0
    model: str | None = None


def response_format_for(schema: type[BaseModel] | dict, name: str | None = None) -> dict:
    """OpenAI `response_format` for strict JSON-schema output."""
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        json_schema = schema.model_json_schema(by_alias=True)
        name = name or schema.__name__
    elif isinstance(schema, dict):
        json_schema = schema
        name = name or str(schema.get("title") or "output")
    else:
        raise TypeError(f"schema must be a Pydantic model class or a JSON schema dict, got {type(schema)!r}")
    return {
        "type": "json_schema",
        "json_schema": {"name": _TOOL_NAME_RE.sub("_", name)[:64], "schema": json_schema, "strict": True},
    }


def strip_think(text: str | None) -> str | None:
    """Remove <think>...</think> blocks (servers without a reasoning parser leave them in content)."""
    if text is None:
        return None
    return _THINK_RE.sub("", text).strip()


def parse_json_content(content: str | None) -> Any:
    """Parse a JSON reply, tolerating a ```json fence. Raises LLMOutputError."""
    text = strip_think(content)
    if not text:
        raise LLMOutputError("model returned empty content where JSON was required", content)
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMOutputError(f"model reply is not valid JSON: {e}", content) from e


def chat(
    messages: list[dict],
    tools: list[dict] | None = None,
    schema: type[BaseModel] | dict | None = None,
    thinking: bool = False,
    *,
    client: OpenAI | None = None,
    settings: LLMSettings | None = None,
    **kw: Any,
) -> ChatResult:
    """One chat-completions call.

    tools     OpenAI tool definitions (see `mcp_tools_to_openai`); tool_choice
              defaults to "auto" and can be overridden via kw.
    schema    Pydantic model class or JSON schema dict. Requests strict
              JSON-schema output and returns the decoded JSON in `.parsed`
              (validation against the model is the caller's job, so that a
              bad reply can be reported as MalformedCandidate).
    thinking  False (default) asks the server to skip Qwen3's <think> phase,
              using the mechanism named by LLM_THINKING_CONTROL.
    kw        passed through to `client.chat.completions.create`
              (temperature, max_tokens, seed, extra_body, ...).
    """
    model = kw.pop("model", None)
    s = settings
    if s is None and not (client is not None and model):
        s = LLMSettings.from_env()  # needed for the client and/or the model name
    client = client or get_client(s)
    params: dict[str, Any] = {"model": model or s.model, "messages": messages}
    if tools:
        params["tools"] = tools
        params["tool_choice"] = kw.pop("tool_choice", "auto")
    if schema is not None:
        params["response_format"] = response_format_for(schema)

    extra_body = dict(kw.pop("extra_body", None) or {})
    control = s.thinking_control if s is not None else "chat_template_kwargs"
    if control == "chat_template_kwargs":
        ctk = dict(extra_body.get("chat_template_kwargs") or {})
        ctk.setdefault("enable_thinking", bool(thinking))
        extra_body["chat_template_kwargs"] = ctk
    elif control == "reasoning_effort" and not thinking:
        extra_body.setdefault("reasoning_effort", "none")
    if extra_body:
        params["extra_body"] = extra_body

    t0 = time.perf_counter()
    resp = client.chat.completions.create(**params, **kw)
    latency_ms = (time.perf_counter() - t0) * 1000

    choice = resp.choices[0]
    msg = choice.message
    extra = getattr(msg, "model_extra", None) or {}
    reasoning = extra.get("reasoning_content") or extra.get("reasoning")
    content = strip_think(msg.content)
    parsed = parse_json_content(msg.content) if schema is not None else None
    usage = resp.usage.model_dump(include={"prompt_tokens", "completion_tokens", "total_tokens"}) if resp.usage else None
    return ChatResult(
        message=msg,
        content=content,
        parsed=parsed,
        tool_calls=list(msg.tool_calls or []),
        reasoning=reasoning,
        finish_reason=choice.finish_reason,
        usage=usage,
        latency_ms=latency_ms,
        model=resp.model,
    )


# ---------------------------------------------------------------------------
# Tool plumbing shared with the controller (PR 10)
# ---------------------------------------------------------------------------


def openai_tool_name(name: str, prefix: str | None = None) -> str:
    """OpenAI function names must match ^[a-zA-Z0-9_-]{1,64}$."""
    full = f"{prefix}__{name}" if prefix else name
    return _TOOL_NAME_RE.sub("_", full)[:64]


def mcp_tools_to_openai(tools: Iterable[Any], prefix: str | None = None) -> list[dict]:
    """Convert MCP tool listings (`mcp.types.Tool` or equivalent dicts) into
    OpenAI tool definitions. `prefix` namespaces tools per server
    (e.g. "macro__get_series") so three servers can't collide; split it back
    with `split_tool_name`.
    """
    out = []
    for t in tools:
        if isinstance(t, dict):
            name, desc = t["name"], t.get("description")
            schema = t.get("inputSchema") or t.get("input_schema")
        else:
            name, desc = t.name, getattr(t, "description", None)
            schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None)
        schema = dict(schema or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        out.append(
            {
                "type": "function",
                "function": {"name": openai_tool_name(name, prefix), "description": desc or "", "parameters": schema},
            }
        )
    return out


def split_tool_name(name: str) -> tuple[str | None, str]:
    """Inverse of the prefixing in `mcp_tools_to_openai`: "macro__get_series" -> ("macro", "get_series")."""
    if "__" in name:
        prefix, rest = name.split("__", 1)
        return prefix, rest
    return None, name


def assistant_message(result: ChatResult) -> dict:
    """The assistant turn to append to `messages` before sending tool results."""
    msg: dict[str, Any] = {"role": "assistant", "content": result.message.content or ""}
    if result.tool_calls:
        msg["tool_calls"] = [
            {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in result.tool_calls
        ]
    return msg


def tool_message(tool_call_id: str, content: Any) -> dict:
    """A tool-result turn. Non-string content is JSON-encoded."""
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    return {"role": "tool", "tool_call_id": tool_call_id, "content": text}


def tool_arguments(tool_call: Any) -> dict:
    """Decode a tool call's JSON arguments. Raises LLMOutputError."""
    raw = tool_call.function.arguments
    try:
        args = json.loads(raw or "{}")
    except json.JSONDecodeError as e:
        raise LLMOutputError(f"tool call {tool_call.function.name!r} has invalid JSON arguments: {e}", raw) from e
    if not isinstance(args, dict):
        raise LLMOutputError(f"tool call {tool_call.function.name!r} arguments must be a JSON object", raw)
    return args
