"""Config and env loading shared by all ingestion modules."""

from __future__ import annotations

import os
from pathlib import Path
from functools import lru_cache

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).parents[2]
SOURCES_YAML = REPO_ROOT / "config" / "sources.yaml"

load_dotenv(REPO_ROOT / ".env")


@lru_cache(maxsize=1)
def load_sources() -> dict:
    return yaml.safe_load(SOURCES_YAML.read_text())


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"{name} is not set. Copy .env.example to .env and fill it in."
        )
    return value
