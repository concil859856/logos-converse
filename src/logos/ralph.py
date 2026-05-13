"""The Ralph loop: continuously advance GOAL.md, one ``claude`` invocation per step.

Each step is a fresh ``claude`` invocation. Between steps the agent persists
durable progress in ``STATE.md``. The loop pauses between steps for
``delay_seconds`` (configurable per chat).
"""
import asyncio
import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from . import agent, workspace
from .prompts import build_loop_prompt
from .types import ChatEntry, Config
from .voice_stream import VoicePipeline

log = logging.getLogger(__name__)


PipelineFactory = Callable[[int], VoicePipeline]
SendText = Callable[[int, str], Awaitable[None]]


@dataclass
class ActiveLoop:
    chat_id: int
    started_at: str
    stop_event: asyncio.Event


_active: dict[int, ActiveLoop] = {}


def get_active_loops() -> dict[int, ActiveLoop]:
    return _active


def agent_key(chat_id: int) -> str:
    return f"chat:{chat_id}"


async def start_loop(
    config: Config,
    chat_id: int,
    pipeline_factory: PipelineFactory,
    send_text: SendText,
) -> bool:
    if chat_id in _active:
        return False

    await workspace.ensure_workspace(config, chat_id)
    meta = await workspace.read_meta(config, chat_id)
    meta.state = "running"
    meta.error_count = 0
    await workspace.write_meta(config, chat_id, meta)

    loop = ActiveLoop(
        chat_id=chat_id,
        started_at=workspace.now_iso(),
        stop_event=asyncio.Event(),
    )
    _active[chat_id] = loop
    asyncio.create_task(_loop_runner(config, chat_id, loop, pipeline_factory, send_text))
    log.info("loop started (chat=%d)", chat_id)
    return True


async def pause_loop(config: Config, chat_id: int) -> bool:
    loop = _active.pop(chat_id, None)
    if loop is not None:
        loop.stop_event.set()
    await agent.kill_agent(agent_key(chat_id))
    try:
        meta = await workspace.read_meta(config, chat_id)
        meta.state = "paused"
        await workspace.write_meta(config, chat_id, meta)
    except FileNotFoundError:
        return False
    log.info("loop paused (chat=%d)", chat_id)
    return loop is not None


async def set_delay(config: Config, chat_id: int, seconds: int) -> None:
    meta = await workspace.read_meta(config, chat_id)
    meta.delay_seconds = max(0, seconds)
    await workspace.write_meta(config, chat_id, meta)


async def run_single_step(
    config: Config,
    chat_id: int,
    pipeline_factory: PipelineFactory,
) -> None:
    meta = await workspace.read_meta(config, chat_id)
    step = meta.step_count + 1
    meta.current_step = step
    await workspace.write_meta(config, chat_id, meta)
    try:
        await _execute_step(config, chat_id, step, pipeline_factory)
        meta = await workspace.read_meta(config, chat_id)
        meta.step_count = step
        meta.last_step_at = workspace.now_iso()
        meta.current_step = None
        await workspace.write_meta(config, chat_id, meta)
    except Exception:
        meta = await workspace.read_meta(config, chat_id)
        meta.current_step = None
        await workspace.write_meta(config, chat_id, meta)
        raise


async def _execute_step(
    config: Config,
    chat_id: int,
    step: int,
    pipeline_factory: PipelineFactory,
) -> None:
    ws_dir = workspace.chat_dir(config, chat_id)
    goal = await workspace.read_goal(config, chat_id)
    state = await workspace.read_state(config, chat_id)
    recent = await workspace.get_recent_chat(config, chat_id)

    prompt = build_loop_prompt(
        config=config,
        chat_id=chat_id,
        cwd=str(ws_dir),
        workspace_dir=str(ws_dir),
        goal=goal,
        state=state,
        recent=recent,
    )

    step_dir = await workspace.ensure_step_dir(config, chat_id, step)
    (step_dir / "PROMPT.md").write_text(prompt)
    rollout = step_dir / "rollout.ndjson"
    started_at = workspace.now_iso()

    pipeline = pipeline_factory(chat_id)

    async def on_text(delta: str, _full: str) -> None:
        await pipeline.push(delta)

    result = await agent.run_agent(
        key=agent_key(chat_id),
        prompt=prompt,
        cwd=ws_dir,
        claude_cli=config.claude_cli,
        on_text=on_text,
        rollout_path=rollout,
    )
    await pipeline.finish()

    completed_at = workspace.now_iso()
    (step_dir / "metadata.json").write_text(json.dumps({
        "step": step,
        "exit_code": result.exit_code,
        "duration_ms": result.duration_ms,
        "prompt_length": result.prompt_length,
        "started_at": started_at,
        "completed_at": completed_at,
    }, indent=2))
    if result.stderr:
        (step_dir / "errors.log").write_text(result.stderr)

    await workspace.append_chat(config, chat_id, ChatEntry(
        ts=completed_at,
        role="assistant",
        content=result.output,
    ))


async def _loop_runner(
    config: Config,
    chat_id: int,
    loop: ActiveLoop,
    pipeline_factory: PipelineFactory,
    send_text: SendText,
) -> None:
    try:
        while not loop.stop_event.is_set():
            try:
                meta = await workspace.read_meta(config, chat_id)
            except FileNotFoundError:
                log.warning("workspace gone — exiting loop (chat=%d)", chat_id)
                break
            if meta.state not in ("running", "sleeping"):
                break

            step = meta.step_count + 1
            try:
                meta.current_step = step
                await workspace.write_meta(config, chat_id, meta)
                await send_text(chat_id, f"— Step {step} —")

                started = time.monotonic()
                await _execute_step(config, chat_id, step, pipeline_factory)
                duration_s = time.monotonic() - started

                updated = await workspace.read_meta(config, chat_id)
                updated.step_count = step
                updated.error_count = 0
                updated.last_step_at = workspace.now_iso()
                updated.current_step = None

                if updated.delay_seconds > 0:
                    updated.state = "sleeping"
                    await workspace.write_meta(config, chat_id, updated)
                    remaining = max(0.0, updated.delay_seconds - duration_s)
                    try:
                        await asyncio.wait_for(loop.stop_event.wait(), timeout=remaining)
                        break
                    except asyncio.TimeoutError:
                        pass
                    updated.state = "running"
                    await workspace.write_meta(config, chat_id, updated)
                else:
                    updated.state = "running"
                    await workspace.write_meta(config, chat_id, updated)
            except Exception:
                log.exception("step %d error (chat=%d)", step, chat_id)
                try:
                    updated = await workspace.read_meta(config, chat_id)
                except FileNotFoundError:
                    break
                updated.step_count = step
                updated.current_step = None
                updated.error_count += 1
                if updated.error_count >= 3:
                    updated.state = "error"
                    await workspace.write_meta(config, chat_id, updated)
                    await send_text(
                        chat_id,
                        "Loop stopped — 3 consecutive errors. Use /resume to retry.",
                    )
                    break
                await workspace.write_meta(config, chat_id, updated)
                try:
                    await asyncio.wait_for(loop.stop_event.wait(), timeout=5)
                    break
                except asyncio.TimeoutError:
                    pass
    finally:
        _active.pop(chat_id, None)
        log.info("loop ended (chat=%d)", chat_id)


async def resume_on_startup(
    config: Config,
    pipeline_factory: PipelineFactory,
    send_text: SendText,
) -> int:
    root = Path(config.workspace_root)
    if not root.exists():
        return 0

    resumed = 0
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        try:
            chat_id = int(entry.name)
        except ValueError:
            continue
        try:
            meta = await workspace.read_meta(config, chat_id)
        except (FileNotFoundError, json.JSONDecodeError):
            continue
        if meta.state not in ("running", "sleeping"):
            continue

        if meta.current_step is not None and meta.current_step > meta.step_count:
            meta.step_count = meta.current_step
            meta.current_step = None
            await workspace.write_meta(config, chat_id, meta)
            await send_text(
                chat_id,
                f"— Step {meta.step_count} — interrupted by process restart.",
            )

        meta.state = "running"
        await workspace.write_meta(config, chat_id, meta)
        await start_loop(config, chat_id, pipeline_factory, send_text)
        resumed += 1
    return resumed
