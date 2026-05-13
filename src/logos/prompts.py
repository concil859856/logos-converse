"""Prompt builders for the loop step and one-shot chat replies.

Both prompt variants embed the same voice-output convention: the agent's prose
is spoken aloud, content inside fenced code blocks is dropped into the chat as
a text message.
"""
from typing import List

from .types import ChatEntry, Config


MAX_ENTRY_CHARS = 4_000
PROMPT_BUDGET = 100_000


VOICE_OUTPUT_INSTRUCTIONS = """\
## Voice Output Protocol

You are talking to the user over Telegram voice messages. The system speaks
your prose aloud via TTS, but it does NOT read fenced code blocks — those are
posted to the chat as text messages.

Think of it like a phone call: you talk normally, and when something is hard
to say out loud (code, file paths, commands, math, tables, URLs, long lists),
you briefly announce it in prose and then put the raw content in a fenced
block so the system can drop it in the chat for the user to see.

Rules:
- Speak in clear, short conversational sentences. No bullet lists or headings
  in your spoken parts.
- For anything that doesn't read well aloud: say something like "I'll drop
  the script in the chat" or "the path is in the chat", then put the raw
  thing in a ```fenced``` block.
- Do NOT narrate the fence markers (no "backtick backtick backtick"). Just
  announce the drop and let the block do the work.
- The agent decides what gets dropped — when in doubt, drop it.
"""


def format_chat(entries: List[ChatEntry]) -> str:
    return "\n".join(
        f"[{e.author or e.role}]: {e.content}" for e in entries
    )


def truncate_entries(entries: List[ChatEntry]) -> List[ChatEntry]:
    out: List[ChatEntry] = []
    for e in entries:
        if len(e.content) <= MAX_ENTRY_CHARS:
            out.append(e)
        else:
            out.append(ChatEntry(
                ts=e.ts,
                role=e.role,
                author=e.author,
                content=e.content[:MAX_ENTRY_CHARS] + "\n…(truncated)",
            ))
    return out


def _trim(parts: List[str], budget: int = PROMPT_BUDGET) -> str:
    text = "\n\n".join(parts)
    if len(text) <= budget:
        return text
    pin, *middle, instructions = parts
    while middle and len("\n\n".join([pin, *middle, instructions])) > budget:
        middle.pop(0)
    return "\n\n".join([pin, *middle, instructions])


def _find_last_user(entries: List[ChatEntry]) -> int:
    for i in range(len(entries) - 1, -1, -1):
        if entries[i].role == "user":
            return i
    return -1


def build_loop_prompt(
    *,
    config: Config,
    chat_id: int,
    cwd: str,
    workspace_dir: str,
    goal: str,
    state: str,
    recent: List[ChatEntry],
) -> str:
    parts: List[str] = [
        (
            "You are Logos, an autonomous coding agent on a Ralph loop.\n"
            f"Working directory: {cwd}\n"
            f"Workspace data:    {workspace_dir}\n"
            "Each step you take one meaningful action, update STATE.md with "
            "durable progress, and narrate what changed."
        )
    ]

    if goal.strip():
        parts.append(f"Goal:\n{goal.strip()}")
    if state.strip():
        parts.append(f"State:\n{state.strip()}")
    if recent:
        parts.append(f"Recent chat:\n{format_chat(truncate_entries(recent))}")

    parts.append(VOICE_OUTPUT_INSTRUCTIONS)

    parts.append(
        "Advance the goal by one meaningful step. Update STATE.md. Then "
        "narrate what you changed and what's next in conversational prose. "
        "Remember: prose is spoken, ```fenced``` blocks are dropped in chat."
    )

    return _trim(parts)


def build_chat_prompt(
    *,
    config: Config,
    chat_id: int,
    cwd: str,
    workspace_dir: str,
    goal: str,
    state: str,
    recent: List[ChatEntry],
) -> str:
    parts: List[str] = [
        (
            "You are Logos, an autonomous coding agent.\n"
            f"Working directory: {cwd}\n"
            f"Workspace data:    {workspace_dir}"
        )
    ]

    if goal.strip():
        parts.append(f"Current goal:\n{goal.strip()}")
    if state.strip():
        parts.append(f"State:\n{state.strip()}")

    last_user = _find_last_user(recent)
    current = recent[last_user] if last_user >= 0 else None
    prior = recent[:last_user] if last_user >= 0 else recent

    if prior:
        parts.append(
            "Prior chat (context only — do not reply to these):\n"
            + format_chat(truncate_entries(prior))
        )

    if current:
        parts.append(
            "## CURRENT MESSAGE\n"
            f"From: {current.author or 'user'}\n"
            f"Content:\n{current.content}\n\n"
            "Reply to THIS message."
        )

    parts.append(VOICE_OUTPUT_INSTRUCTIONS)
    parts.append("Be concise. Conversational tone.")

    return _trim(parts)
