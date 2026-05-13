# Logos

A Ralph-loop coding agent that talks to you over Telegram. Voice in, voice out.

```
                                ┌─── GOAL.md ───┐
                                ▼               │
            ┌──────────┐    ┌───────┐           │
voice ◄────►│ Telegram │◄──►│ Agent │───────────┘
            └──────────┘    └───────┘
                  ▲             │
                  └─ STT/TTS ───┘
```

Each loop step is a fresh `claude` CLI invocation against `GOAL.md` and `STATE.md`.
The agent's prose is spoken back as Telegram voice notes; code, paths, and other
hard-to-speak content are dropped into the chat as text messages — phone-call style.

## Requirements

- Python 3.11+
- The [`claude` CLI](https://docs.anthropic.com/en/docs/claude-cli), authenticated.
- A Telegram bot token from [@BotFather](https://t.me/botfather).
- HTTP endpoints for STT and TTS (see `.env.example`).

## Setup

```
cp .env.example .env
# fill in TELEGRAM_BOT_TOKEN and (optionally) STT_URL/TTS_URL
./run.sh
```

First run creates a `.venv`, installs the package, and starts polling.

## Usage

In Telegram, message your bot:

- `/start` — initialize a workspace for this chat.
- `/goal <text>` — set the goal for the Ralph loop.
- `/resume` — start the loop (re-invokes `claude` every `delay` seconds).
- `/pause` — halt the loop.
- `/step` — run one step manually.
- `/delay <seconds>` — seconds between loop steps.
- `/status` — show loop state, step count, current goal.

Send a **voice message** to talk to the agent; the bot will transcribe via STT,
run the agent, and reply with voice notes for the spoken parts plus text drops
for any code/paths the agent decides to share.

## Endpoint contracts

**STT** — `POST $STT_URL` with raw audio bytes (Telegram voice = OGG/Opus).
Optional header `X-Token: $STT_TOKEN`. Response: JSON `{"text": "..."}`.

**TTS** — `POST $TTS_URL` with JSON body `{"text": "...", "format": "ogg_opus"}`.
Optional header `X-Token: $TTS_TOKEN`. Response: streamed audio bytes (OGG/Opus).

If either URL is unset the bot still runs — STT returns a placeholder string and
TTS is skipped (text-only fallback). Wire real endpoints when ready.

## Layout

```
src/logos/
  __main__.py       entry
  config.py         env loader
  types.py          dataclasses
  workspace.py      GOAL.md / STATE.md / chat log per chat
  prompts.py        loop + chat prompt builders
  agent.py          claude CLI runner (stream-json parser)
  ralph.py          loop control (start/pause/stop/step)
  bot.py            Telegram handlers & commands
  send_queue.py     per-chat ordered sender
  voice_stream.py   text → speak/drop segmenter + TTS pipeline
  stt.py            STT HTTP client
  tts.py            TTS streaming client
```
