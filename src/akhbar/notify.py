"""Sends a Telegram message with the posted images after each post.

Needs two environment variables (GitHub secrets):
  TELEGRAM_BOT_TOKEN  from @BotFather
  TELEGRAM_CHAT_ID    your chat with the bot (see docs/SETUP.md)
If either is missing, nothing is sent.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

CAPTION_LIMIT = 1024  # Telegram limit for photo captions


def _caption(label: str, caption: str, permalink: str) -> str:
    label = {"fpl": "FPL", "news": "News"}.get(label, label)
    head = f"✅ Posted to Instagram ({label})" if label else "✅ Posted to Instagram"
    tail = f"\n\n{permalink}" if permalink else ""
    room = CAPTION_LIMIT - len(head) - len(tail) - 2
    body = caption if len(caption) <= room else caption[: room - 1].rstrip() + "…"
    return f"{head}\n\n{body}{tail}"


def send_post(images: list[Path], label: str, caption: str, permalink: str = "",
              client: httpx.Client | None = None) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    http = client or httpx.Client(timeout=60)
    base = f"https://api.telegram.org/bot{token}"
    text = _caption(label, caption, permalink)
    files = {f"img{i}": (p.name, p.read_bytes(), "image/jpeg") for i, p in enumerate(images[:10])}
    if len(files) == 1:
        resp = http.post(f"{base}/sendPhoto", data={"chat_id": chat, "caption": text},
                         files={"photo": next(iter(files.values()))})
    else:
        media = [{"type": "photo", "media": f"attach://{name}"} for name in files]
        media[0]["caption"] = text
        resp = http.post(f"{base}/sendMediaGroup", data={"chat_id": chat, "media": json.dumps(media)}, files=files)
    if resp.status_code != 200:
        log.warning("telegram send failed: %s %s", resp.status_code, resp.text[:200])
        return False
    return True
