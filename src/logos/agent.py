"""Claude CLI subprocess runner.

Spawns ``claude -p --output-format stream-json``, feeds the prompt on stdin,
parses the streaming JSON events for incremental text deltas and tool-call
activity, and forwards them to optional callbacks.
"""
import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Union

from .types import AgentResult

log = logging.getLogger(__name__)


CLAUDE_ARGS = [
    "-p",
    "--verbose",
    "--permission-mode", "acceptEdits",
    "--allowed-tools",
    "Bash,Read,Write,Edit,Glob,Grep,Agent,NotebookEdit,WebFetch,WebSearch",
    "--output-format", "stream-json",
]


TextHandler = Callable[[str, str], Union[Awaitable[None], None]]
ActivityHandler = Callable[[Optional[str]], Union[Awaitable[None], None]]


_running: dict[str, asyncio.subprocess.Process] = {}


def is_agent_running(key: str) -> bool:
    return key in _running


async def kill_agent(key: str) -> bool:
    proc = _running.pop(key, None)
    if proc is None:
        return False
    try:
        proc.terminate()
    except ProcessLookupError:
        pass
    return True


async def _maybe_await(value: Any) -> None:
    if asyncio.iscoroutine(value):
        await value


async def run_agent(
    *,
    key: str,
    prompt: str,
    cwd: Path,
    claude_cli: str = "claude",
    on_text: TextHandler | None = None,
    on_activity: ActivityHandler | None = None,
    rollout_path: Path | None = None,
    timeout_seconds: int = 100 * 60,
) -> AgentResult:
    if key in _running:
        return AgentResult(
            output="Agent is already running in this context.",
            stderr="",
            exit_code=1,
            duration_ms=0,
            prompt_length=len(prompt),
        )

    started = time.monotonic()
    log.info("agent start (key=%s cwd=%s prompt_len=%d)", key, cwd, len(prompt))

    proc = await asyncio.create_subprocess_exec(
        claude_cli, *CLAUDE_ARGS,
        cwd=str(cwd),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _running[key] = proc

    assert proc.stdin is not None
    proc.stdin.write(prompt.encode("utf-8"))
    await proc.stdin.drain()
    proc.stdin.close()

    rollout_fp = open(rollout_path, "ab") if rollout_path else None
    full_output = ""
    stderr_buf = b""

    async def read_stdout() -> None:
        nonlocal full_output
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            if rollout_fp:
                rollout_fp.write(line)
            try:
                obj = json.loads(line.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue

            activity = _extract_activity(obj)
            if activity is not None and on_activity:
                await _maybe_await(on_activity(activity))

            delta = _extract_delta(obj)
            if delta:
                full_output += delta
                if on_activity:
                    await _maybe_await(on_activity(None))
                if on_text:
                    await _maybe_await(on_text(delta, full_output))
                continue

            text = _extract_text(obj)
            if text and text != full_output:
                new_content = text[len(full_output):]
                full_output = text
                if new_content and on_text:
                    if on_activity:
                        await _maybe_await(on_activity(None))
                    await _maybe_await(on_text(new_content, full_output))

    async def read_stderr() -> None:
        nonlocal stderr_buf
        assert proc.stderr is not None
        while True:
            chunk = await proc.stderr.read(4096)
            if not chunk:
                break
            stderr_buf += chunk

    try:
        await asyncio.wait_for(
            asyncio.gather(read_stdout(), read_stderr(), proc.wait()),
            timeout=timeout_seconds,
        )
        exit_code = proc.returncode if proc.returncode is not None else 1
    except asyncio.TimeoutError:
        log.error("agent timeout (%ds) — killing", timeout_seconds)
        proc.kill()
        await proc.wait()
        exit_code = -9
    finally:
        _running.pop(key, None)
        if rollout_fp:
            rollout_fp.close()

    duration_ms = int((time.monotonic() - started) * 1000)
    stderr_text = stderr_buf.decode("utf-8", errors="replace")

    if not full_output and stderr_text:
        full_output = f"Error: {stderr_text.strip()}"

    log.info(
        "agent done (key=%s exit=%d duration_ms=%d output_len=%d)",
        key, exit_code, duration_ms, len(full_output),
    )

    return AgentResult(
        output=full_output or "_No output from agent._",
        stderr=stderr_text,
        exit_code=exit_code,
        duration_ms=duration_ms,
        prompt_length=len(prompt),
    )


def _extract_delta(obj: dict) -> str | None:
    if obj.get("type") == "content_block_delta":
        delta = obj.get("delta") or {}
        return delta.get("text")
    return None


def _extract_text(obj: dict) -> str | None:
    if obj.get("type") == "result":
        result = obj.get("result")
        if isinstance(result, str):
            return result
    if obj.get("type") == "assistant":
        msg = obj.get("message") or {}
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = [b.get("text", "") for b in content if b.get("type") == "text"]
            joined = "".join(parts)
            return joined or None
    return None


def _extract_activity(obj: dict) -> str | None:
    if obj.get("type") == "assistant":
        msg = obj.get("message") or {}
        content = msg.get("content") or []
        if not isinstance(content, list):
            return None
        for block in content:
            if block.get("type") != "tool_use":
                continue
            name = block.get("name", "unknown")
            inp = block.get("input") or {}
            if name == "Bash":
                return f"Running: {_truncate(inp.get('command', ''), 80)}"
            if name == "Read":
                return f"Reading: {_truncate(inp.get('file_path', ''), 80)}"
            if name in ("Write", "Edit"):
                verb = "Writing" if name == "Write" else "Editing"
                return f"{verb}: {_truncate(inp.get('file_path', ''), 80)}"
            if name in ("Glob", "Grep"):
                return f"Searching: {_truncate(inp.get('pattern', ''), 80)}"
            if name == "WebFetch":
                return f"Fetching: {_truncate(inp.get('url', ''), 80)}"
            if name == "WebSearch":
                return f"Searching: {_truncate(inp.get('query', ''), 80)}"
            return f"Using: {name}"

    if obj.get("type") == "user":
        msg = obj.get("message") or {}
        content = msg.get("content") or []
        if isinstance(content, list):
            for block in content:
                if block.get("type") == "tool_result":
                    return "Thinking…"
    return None


def _truncate(s: str, n: int) -> str:
    s = (s or "").replace("\n", " ")
    return s if len(s) <= n else s[:n] + "…"
