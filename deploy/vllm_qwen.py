"""Qwen3-8B on vLLM's OpenAI-compatible server, deployed on Modal (PR 9).

The controller talks to this through the generic client in `aipm.llm`, so
any other OpenAI-compatible endpoint (Ollama, HF router, Together, ...) is a
drop-in replacement via LLM_BASE_URL / LLM_MODEL / LLM_API_KEY.

One-time setup
--------------
    uv run modal setup                      # if not logged in yet
    uv run modal secret create aipm-vllm VLLM_API_KEY=$(openssl rand -hex 24)

Optionally add HF_TOKEN=<token> to that secret (Qwen3-8B is public; a token
only avoids anonymous Hugging Face rate limits on the first download).

Deploy (starts nothing until the first request)
-----------------------------------------------
    uv run modal deploy deploy/vllm_qwen.py

Modal prints the URL, of the form
    https://<workspace>--aipm-vllm-qwen3-serve.modal.run
Put this in .env (note the /v1 suffix):
    LLM_BASE_URL=https://<workspace>--aipm-vllm-qwen3-serve.modal.run/v1
    LLM_MODEL=Qwen/Qwen3-8B
    LLM_API_KEY=<the VLLM_API_KEY value from the secret>
Then check it end to end:
    uv run python scripts/llm_smoke.py

Cost and idle behaviour
-----------------------
- Billed per second only while a container is up. Default GPU is an A10G
  (24 GB, about $1.10/hr on Modal's price list; check modal.com/pricing).
  Override with AIPM_GPU=L4 (about $0.80/hr, but roughly half the memory
  bandwidth, so slower decoding) or AIPM_GPU=L40S (faster, about $2/hr).
- scaledown_window=300: the container shuts down after 5 idle minutes, so an
  evaluation batch stays warm between calls but nothing burns overnight.
- Cold start: first ever start downloads ~16 GB of weights into the
  `huggingface-cache` Volume (several minutes); later cold starts load from
  the Volume (typically 1-3 minutes). Send one warm-up request before a demo.
- Stop it any time: `uv run modal app stop aipm-vllm-qwen3`.

Server flags (verified against the vLLM and Qwen docs, 2026-12)
---------------------------------------------------------------
--enable-auto-tool-choice --tool-call-parser hermes
    Qwen3's chat template emits Hermes-style tool calls; vLLM only parses
    them into `tool_calls` when auto tool choice is enabled.
--reasoning-parser qwen3
    Moves <think>...</think> into the message's reasoning field instead of
    `content`. The client additionally disables thinking per request via
    chat_template_kwargs={"enable_thinking": False} for structured calls.
--max-model-len 16384
    bf16 weights take ~16.4 GB of the 24 GB card; 16k tokens of KV cache
    (~150 KB/token for Qwen3-8B's GQA layout, ~2.4 GB) fit comfortably.
"""

from __future__ import annotations

import os
import subprocess

import modal

MODEL_NAME = "Qwen/Qwen3-8B"
VLLM_VERSION = "0.34.0"  # pinned; flags above checked against the current vLLM docs
GPU = os.environ.get("AIPM_GPU", "A10G")
PORT = 8000
MAX_MODEL_LEN = 16384
MINUTES = 60

image = (
    modal.Image.from_registry("nvidia/cuda:12.8.1-devel-ubuntu22.04", add_python="3.12")
    .entrypoint([])
    .uv_pip_install(f"vllm=={VLLM_VERSION}", "huggingface_hub")
)

hf_cache = modal.Volume.from_name("huggingface-cache", create_if_missing=True)
vllm_cache = modal.Volume.from_name("vllm-cache", create_if_missing=True)

app = modal.App("aipm-vllm-qwen3")


def vllm_command() -> list[str]:
    """The `vllm serve` invocation. Separate so tests can check the flags."""
    return [
        "vllm",
        "serve",
        MODEL_NAME,
        "--served-model-name",
        MODEL_NAME,
        "--host",
        "0.0.0.0",
        "--port",
        str(PORT),
        "--max-model-len",
        str(MAX_MODEL_LEN),
        "--gpu-memory-utilization",
        "0.92",
        "--enable-auto-tool-choice",
        "--tool-call-parser",
        "hermes",
        "--reasoning-parser",
        "qwen3",
        "--api-key",
        os.environ.get("VLLM_API_KEY", ""),
    ]


@app.function(
    image=image,
    gpu=GPU,
    volumes={"/root/.cache/huggingface": hf_cache, "/root/.cache/vllm": vllm_cache},
    secrets=[modal.Secret.from_name("aipm-vllm")],
    scaledown_window=5 * MINUTES,
    timeout=60 * MINUTES,
    max_containers=1,
)
@modal.concurrent(max_inputs=32)
@modal.web_server(port=PORT, startup_timeout=20 * MINUTES)
def serve() -> None:
    if not os.environ.get("VLLM_API_KEY"):
        raise RuntimeError("VLLM_API_KEY missing: create the aipm-vllm secret (see module docstring)")
    subprocess.Popen(vllm_command())


@app.local_entrypoint()
def warmup() -> None:
    """`uv run modal run deploy/vllm_qwen.py` -- starts a GPU container (billed)
    and waits until /health responds. Use before a demo, not in CI."""
    import time
    import urllib.request

    url = serve.get_web_url()
    deadline = time.time() + 20 * MINUTES
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=10) as r:
                if r.status == 200:
                    print(f"ready: {url}/v1")
                    return
        except Exception:
            pass
        time.sleep(10)
    raise SystemExit("vLLM server did not become healthy within 20 minutes")
