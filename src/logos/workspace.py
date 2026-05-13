"""Per-chat workspace: GOAL.md, STATE.md, .ralph.json, chat log, steps.

Layout per chat::

    <workspace_root>/<chat_id>/
        GOAL.md
        STATE.md
        .ralph.json
        chat/raw.ndjson
        steps/<n>/PROMPT.md
        steps/<n>/metadata.json
        steps/<n>/rollout.ndjson
"""
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import List

import aiofiles

from .types import ChatEntry, Config, RalphMeta


RECENT_LIMIT = 15
DEFAULT_STATE = "# State\n\nNo progress yet.\n"


def chat_dir(config: Config, chat_id: int) -> Path:
    return Path(config.workspace_root) / str(chat_id)


def goal_path(config: Config, chat_id: int) -> Path:
    return chat_dir(config, chat_id) / "GOAL.md"


def state_path(config: Config, chat_id: int) -> Path:
    return chat_dir(config, chat_id) / "STATE.md"


def meta_path(config: Config, chat_id: int) -> Path:
    return chat_dir(config, chat_id) / ".ralph.json"


def raw_chat_path(config: Config, chat_id: int) -> Path:
    return chat_dir(config, chat_id) / "chat" / "raw.ndjson"


def step_dir(config: Config, chat_id: int, step: int) -> Path:
    return chat_dir(config, chat_id) / "steps" / str(step)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def ensure_workspace(config: Config, chat_id: int) -> Path:
    base = chat_dir(config, chat_id)
    (base / "chat").mkdir(parents=True, exist_ok=True)
    (base / "steps").mkdir(parents=True, exist_ok=True)

    sp = state_path(config, chat_id)
    if not sp.exists():
        sp.write_text(DEFAULT_STATE)

    mp = meta_path(config, chat_id)
    if not mp.exists():
        mp.write_text(json.dumps(asdict(RalphMeta()), indent=2))

    return base


async def read_goal(config: Config, chat_id: int) -> str:
    path = goal_path(config, chat_id)
    if not path.exists():
        return ""
    return path.read_text()


async def write_goal(config: Config, chat_id: int, content: str) -> None:
    await ensure_workspace(config, chat_id)
    goal_path(config, chat_id).write_text(content)


async def read_state(config: Config, chat_id: int) -> str:
    path = state_path(config, chat_id)
    if not path.exists():
        return DEFAULT_STATE
    return path.read_text()


async def read_meta(config: Config, chat_id: int) -> RalphMeta:
    path = meta_path(config, chat_id)
    if not path.exists():
        return RalphMeta()
    data = json.loads(path.read_text())
    return RalphMeta(**data)


async def write_meta(config: Config, chat_id: int, meta: RalphMeta) -> None:
    meta_path(config, chat_id).write_text(json.dumps(asdict(meta), indent=2))


async def append_chat(config: Config, chat_id: int, entry: ChatEntry) -> None:
    await ensure_workspace(config, chat_id)
    line = json.dumps(asdict(entry), ensure_ascii=False) + "\n"
    async with aiofiles.open(raw_chat_path(config, chat_id), "a") as f:
        await f.write(line)


async def get_recent_chat(
    config: Config, chat_id: int, limit: int = RECENT_LIMIT
) -> List[ChatEntry]:
    path = raw_chat_path(config, chat_id)
    if not path.exists():
        return []
    async with aiofiles.open(path, "r") as f:
        content = await f.read()
    lines = [ln for ln in content.strip().split("\n") if ln]
    recent = lines[-limit:]
    return [ChatEntry(**json.loads(line)) for line in recent]


async def ensure_step_dir(config: Config, chat_id: int, step: int) -> Path:
    d = step_dir(config, chat_id, step)
    d.mkdir(parents=True, exist_ok=True)
    return d
