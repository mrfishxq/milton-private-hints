"""
Safe runtime configuration for Milton Private Hints.

Real tokens and private values must live in environment variables or in a
local .env file that is not committed to Git.
"""

from __future__ import annotations

import os
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent


def _load_local_env() -> None:
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _get_required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Missing required environment variable: {name}. "
            "Create a local .env file from .env.example and fill it with real values."
        )
    return value


def _get_int(name: str, default: int = 0, *, required: bool = False) -> int:
    raw = _get_required(name) if required else os.getenv(name, str(default)).strip()
    try:
        return int(raw)
    except ValueError as exc:
        raise RuntimeError(f"Environment variable {name} must be an integer.") from exc


def _split_csv(name: str) -> list[str]:
    raw = os.getenv(name, "").strip()
    return [item.strip() for item in raw.split(",") if item.strip()]


_load_local_env()

# Required bot settings.
BOT_TOKEN = _get_required("BOT_TOKEN")
ADMIN_ID = _get_int("ADMIN_ID", required=True)

# Channel settings.
PRIVATE_CHANNEL_ID = _get_int("PRIVATE_CHANNEL_ID", 0)
REQUIRED_CHANNEL_USERNAME = os.getenv("REQUIRED_CHANNEL_USERNAME", "").strip()
REQUIRED_CHANNEL_URL = os.getenv("REQUIRED_CHANNEL_URL", "").strip()

# AI assistant settings.
AI_ACCESS_PRICE = _get_int("AI_ACCESS_PRICE", 200)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini").strip()
AI_SOURCE_URLS = _split_csv("AI_SOURCE_URLS")

# Database paths.
CONTENT_DB_PATH = os.getenv("CONTENT_DB_PATH", str(BASE_DIR / "bot_database.db")).strip()
USER_DB_PATH = os.getenv("USER_DB_PATH", str(BASE_DIR / "bot_users.db")).strip()

# Public download links for the Windows client.
APP_DOWNLOAD_URL = os.getenv(
    "APP_DOWNLOAD_URL",
    os.getenv("PRIVATE_INSTALLER_DOWNLOAD_URL", "https://example.com/download"),
).strip()
APP_DOWNLOAD_ZIP_URL = os.getenv("APP_DOWNLOAD_ZIP_URL", "").strip()
