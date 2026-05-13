"""Text-to-speech HTTP client (streaming).

Contract: POST JSON ``{"text": "...", "format": "ogg_opus"}`` to ``TTS_URL``.
Optional ``X-Token`` header. Response: streamed audio bytes (OGG/Opus).

When ``TTS_URL`` is unset the iterator is empty so callers can fall back to
text-only delivery.
"""
import logging
from typing import AsyncIterator

import httpx

from .types import Config

log = logging.getLogger(__name__)


async def stream_speech(config: Config, text: str) -> AsyncIterator[bytes]:
    if not config.tts_url:
        log.warning("TTS_URL not set — skipping speech (%r)", text[:60])
        return

    headers = {"Content-Type": "application/json"}
    if config.tts_token:
        headers["X-Token"] = config.tts_token

    async with httpx.AsyncClient(timeout=60.0) as client:
        async with client.stream(
            "POST",
            config.tts_url,
            json={"text": text, "format": "ogg_opus"},
            headers=headers,
        ) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                if chunk:
                    yield chunk


async def collect_speech(config: Config, text: str) -> bytes:
    """Buffer the full TTS stream into a single bytes object."""
    out = bytearray()
    async for chunk in stream_speech(config, text):
        out.extend(chunk)
    return bytes(out)
