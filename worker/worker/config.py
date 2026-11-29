"""Settings, read from environment variables or the repo's .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    """Fill os.environ from KEY=VALUE lines; real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    whisper_model: str = "small"
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        _load_dotenv(REPO_ROOT / ".env")
        return cls(
            # Must point at the same folder as the bot's DATA_DIR.
            data_dir=(REPO_ROOT / os.environ.get("DATA_DIR", "data")).resolve(),
            whisper_model=os.environ.get("WHISPER_MODEL", "small"),
            llm_base_url=os.environ.get("LLM_BASE_URL") or None,
            llm_api_key=os.environ.get("LLM_API_KEY") or None,
            llm_model=os.environ.get("LLM_MODEL") or None,
        )
