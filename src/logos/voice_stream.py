"""Streaming text → (speak | drop) splitter and delivery pipeline.

The agent's output is a stream of text deltas. We classify each piece of it:

* **speak** — prose. Chunked on sentence boundaries, fed to TTS, delivered as
  Telegram voice notes.
* **drop**  — content inside ``` fenced code blocks ```. Delivered as a
  Telegram text message (never read aloud).

TTS calls for sentence ``N`` and sentence ``N+1`` can be in flight in parallel.
Delivery to Telegram is serialized per chat so audio arrives in order.
"""
import asyncio
import logging
import re
from typing import Awaitable, Callable, List, Tuple

from . import tts
from .types import Config

log = logging.getLogger(__name__)


SendVoice = Callable[[bytes], Awaitable[None]]
SendDrop = Callable[[str], Awaitable[None]]


Segment = Tuple[str, str]  # ("speak" | "drop", content)


_INLINE_MD = [
    (re.compile(r"`([^`]+)`"), r"\1"),
    (re.compile(r"\*\*([^*]+)\*\*"), r"\1"),
    (re.compile(r"\*([^*]+)\*"), r"\1"),
    (re.compile(r"__([^_]+)__"), r"\1"),
    (re.compile(r"~~([^~]+)~~"), r"\1"),
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"),
]
_LINE_MD = [
    (re.compile(r"^#{1,6}\s+", re.MULTILINE), ""),
    (re.compile(r"^[-*]\s+", re.MULTILINE), ""),
    (re.compile(r"^\d+\.\s+", re.MULTILINE), ""),
    (re.compile(r"^>\s+", re.MULTILINE), ""),
]


def _strip_markdown(text: str) -> str:
    out = text
    for pat, repl in _INLINE_MD:
        out = pat.sub(repl, out)
    for pat, repl in _LINE_MD:
        out = pat.sub(repl, out)
    return out


def _split_sentences(text: str) -> tuple[List[str], str]:
    """Split into complete sentences + remainder.

    A sentence ends at ``.``, ``!``, or ``?`` followed by whitespace, or at a
    blank line (double newline).
    """
    sentences: List[str] = []
    last = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch in ".!?":
            j = i + 1
            while j < len(text) and text[j] in ".!?":
                j += 1
            if j == len(text):
                break
            if text[j] in " \n\t":
                chunk = text[last:j].strip()
                if chunk:
                    sentences.append(chunk)
                last = j
                i = j
                continue
        elif ch == "\n" and i + 1 < len(text) and text[i + 1] == "\n":
            chunk = text[last:i].strip()
            if chunk:
                sentences.append(chunk)
            last = i + 2
            i = i + 2
            continue
        i += 1
    return sentences, text[last:]


class VoiceSegmenter:
    """Stateful streaming segmenter.

    Feed deltas in with :meth:`feed`; call :meth:`flush` at end of stream.
    Both return a list of ready segments in the order they should be delivered.
    """

    def __init__(self) -> None:
        self._buf = ""
        self._in_fence = False
        self._fence_body = ""

    def feed(self, text: str) -> List[Segment]:
        self._buf += text
        return self._drain()

    def flush(self) -> List[Segment]:
        out = self._drain()
        if self._in_fence:
            body = self._fence_body + self._buf
            self._buf = ""
            self._fence_body = ""
            self._in_fence = False
            stripped = body.strip("\n")
            if stripped:
                out.append(("drop", stripped))
        elif self._buf.strip():
            cleaned = _strip_markdown(self._buf).strip()
            if cleaned:
                out.append(("speak", cleaned))
            self._buf = ""
        return out

    def _drain(self) -> List[Segment]:
        out: List[Segment] = []
        while True:
            if self._in_fence:
                idx = self._find_fence_line(self._buf)
                if idx < 0:
                    self._fence_body += self._buf
                    self._buf = ""
                    break
                self._fence_body += self._buf[:idx]
                line_end = self._buf.find("\n", idx)
                consumed_to = line_end + 1 if line_end >= 0 else len(self._buf)
                self._buf = self._buf[consumed_to:]
                content = self._fence_body.strip("\n")
                self._fence_body = ""
                self._in_fence = False
                if content.strip():
                    out.append(("drop", content))
                continue

            idx = self._find_fence_line(self._buf)
            if idx < 0:
                sentences, remainder = _split_sentences(self._buf)
                self._buf = remainder
                for s in sentences:
                    cleaned = _strip_markdown(s).strip()
                    if cleaned:
                        out.append(("speak", cleaned))
                break

            before = self._buf[:idx]
            if before.strip():
                sentences, remainder = _split_sentences(before)
                for s in sentences:
                    cleaned = _strip_markdown(s).strip()
                    if cleaned:
                        out.append(("speak", cleaned))
                rest = remainder.strip()
                if rest:
                    cleaned = _strip_markdown(rest).strip()
                    if cleaned:
                        out.append(("speak", cleaned))

            line_end = self._buf.find("\n", idx)
            if line_end < 0:
                # Opening fence not on a complete line yet — wait for more
                self._buf = self._buf[idx:]
                break
            self._buf = self._buf[line_end + 1:]
            self._fence_body = ""
            self._in_fence = True

        return out

    @staticmethod
    def _find_fence_line(text: str) -> int:
        """Return the index of a ``\\n```...`` sequence (or 0 if text starts with ```)."""
        if text.startswith("```"):
            return 0
        i = text.find("\n```")
        return i + 1 if i >= 0 else -1


class VoicePipeline:
    """Pipelines a streaming segmenter through TTS and ordered Telegram delivery.

    TTS requests run in parallel; delivery is serialized via a chain of awaited
    tasks so voice notes always arrive in the order they were spoken.
    """

    def __init__(
        self,
        config: Config,
        *,
        send_voice: SendVoice,
        send_drop: SendDrop,
    ) -> None:
        self.config = config
        self.send_voice = send_voice
        self.send_drop = send_drop
        self._segmenter = VoiceSegmenter()
        self._tail: asyncio.Future[None] | None = None

    async def push(self, delta: str) -> None:
        for kind, content in self._segmenter.feed(delta):
            self._enqueue(kind, content)

    async def finish(self) -> None:
        for kind, content in self._segmenter.flush():
            self._enqueue(kind, content)
        if self._tail is not None:
            try:
                await self._tail
            except Exception:
                log.exception("voice pipeline tail failed")
        self._tail = None

    def _enqueue(self, kind: str, content: str) -> None:
        prev = self._tail

        async def deliver() -> None:
            if kind == "drop":
                if prev is not None:
                    await prev
                try:
                    await self.send_drop(content)
                except Exception:
                    log.exception("send_drop failed")
                return

            # speak — start TTS now (in parallel with prev), deliver after prev
            audio_task = asyncio.create_task(tts.collect_speech(self.config, content))
            if prev is not None:
                try:
                    await prev
                except Exception:
                    pass
            try:
                audio = await audio_task
            except Exception:
                log.exception("TTS failed; falling back to text drop")
                await self.send_drop(content)
                return
            if not audio:
                # TTS not configured (or empty) — text fallback so the user
                # still sees the message.
                await self.send_drop(content)
                return
            try:
                await self.send_voice(audio)
            except Exception:
                log.exception("send_voice failed")

        self._tail = asyncio.create_task(deliver())
