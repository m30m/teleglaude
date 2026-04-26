# claudetg

A Telegram bot that bridges users to individual Claude Code sessions. Each user gets an isolated session rooted in their configured working directory.

## Setup

```bash
pip install -r requirements.txt
```

Create a `config.json` from the example:

```json
{
  "users": {
    "123456789": {
      "directory": "~/Projects/myproject",
      "model": "claude-opus-4-7"
    }
  }
}
```

- `directory` — working directory for the Claude Code session (required)
- `model` — Claude model to use (optional, defaults to Claude Code's default)
- `check_interval_minutes` — if set, the bot periodically asks Claude if it has anything to say and forwards the response to the user (optional)

To find your Telegram user ID, message [@userinfobot](https://t.me/userinfobot).

## Running

```bash
python bot.py <telegram_token> config.json
```

## Bot commands

| Command | Description |
|---------|-------------|
| `/start` | Show working directory and help |
| `/reset` | Start a fresh conversation |
| `/status` | Show current session state |

## Injecting a prior session

To seed a user's session with conversation history from an openclaw `.jsonl` file:

```bash
python inject.py config.json <user_id> /path/to/session.jsonl
```

The bot will continue from that session on the next message. Run this before or while the bot is running — it works either way.
