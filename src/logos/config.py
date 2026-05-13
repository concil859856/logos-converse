import os
from pathlib import Path

from dotenv import load_dotenv

from .types import Config


def load_config() -> Config:
    load_dotenv()

    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is required (set in .env or env)")

    raw_allowed = os.environ.get("ALLOWED_CHAT_IDS", "")
    allowed = frozenset(
        int(part) for part in raw_allowed.split(",") if part.strip()
    )

    workspace_root = str(Path(os.environ.get("WORKSPACE_ROOT", "./workspace")).resolve())
    claude_cli = os.environ.get("CLAUDE_CLI", "claude")

    return Config(
        telegram_bot_token=token,
        allowed_chat_ids=allowed,
        workspace_root=workspace_root,
        claude_cli=claude_cli,
        stt_url=os.environ.get("STT_URL") or None,
        stt_token=os.environ.get("STT_TOKEN") or None,
        tts_url=os.environ.get("TTS_URL") or None,
        tts_token=os.environ.get("TTS_TOKEN") or None,
    )
