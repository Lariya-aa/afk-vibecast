#!/usr/bin/env python3
"""Send a structured voice/text task to an Orca Bot Webhook automation.

Reads ORCA_WEBHOOK_URL from ~/.config/afk-vibecast/webhook.env (0600) so the
webhook secret never needs to appear in shell history or logs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_CONFIG_DIR = Path(
    os.environ.get("AFK_VIBECAST_CONFIG_DIR", "~/.config/afk-vibecast")
).expanduser()
DEFAULT_ENV_PATH = DEFAULT_CONFIG_DIR / "webhook.env"


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if (val.startswith('"') and val.endswith('"')) or (
            val.startswith("'") and val.endswith("'")
        ):
            val = val[1:-1]
        values[key] = val
    return values


def post_webhook(
    webhook_url: str,
    text: str,
    *,
    source: str = "vibecast",
    speaker: str = "Speaker",
    topic: str = "ops",
    raw_text: str | None = None,
    timeout: float = 15.0,
) -> tuple[int, str]:
    payload = {
        "source": source,
        "speaker": speaker,
        "text": text.strip(),
        "raw_text": (raw_text or text).strip(),
        "topic": topic.strip() or "ops",
        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "afk-vibecast",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return resp.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Send a voice/text task to an Orca Bot Webhook")
    parser.add_argument("text", help="Instruction text, e.g. 'Check server container health'")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_PATH, help="Path to webhook.env")
    parser.add_argument("--source", default="vibecast", help="Source identifier (default: vibecast)")
    parser.add_argument("--speaker", default="Speaker", help="Speaker label (default: Speaker)")
    parser.add_argument("--topic", default="ops", help="Topic for Orca subject-from grouping")
    parser.add_argument("--dry-run", action="store_true", help="Print payload JSON without sending")
    args = parser.parse_args(argv)

    text = args.text.strip()
    if not text:
        print("Error: text cannot be empty", file=sys.stderr)
        return 2

    if args.dry_run:
        preview = {
            "source": args.source,
            "speaker": args.speaker,
            "text": text,
            "topic": args.topic,
            "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        }
        print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0

    env_vals = load_env_file(args.env_file)
    webhook_url = (
        os.environ.get("ORCA_WEBHOOK_URL") or env_vals.get("ORCA_WEBHOOK_URL") or ""
    ).strip()
    if not webhook_url:
        print(
            f"ORCA_WEBHOOK_URL is not configured. Copy your automation Webhook URL from Orca "
            f"and write ORCA_WEBHOOK_URL=... into {args.env_file} (chmod 600).",
            file=sys.stderr,
        )
        return 2

    status, body = post_webhook(
        webhook_url,
        text,
        source=args.source,
        speaker=args.speaker,
        topic=args.topic,
    )
    if 200 <= status < 300:
        print(f"Delivered to Orca Webhook (HTTP {status}): topic={args.topic}, text={text}")
        if body.strip():
            print(f"Response: {body.strip()[:300]}")
        return 0

    print(f"Webhook delivery failed (HTTP {status}): {body.strip()[:300]}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
