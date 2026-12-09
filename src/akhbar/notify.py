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


# ---- match board: what is done, what is being posted now, what is left today -------------------
def board_text(games: list, posted: set[str], current: str, zone, title: str = "") -> str:
    """Telegram progress message for today's games.

    games    today's fixtures (espn.Fixture), in posting order
    posted   state keys "league:id" already posted at full time
    current  state key of the post going out now ("" for the morning plan; "ht:..." for half time)
    """
    def k(g):
        return f"{g.league}:{g.id}"

    ft_now = current[3:] if current.startswith("ht:") else current
    done = [g for g in games if k(g) in posted and k(g) != ft_now]
    now_g = next((g for g in games if k(g) == ft_now), None)
    left = [g for g in games if k(g) not in posted and k(g) != ft_now]
    count = len(done) + (1 if now_g and not current.startswith("ht:") else 0)

    lines = [f"📋 Today's matches: {count}/{len(games)} posted"]
    if not current:
        lines = [f"📋 Today's plan: {len(games)} matches", "A full-time post goes out after each game."]
    elif now_g:
        what = "half time" if current.startswith("ht:") else ("repost" if k(now_g) in posted else "full time")
        lines.append(f"▶️ Posting now ({what}): {title or f'{now_g.home.name} v {now_g.away.name}'}")
    elif title:
        lines.append(f"▶️ Posting now: {title}")
    if done:
        lines += ["", "✅ Done"] + [f"• {g.home.name} v {g.away.name}" for g in done]
    if left:
        lines += ["", "⏳ Remaining"] + [
            f"• {g.home.name} v {g.away.name} · {g.kickoff.astimezone(zone):%H:%M}" for g in left]
    elif current:
        lines += ["", "🏁 That's every game today."]
    return "\n".join(lines)


def send_text(text: str, client: httpx.Client | None = None) -> bool:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return False
    http = client or httpx.Client(timeout=30)
    resp = http.post(f"https://api.telegram.org/bot{token}/sendMessage", data={"chat_id": chat, "text": text[:4000]})
    if resp.status_code != 200:
        log.warning("telegram text failed: %s %s", resp.status_code, resp.text[:200])
        return False
    return True


def send_board(cfg: dict, state: dict, current: str, title: str, now) -> bool:
    """Sends the board for the Cairo match day (before 06:00 counts as the day before)."""
    from datetime import timedelta

    from .matches import espn
    from .matches.pipeline import finished_keys
    from .timefmt import zone

    tz = zone(cfg)
    local = now.astimezone(tz)
    day = (local - timedelta(hours=6)).date()
    games = espn.fixtures_on(day, tz, cfg.get("matches", {}).get("leagues"))
    if not games:
        return False
    posted = {e["id"] for e in state.get("matches", []) if e.get("status") == "posted"} & finished_keys(state)
    return send_text(board_text(games, posted, current, tz, title))
