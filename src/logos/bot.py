"""Telegram bot: commands, voice/text handlers, agent dispatch."""
import logging
from io import BytesIO
from typing import Optional

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from . import agent, ralph, stt, workspace
from .prompts import build_chat_prompt
from .send_queue import SendQueue
from .types import ChatEntry, Config
from .voice_stream import VoicePipeline

log = logging.getLogger(__name__)


def _is_allowed(config: Config, chat_id: int) -> bool:
    if not config.allowed_chat_ids:
        return True  # open mode when no allowlist configured
    return chat_id in config.allowed_chat_ids


def _author(update: Update) -> Optional[str]:
    user = update.effective_user
    if user is None:
        return None
    return user.username or user.first_name or str(user.id)


def make_pipeline_factory(config: Config, queue: SendQueue):
    def factory(chat_id: int) -> VoicePipeline:
        async def send_voice(audio: bytes) -> None:
            await queue.send_voice(chat_id, audio)

        async def send_drop(text: str) -> None:
            await queue.send_drop(chat_id, text)

        return VoicePipeline(config, send_voice=send_voice, send_drop=send_drop)
    return factory


# ── Commands ────────────────────────────────────────────────────────────────


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    await workspace.ensure_workspace(config, chat_id)
    await ctx.bot.send_message(
        chat_id,
        (
            f"Logos here. Chat ID: {chat_id}\n\n"
            "Set a goal with /goal <text>, then /resume to start the loop.\n"
            "Send voice messages to talk — I'll reply by voice."
        ),
    )


async def cmd_goal(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    text = (update.message.text or "").split(maxsplit=1)
    if len(text) < 2:
        existing = await workspace.read_goal(config, chat_id)
        await ctx.bot.send_message(
            chat_id,
            f"Current goal:\n\n{existing or '(none)'}\n\nUsage: /goal <text>",
        )
        return
    await workspace.write_goal(config, chat_id, text[1])
    await ctx.bot.send_message(chat_id, "Goal saved.")


async def cmd_resume(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    queue: SendQueue = ctx.bot_data["send_queue"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    factory = make_pipeline_factory(config, queue)
    started = await ralph.start_loop(config, chat_id, factory, queue.send_text)
    await ctx.bot.send_message(
        chat_id,
        "Loop started." if started else "Loop is already running.",
    )


async def cmd_pause(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    paused = await ralph.pause_loop(config, chat_id)
    await ctx.bot.send_message(chat_id, "Loop paused." if paused else "No active loop.")


async def cmd_step(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    queue: SendQueue = ctx.bot_data["send_queue"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    factory = make_pipeline_factory(config, queue)
    await ctx.bot.send_message(chat_id, "Running one step…")
    try:
        await ralph.run_single_step(config, chat_id, factory)
    except Exception as exc:
        log.exception("single step failed")
        await ctx.bot.send_message(chat_id, f"Step failed: {exc}")


async def cmd_delay(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    parts = (update.message.text or "").split()
    if len(parts) < 2:
        meta = await workspace.read_meta(config, chat_id)
        await ctx.bot.send_message(
            chat_id, f"Delay: {meta.delay_seconds}s. Usage: /delay <seconds>"
        )
        return
    try:
        seconds = int(parts[1])
    except ValueError:
        await ctx.bot.send_message(chat_id, "Delay must be an integer (seconds).")
        return
    await ralph.set_delay(config, chat_id, seconds)
    await ctx.bot.send_message(chat_id, f"Delay set to {seconds}s.")


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    meta = await workspace.read_meta(config, chat_id)
    goal = await workspace.read_goal(config, chat_id)
    lines = [
        f"State: {meta.state}",
        f"Step: {meta.step_count}"
        + (f" (running #{meta.current_step})" if meta.current_step else ""),
        f"Delay: {meta.delay_seconds}s",
        f"Errors: {meta.error_count}",
    ]
    if goal:
        lines.append(f"Goal: {goal[:200]}")
    await ctx.bot.send_message(chat_id, "\n".join(lines))


# ── Message handlers ────────────────────────────────────────────────────────


async def on_voice(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    queue: SendQueue = ctx.bot_data["send_queue"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return

    msg = update.message
    voice = msg.voice or msg.audio
    if voice is None:
        return

    file = await ctx.bot.get_file(voice.file_id)
    buf = BytesIO()
    await file.download_to_memory(buf)
    audio = buf.getvalue()

    try:
        text = await stt.transcribe(config, audio)
    except Exception:
        log.exception("STT failed")
        await queue.send_text(chat_id, "STT failed — couldn't transcribe.")
        return

    if not text:
        await queue.send_text(chat_id, "(empty transcription)")
        return

    await _process_user_input(config, queue, chat_id, text, _author(update))


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    config: Config = ctx.bot_data["config"]
    queue: SendQueue = ctx.bot_data["send_queue"]
    chat_id = update.effective_chat.id
    if not _is_allowed(config, chat_id):
        return
    text = (update.message.text or "").strip()
    if not text:
        return
    await _process_user_input(config, queue, chat_id, text, _author(update))


async def _process_user_input(
    config: Config,
    queue: SendQueue,
    chat_id: int,
    text: str,
    author: Optional[str],
) -> None:
    await workspace.ensure_workspace(config, chat_id)
    await workspace.append_chat(config, chat_id, ChatEntry(
        ts=workspace.now_iso(),
        role="user",
        author=author,
        content=text,
    ))

    if agent.is_agent_running(ralph.agent_key(chat_id)):
        await queue.send_text(
            chat_id,
            "Busy on a step — your message is queued for the next iteration.",
        )
        return

    goal = await workspace.read_goal(config, chat_id)
    state = await workspace.read_state(config, chat_id)
    recent = await workspace.get_recent_chat(config, chat_id)
    ws_dir = workspace.chat_dir(config, chat_id)

    prompt = build_chat_prompt(
        config=config,
        chat_id=chat_id,
        cwd=str(ws_dir),
        workspace_dir=str(ws_dir),
        goal=goal,
        state=state,
        recent=recent,
    )

    factory = make_pipeline_factory(config, queue)
    pipeline = factory(chat_id)

    async def on_chunk(delta: str, _full: str) -> None:
        await pipeline.push(delta)

    result = await agent.run_agent(
        key=ralph.agent_key(chat_id),
        prompt=prompt,
        cwd=ws_dir,
        claude_cli=config.claude_cli,
        on_text=on_chunk,
    )
    await pipeline.finish()

    await workspace.append_chat(config, chat_id, ChatEntry(
        ts=workspace.now_iso(),
        role="assistant",
        content=result.output,
    ))


# ── App wiring ──────────────────────────────────────────────────────────────


def build_application(config: Config, post_init=None) -> Application:
    builder = Application.builder().token(config.telegram_bot_token)
    if post_init is not None:
        builder = builder.post_init(post_init)
    app = builder.build()

    queue = SendQueue(app.bot)
    app.bot_data["config"] = config
    app.bot_data["send_queue"] = queue

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("goal", cmd_goal))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("stop", cmd_pause))
    app.add_handler(CommandHandler("step", cmd_step))
    app.add_handler(CommandHandler("delay", cmd_delay))
    app.add_handler(CommandHandler("status", cmd_status))

    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))

    return app
