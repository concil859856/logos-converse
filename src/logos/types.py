from dataclasses import dataclass
from typing import Literal, Optional


LoopState = Literal["idle", "running", "paused", "sleeping", "error", "closed"]


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    allowed_chat_ids: frozenset[int]
    workspace_root: str
    claude_cli: str
    stt_url: Optional[str]
    stt_token: Optional[str]
    tts_url: Optional[str]
    tts_token: Optional[str]


@dataclass
class ChatEntry:
    ts: str
    role: Literal["user", "assistant", "system"]
    content: str
    author: Optional[str] = None


@dataclass
class RalphMeta:
    state: LoopState = "idle"
    delay_seconds: int = 60
    step_count: int = 0
    error_count: int = 0
    last_step_at: str = ""
    current_step: Optional[int] = None


@dataclass
class AgentResult:
    output: str
    stderr: str
    exit_code: int
    duration_ms: int
    prompt_length: int
