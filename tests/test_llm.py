"""Offline tests for aipm.llm: a fake client records the request and returns a
canned ChatCompletion, so no network or model is involved."""

import importlib.util
import json
from pathlib import Path

import mcp.types as mt
import pytest
from openai.types.chat import ChatCompletion

from aipm.llm import (
    LLMConfigError,
    LLMOutputError,
    LLMSettings,
    assistant_message,
    chat,
    get_client,
    mcp_tools_to_openai,
    response_format_for,
    split_tool_name,
    strip_think,
    tool_arguments,
    tool_message,
)
from aipm.models import Candidate

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = LLMSettings(base_url="http://fake/v1", model="Qwen/Qwen3-8B", api_key="k")


def _completion(content=None, tool_calls=None, **message_extra) -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "c1",
            "object": "chat.completion",
            "created": 0,
            "model": "Qwen/Qwen3-8B",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "tool_calls" if tool_calls else "stop",
                    "message": {"role": "assistant", "content": content, "tool_calls": tool_calls, **message_extra},
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )


class FakeClient:
    def __init__(self, response: ChatCompletion):
        self.response = response
        self.calls: list[dict] = []
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


# --- configuration -----------------------------------------------------------


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "qwen3:8b")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.delenv("LLM_THINKING_CONTROL", raising=False)
    s = LLMSettings.from_env()
    assert (s.base_url, s.model, s.api_key, s.thinking_control) == (
        "http://localhost:11434/v1", "qwen3:8b", "EMPTY", "chat_template_kwargs")
    client = get_client(s)
    assert str(client.base_url).rstrip("/") == "http://localhost:11434/v1"


def test_settings_missing_env_raises(monkeypatch):
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.setenv("LLM_MODEL", "x")
    with pytest.raises(LLMConfigError):
        LLMSettings.from_env()


def test_settings_rejects_unknown_thinking_control(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://x/v1")
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("LLM_THINKING_CONTROL", "magic")
    with pytest.raises(LLMConfigError):
        LLMSettings.from_env()


# --- request shape -----------------------------------------------------------


def test_schema_becomes_strict_json_schema_response_format():
    rf = response_format_for(Candidate)
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "Candidate"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"]["additionalProperties"] is False
    committed = json.loads((Path(__file__).parents[1] / "schemas" / "candidate.schema.json").read_text())
    assert rf["json_schema"]["schema"] == committed
    assert response_format_for({"title": "my schema", "type": "object"})["json_schema"]["name"] == "my_schema"
    with pytest.raises(TypeError):
        response_format_for("nope")


def test_thinking_disabled_by_default_and_extra_body_merged():
    fake = FakeClient(_completion("hi"))
    chat([{"role": "user", "content": "x"}], client=fake, settings=SETTINGS,
         extra_body={"top_k": 20, "chat_template_kwargs": {"foo": 1}}, temperature=0)
    sent = fake.calls[0]
    assert sent["model"] == "Qwen/Qwen3-8B"
    assert sent["temperature"] == 0
    assert sent["extra_body"] == {"top_k": 20, "chat_template_kwargs": {"foo": 1, "enable_thinking": False}}
    assert "tools" not in sent and "response_format" not in sent


def test_thinking_enabled_and_control_none():
    fake = FakeClient(_completion("hi"))
    chat([], client=fake, settings=SETTINGS, thinking=True)
    assert fake.calls[0]["extra_body"]["chat_template_kwargs"]["enable_thinking"] is True
    none = LLMSettings(base_url="u", model="m", api_key="k", thinking_control="none")
    chat([], client=fake, settings=none)
    assert "extra_body" not in fake.calls[1]


def test_thinking_control_reasoning_effort_for_ollama():
    fake = FakeClient(_completion("hi"))
    ollama = LLMSettings(base_url="u", model="m", api_key="k", thinking_control="reasoning_effort")
    chat([], client=fake, settings=ollama)
    assert fake.calls[0]["extra_body"] == {"reasoning_effort": "none"}
    chat([], client=fake, settings=ollama, thinking=True)
    assert "extra_body" not in fake.calls[1]


def test_reasoning_effort_control_from_env(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "qwen3:8b")
    monkeypatch.setenv("LLM_THINKING_CONTROL", "reasoning_effort")
    assert LLMSettings.from_env().thinking_control == "reasoning_effort"


def test_tools_passed_with_auto_choice():
    fake = FakeClient(_completion("hi"))
    tools = [{"type": "function", "function": {"name": "f", "description": "", "parameters": {"type": "object", "properties": {}}}}]
    chat([], tools=tools, client=fake, settings=SETTINGS)
    assert fake.calls[0]["tools"] == tools and fake.calls[0]["tool_choice"] == "auto"
    chat([], tools=tools, client=fake, settings=SETTINGS, tool_choice="required")
    assert fake.calls[1]["tool_choice"] == "required"


# --- response handling -------------------------------------------------------


def test_schema_reply_parsed_and_metadata_returned():
    cand = (FIXTURES / "valid_candidate.json").read_text()
    fake = FakeClient(_completion(cand, reasoning_content="thought about it"))
    res = chat([], schema=Candidate, client=fake, settings=SETTINGS)
    assert Candidate.model_validate(res.parsed).cash_bps() == 900
    assert res.usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    assert res.reasoning == "thought about it"
    assert res.latency_ms >= 0 and res.finish_reason == "stop"


def test_think_block_and_code_fence_tolerated():
    fake = FakeClient(_completion('<think>hmm</think>\n```json\n{"a": 1}\n```'))
    res = chat([], schema={"type": "object"}, client=fake, settings=SETTINGS)
    assert res.parsed == {"a": 1}
    assert strip_think("<think>x</think> hello") == "hello"


@pytest.mark.parametrize("content", ["not json", "", None, '{"a": 1'])
def test_unparseable_reply_raises_with_raw(content):
    fake = FakeClient(_completion(content))
    with pytest.raises(LLMOutputError) as ei:
        chat([], schema=Candidate, client=fake, settings=SETTINGS)
    assert ei.value.raw == content


def test_tool_call_round_trip_helpers():
    tc = {"id": "call_1", "type": "function", "function": {"name": "prices__get_prices", "arguments": '{"ticker": "SPY"}'}}
    fake = FakeClient(_completion(None, tool_calls=[tc]))
    res = chat([], tools=[{"type": "function", "function": {"name": "prices__get_prices"}}], client=fake, settings=SETTINGS)
    assert res.parsed is None and len(res.tool_calls) == 1
    assert tool_arguments(res.tool_calls[0]) == {"ticker": "SPY"}
    am = assistant_message(res)
    assert am["role"] == "assistant" and am["tool_calls"][0]["function"]["name"] == "prices__get_prices"
    assert tool_message("call_1", {"close": 1.5}) == {"role": "tool", "tool_call_id": "call_1", "content": '{"close": 1.5}'}


def test_bad_tool_arguments_raise():
    tc = {"id": "c", "type": "function", "function": {"name": "f", "arguments": "{oops"}}
    res = chat([], client=FakeClient(_completion(None, tool_calls=[tc])), settings=SETTINGS)
    with pytest.raises(LLMOutputError):
        tool_arguments(res.tool_calls[0])


# --- MCP -> OpenAI tools ------------------------------------------------------


def test_mcp_tools_to_openai():
    tools = [
        mt.Tool(name="get_series", description="A FRED series",
                inputSchema={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}),
        mt.Tool(name="list.series", inputSchema={"type": "object"}),
        {"name": "get_headlines", "description": "News", "inputSchema": {"type": "object", "properties": {}}},
    ]
    out = mcp_tools_to_openai(tools, prefix="macro")
    assert out[0] == {
        "type": "function",
        "function": {
            "name": "macro__get_series",
            "description": "A FRED series",
            "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
        },
    }
    assert out[1]["function"]["name"] == "macro__list_series"  # sanitized
    assert out[1]["function"]["parameters"] == {"type": "object", "properties": {}}
    assert out[2]["function"]["name"] == "macro__get_headlines"
    assert split_tool_name("macro__get_series") == ("macro", "get_series")
    assert split_tool_name("plain") == (None, "plain")


# --- Modal deployment (import only; nothing is deployed) ---------------------


def test_vllm_command_has_qwen3_tool_and_reasoning_flags(monkeypatch):
    monkeypatch.setenv("VLLM_API_KEY", "secret")
    path = Path(__file__).parents[1] / "deploy" / "vllm_qwen.py"
    spec = importlib.util.spec_from_file_location("vllm_qwen", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cmd = mod.vllm_command()
    joined = " ".join(cmd)
    for flag in ["--enable-auto-tool-choice", "--tool-call-parser hermes", "--reasoning-parser qwen3",
                 "--served-model-name Qwen/Qwen3-8B", "--api-key secret", "--max-model-len 16384"]:
        assert flag in joined
