"""Per-chat ordered Telegram sender.

Serializing per chat keeps message order intact — voice notes need to arrive
in the order they were generated — and bounds the in-flight requests to one
per chat so we don't blast Telegram's per-chat rate limit (~1 msg/sec).
"""
import asyncio
import html
import logging
from io import BytesIO

from telegram import Bot
from telegram.constants import ParseMode

log = logging.getLogger(__name__)


class SendQueue:
    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock(self, chat_id: int) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[chat_id] = lock
        return lock

    async def send_text(self, chat_id: int, text: str) -> None:
        if not text.strip():
            return
        async with self._lock(chat_id):
            try:
                await self.bot.send_message(chat_id=chat_id, text=text)
            except Exception:
                log.exception("send_text failed (chat=%d)", chat_id)

    async def send_drop(self, chat_id: int, content: str) -> None:
        """Send a 'drop in chat' code block — rendered as monospace."""
        if not content.strip():
            return
        body = html.escape(content)
        payload = f"<pre>{body}</pre>"
        async with self._lock(chat_id):
            try:
                await self.bot.send_message(
                    chat_id=chat_id,
                    text=payload,
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                log.exception("send_drop failed (chat=%d)", chat_id)

    async def send_voice(self, chat_id: int, audio: bytes) -> None:
        if not audio:
            return
        async with self._lock(chat_id):
            try:
                await self.bot.send_voice(chat_id=chat_id, voice=BytesIO(audio))
            except Exception:
                log.exception("send_voice failed (chat=%d)", chat_id)
