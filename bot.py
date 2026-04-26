#!/usr/bin/env python3
"""
Telegram bot that bridges users to individual Claude Code sessions.

Usage:
    python bot.py <telegram_token> <config.json>

Each user in the config gets an isolated Claude Code session rooted at their
configured working directory. Conversation history is maintained via
`claude --continue`, which picks up the most recent session for that directory.
"""
import asyncio
import json
import logging
import sys
from pathlib import Path

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)
logger = logging.getLogger(__name__)

TELEGRAM_MAX_LENGTH = 4096

CHECKIN_PROMPT = (
    "[Automated check-in — your response will be forwarded directly to the user only if it is non-empty]\n"
    "If you have anything worth bringing up right now — a reminder, a follow-up on something you discussed, "
    "a question you wanted to ask, or anything else useful — say it now. "
    "If you have nothing to say, respond with exactly: SILENT"
)


class UserSession:
    """Manages a single user's Claude Code session."""

    def __init__(self, user_id: str, directory: str, model: str | None = None, check_interval_minutes: int | None = None):
        self.user_id = user_id
        self.directory = Path(directory).expanduser().resolve()
        self.model = model
        self.check_interval_minutes = check_interval_minutes
        self._lock = asyncio.Lock()
        self._started = False
        self._context_injected = False  # reset on every bot process startup

    def _capability_context(self) -> str:
        return (
            f"<system_context>\n"
            f"You are running inside a Telegram bot with a periodic check-in feature. "
            f"Every {self.check_interval_minutes} minutes you will automatically receive a prompt asking "
            f"if you have anything to tell the user. This means you CAN make commitments like "
            f"\"I'll remind you in 2 hours\" — just remember what to say and bring it up during the "
            f"appropriate check-in. You do not need external schedulers or cron jobs.\n"
            f"</system_context>\n\n"
        )

    async def send(self, message: str) -> str:
        """Send a message to Claude and return the response. Serializes concurrent calls."""
        async with self._lock:
            if not self._context_injected and self.check_interval_minutes:
                full_message = self._capability_context() + message
                self._context_injected = True
            else:
                full_message = message

            cmd = ["claude", "--print", "--dangerously-skip-permissions"]
            if self.model:
                cmd += ["--model", self.model]
            # Always continue the most recent session for this directory.
            # Claude Code scopes sessions per project, so users are isolated.
            # If no prior session exists, --continue starts fresh (safe).
            cmd.append("--continue")
            cmd.append(full_message)

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(self.directory),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await proc.communicate()

            if proc.returncode != 0:
                err = stderr.decode().strip()
                logger.error("claude error for user %s (exit %d): %s", self.user_id, proc.returncode, err)
                return f"Error: {err or 'claude process exited unexpectedly'}"

            self._started = True
            return stdout.decode().strip() or "(no response)"

    def reset(self):
        """Mark the session as new so the next message starts a fresh conversation."""
        self._started = False
        logger.info("Session reset for user %s", self.user_id)


class ClaudeBot:
    def __init__(self, token: str, users: dict):
        self._sessions: dict[str, UserSession] = {
            uid: UserSession(uid, cfg["directory"], model=cfg.get("model"),
                             check_interval_minutes=cfg.get("check_interval_minutes"))
            for uid, cfg in users.items()
        }
        self._app = ApplicationBuilder().token(token).build()
        self._app.add_handler(CommandHandler("start", self._cmd_start))
        self._app.add_handler(CommandHandler("reset", self._cmd_reset))
        self._app.add_handler(CommandHandler("status", self._cmd_status))
        self._app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._on_message))

        for uid, cfg in users.items():
            interval = cfg.get("check_interval_minutes")
            if interval:
                self._app.job_queue.run_repeating(
                    self._make_checkin_job(uid),
                    interval=interval * 60,
                    first=interval * 60,
                    name=f"checkin_{uid}",
                )
                logger.info("  check-in scheduled for user %s every %d min", uid, interval)

    def _make_checkin_job(self, user_id: str):
        async def checkin(ctx):
            s = self._sessions.get(user_id)
            if not s or not s._started:
                return
            try:
                response = await s.send(CHECKIN_PROMPT)
            except Exception as e:
                logger.error("check-in error for user %s: %s", user_id, e)
                return
            if response.strip().upper() == "SILENT":
                logger.info("check-in for user %s: silent", user_id)
                return
            logger.info("check-in for user %s: forwarding message", user_id)
            for i in range(0, len(response), TELEGRAM_MAX_LENGTH):
                await ctx.bot.send_message(chat_id=int(user_id), text=response[i : i + TELEGRAM_MAX_LENGTH])
        return checkin

    def _session(self, user_id: int) -> UserSession | None:
        return self._sessions.get(str(user_id))

    async def _cmd_start(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        s = self._session(update.effective_user.id)
        if not s:
            await update.message.reply_text("You are not authorized to use this bot.")
            return
        await update.message.reply_text(
            f"Claude Code session ready.\n"
            f"Working directory: {s.directory}\n\n"
            "Send any message to chat. Commands:\n"
            "/reset — start a fresh conversation\n"
            "/status — show session info"
        )

    async def _cmd_reset(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        s = self._session(update.effective_user.id)
        if not s:
            await update.message.reply_text("Unauthorized.")
            return
        s.reset()
        await update.message.reply_text("Session reset. Next message starts a new conversation.")

    async def _cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        s = self._session(update.effective_user.id)
        if not s:
            await update.message.reply_text("Unauthorized.")
            return
        state = "active" if s._started else "new (no messages yet)"
        await update.message.reply_text(f"Directory: {s.directory}\nSession: {state}")

    async def _on_message(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        s = self._session(update.effective_user.id)
        if not s:
            await update.message.reply_text("You are not authorized to use this bot.")
            return

        chat_id = update.effective_chat.id

        # Keep typing indicator alive for long-running requests (indicator expires ~5s)
        async def keep_typing():
            while True:
                await ctx.bot.send_chat_action(chat_id, ChatAction.TYPING)
                await asyncio.sleep(4)

        typing_task = asyncio.create_task(keep_typing())
        try:
            response = await s.send(update.message.text)
        finally:
            typing_task.cancel()

        if not response:
            await update.message.reply_text("(empty response)")
            return

        for i in range(0, len(response), TELEGRAM_MAX_LENGTH):
            await update.message.reply_text(response[i : i + TELEGRAM_MAX_LENGTH])

    def run(self):
        logger.info("Bot starting, %d user(s) configured", len(self._sessions))
        for uid, s in self._sessions.items():
            logger.info("  user %s → %s", uid, s.directory)
        self._app.run_polling(drop_pending_updates=True)


def main():
    if len(sys.argv) < 3:
        print("Usage: python bot.py <telegram_token> <config.json>", file=sys.stderr)
        sys.exit(1)

    token = sys.argv[1]
    config_path = sys.argv[2]

    with open(config_path) as f:
        config = json.load(f)

    if "users" not in config:
        print("config.json must have a top-level 'users' key", file=sys.stderr)
        sys.exit(1)

    ClaudeBot(token=token, users=config["users"]).run()


if __name__ == "__main__":
    main()
