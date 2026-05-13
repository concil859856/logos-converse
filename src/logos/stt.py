"""Speech-to-text HTTP client.

Contract: POST raw audio bytes (typically OGG/Opus for Telegram voice notes)
to ``STT_URL``. Optional ``X-Token`` header. Response JSON ``{"text": "..."}``.

When ``STT_URL`` is unset the function returns a placeholder string so the rest
of the pipeline can be exercised without a real endpoint.
"""
import logging

import httpx

from .types import Config

log = logging.getLogger(__name__)


async def transcribe(config: Config, audio: bytes, mime: str = "audio/ogg") -> str:
    if not config.stt_url:
        log.warning("STT_URL not set — returning placeholder transcription")
        return "[stt placeholder — set STT_URL]"

    headers = {"Content-Type": mime}
    if config.stt_token:
        headers["X-Token"] = config.stt_token

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(config.stt_url, content=audio, headers=headers)
        resp.raise_for_status()
        data = resp.json()

    text = data.get("text") or data.get("transcription") or ""
    return text.strip()
