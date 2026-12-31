"""Settings. Defaults work with no config file; override with environment variables.

Everything runs on this computer: the database lives in ./data (git-ignored),
Telegram secrets live outside the repository (see mit/telegram/secure_store.py).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv("MIT_DATA", ROOT / "data"))


@dataclass
class Settings:
    db_path: Path = DATA / "terminal.db"
    mock_db_path: Path = DATA / "mock.db"
    host: str = "127.0.0.1"                     # never listen on the network by default
    port: int = int(os.getenv("MIT_PORT", "8050"))   # 8000 is often taken by other local apps
    poll_seconds: int = int(os.getenv("MIT_POLL_SECONDS", "60"))
    # AI: a free local model through Ollama. Nothing paid is used unless you change this yourself.
    ai_provider: str = os.getenv("MIT_AI_PROVIDER", "ollama")      # ollama | none
    ollama_url: str = os.getenv("MIT_OLLAMA_URL", "http://127.0.0.1:11434")
    ollama_model: str = os.getenv("MIT_OLLAMA_MODEL", "qwen2.5:7b")
    ai_timeout: int = int(os.getenv("MIT_AI_TIMEOUT", "180"))
    # Telegram account mode stays off until the owner has approved the security review.
    telegram_account_enabled: bool = os.getenv("MIT_TELEGRAM_ACCOUNT", "") == "approved"
    use_bse: bool = os.getenv("MIT_USE_BSE", "") == "1"   # BSE refused automated requests in tests
    equity_csv: Path = DATA / "EQUITY_L.csv"
    extra: dict = field(default_factory=dict)


def load() -> Settings:
    s = Settings()
    s.db_path.parent.mkdir(parents=True, exist_ok=True)
    return s
