#!/usr/bin/env python3
"""
Inject a Claude Code session JSONL into a user's bot session.

Usage:
    python inject.py <config.json> <user_id> <session.jsonl>

Parses the JSONL, extracts human/assistant text exchanges, and sends them
to Claude as prior context in the user's configured working directory.
The bot will continue from this session on the next message via --continue.
"""
import json
import subprocess
import sys
from pathlib import Path


def parse_session_jsonl(path: Path) -> str:
    messages = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            if entry.get("type") != "message":
                continue

            msg = entry.get("message", {})
            role = msg.get("role")
            if role not in ("user", "assistant"):
                continue

            content = msg.get("content", [])
            if not isinstance(content, list):
                continue

            # Only extract plain text blocks; skip toolCall, toolResult, thinking
            parts = [b["text"] for b in content if isinstance(b, dict) and b.get("type") == "text" and b.get("text", "").strip()]
            text = "\n".join(parts).strip()

            if not text:
                continue

            label = "User" if role == "user" else "Assistant"
            messages.append(f"{label}: {text}")

    return "\n\n".join(messages)


def main():
    if len(sys.argv) != 4:
        print("Usage: python inject.py <config.json> <user_id> <session.jsonl>", file=sys.stderr)
        sys.exit(1)

    config_path, user_id, jsonl_path = sys.argv[1], sys.argv[2], Path(sys.argv[3])

    with open(config_path) as f:
        config = json.load(f)

    user_cfg = config.get("users", {}).get(user_id)
    if not user_cfg:
        print(f"Error: user '{user_id}' not found in config", file=sys.stderr)
        sys.exit(1)

    directory = Path(user_cfg["directory"]).expanduser().resolve()
    model = user_cfg.get("model")

    conversation = parse_session_jsonl(jsonl_path)
    if not conversation:
        print("Error: no user/assistant messages found in the JSONL file", file=sys.stderr)
        sys.exit(1)

    inject_prompt = (
        "Here is a prior conversation for context:\n\n"
        f"{conversation}\n\n"
        "Please acknowledge this context briefly and confirm you're ready to continue."
    )

    cmd = ["claude", "--print", "--dangerously-skip-permissions"]
    if model:
        cmd += ["--model", model]
    cmd.append(inject_prompt)

    print(f"Injecting {jsonl_path.name} into session for user {user_id} ({directory})")
    result = subprocess.run(cmd, cwd=str(directory), capture_output=True, text=True)

    if result.returncode != 0:
        print(f"Error: {result.stderr.strip() or 'claude exited unexpectedly'}", file=sys.stderr)
        sys.exit(1)

    print(result.stdout.strip())


if __name__ == "__main__":
    main()
