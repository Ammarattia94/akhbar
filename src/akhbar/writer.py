"""Writes headlines and captions with Claude Code running on the user's Claude subscription.

Claude Code runs headless (`claude -p`) with every tool disabled, inside an empty temporary
folder, and must answer in a fixed JSON shape (`--json-schema`). Authentication comes from the
CLAUDE_CODE_OAUTH_TOKEN environment variable (made once with `claude setup-token`).

If Claude is unavailable (no CLI, token expired, usage limit reached, bad output) the
template fallback in templates_text.py is used, so a post still goes out.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from . import templates_text

log = logging.getLogger(__name__)

NEWS_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string", "description": "Max 70 characters"},
        "points": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 3},
        "caption": {"type": "string"},
    },
    "required": ["headline", "points", "caption"],
    "additionalProperties": False,
}

FPL_SCHEMA = {
    "type": "object",
    "properties": {"caption": {"type": "string"}},
    "required": ["caption"],
    "additionalProperties": False,
}

NEWS_PROMPT = """You write posts for an English-language Instagram account covering Premier League news.

Write one post about the story in the reports below. Rules:
- Use ONLY facts stated in the reports. Never add names, scores, quotes, numbers, dates or claims that are not in them. If reports disagree, leave the disputed detail out. Do not add background, history, opinions or speculation that the reports do not contain.
- headline: punchy, at most 70 characters, no emojis, no clickbait question.
- points: 2 or 3 short factual bullet points (each at most 110 characters) for the image.
- caption: 2 to 4 short paragraphs, at most 900 characters, British English. At most 2 emojis. End with a question that invites comments.
- Do not include hashtags or the source name; they are added automatically.

Reports:
{reports}
"""

FPL_PROMPT = """You write captions for an English-language Instagram account that gives Fantasy Premier League (FPL) tips.

Write the caption for a carousel post. The slides contain exactly the data below (JSON). Rules:
- Use ONLY the numbers, players and reasons in the data. Do not invent stats, injuries or prices.
- "Proj. pts" is this account's own projected points model over the stated gameweeks.
- Start with a one-line hook, then summarise the key picks slide by slide in short lines, at most 1,200 characters in total.
- At most 3 emojis. End with a question that invites comments (e.g. who they are bringing in).
- Do not include hashtags; they are added automatically.

Data:
{data}
"""


MATCH_SCHEMA = {
    "type": "object",
    "properties": {"caption": {"type": "string"}},
    "required": ["caption"],
    "additionalProperties": False,
}

MATCH_PROMPT = """You write captions for an English-language Instagram account that posts match analysis (Premier League, La Liga, Champions League).

Write the caption for the post about the finished match below. The images show the man of the match (MVP) and the team stats. Rules:
- Use ONLY the facts in the data (JSON). Never add names, quotes, minutes, standings, history, transfer talk, injuries or any number that is not in the data.
- Line 1: the result as a short hook (e.g. "Barcelona 2-1 Man City").
- Then 2 or 3 short lines on how the match was decided, using the scorers and the team stats.
- Then why the MVP was chosen, using the MVP's numbers and reasons. Mention briefly how the MVP was chosen ("chosen_by").
- At most 700 characters, British English, at most 3 emojis. End with a question that invites comments.
- Do not include hashtags; they are added automatically.

Data:
{data}
"""

HALFTIME_PROMPT = """You write captions for an English-language Instagram account that posts live match updates (Premier League, La Liga, Champions League).

Write the caption for a HALF-TIME post about the match below. The image shows the half-time score, the first-half scorers and (if given) first-half team stats. Rules:
- Use ONLY the facts in the data (JSON). Never add names, quotes, minutes, standings, history or any number that is not in the data.
- Line 1: "HT: " and the score as a short hook.
- Then 1 or 2 short lines with our read of the first half, from the scorers and stats only.
- At most 400 characters, British English, at most 2 emojis. End with a short question about the second half.
- Do not include hashtags; they are added automatically.

Data:
{data}
"""

FPL_CARDS_SCHEMA = {
    "type": "object",
    "properties": {
        "takes": {"type": "array", "items": {"type": "string"}},
        "move_take": {"type": "string"},
        "caption": {"type": "string"},
    },
    "required": ["takes", "move_take", "caption"],
    "additionalProperties": False,
}

FPL_CARDS_PROMPT = """You write for an English-language Instagram account that gives Fantasy Premier League (FPL) transfer calls.

Our model has already decided who to BUY and who to SELL from the official FPL numbers. Give our point of view on each call. Rules:
- Use ONLY the numbers, fixtures, news and reasons in the data (JSON). Never invent stats, injuries, prices, quotes or results.
- "projected" is our own model's projected points over the stated gameweeks. "fixtures" are the next opponents with the official FPL difficulty (1 easy - 5 hard).
- takes: exactly one per card, in the same order as "cards". Each is our confident opinion in 1 sentence, at most 140 characters, that names the deciding numbers (e.g. "Form 7.2 and three green fixtures: the best FWD buy at £6.3m."). No emojis.
- move_take: 1 sentence (max 140 characters) on the suggested swap in "move", using its numbers. Empty string if "move" is null.
- caption: a hook line, then each call in one short line (BUY first, then SELL), then the move, at most 1,100 characters, at most 3 emojis, end with a question that invites comments. No hashtags (added automatically).

Data:
{data}
"""


def _claude_path() -> str | None:
    return shutil.which("claude")


def run_claude(prompt: str, schema: dict, model: str, timeout: int,
               files: dict[str, bytes] | None = None) -> dict[str, Any] | None:
    """Return Claude's structured output, or None if anything goes wrong.
    `files` are written into Claude's empty working folder and Claude may only read them."""
    if os.environ.get("AKHBAR_NO_AI") == "1":
        return None
    exe = _claude_path()
    if not exe:
        log.warning("claude CLI not found; using template text")
        return None
    cmd = [
        exe, "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--model", model,
        "--tools", "Read" if files else "",
        *(["--allowedTools", "Read"] if files else []),
        "--no-session-persistence",
        "--setting-sources", "",
        "--strict-mcp-config",
    ]
    with tempfile.TemporaryDirectory(prefix="akhbar-claude-") as cwd:
        for name, data in (files or {}).items():
            (Path(cwd) / name).write_bytes(data)
        for attempt in (1, 2):
            try:
                proc = subprocess.run(
                    cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                    cwd=cwd, timeout=timeout,
                )
                data = json.loads(proc.stdout or "{}")
                out = data.get("structured_output")
                if proc.returncode == 0 and not data.get("is_error") and isinstance(out, dict):
                    return out
                log.warning("claude attempt %d failed (rc=%s): %s", attempt, proc.returncode,
                            (data.get("result") or proc.stderr or "")[:300])
            except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as exc:
                log.warning("claude attempt %d error: %s", attempt, exc)
    return None


def _trim(text: str, limit: int) -> str:
    text = " ".join(text.split()) if "\n" not in text else text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def write_news(story, cfg: dict) -> tuple[dict, bool]:
    """Returns ({headline, points, caption}, used_ai)."""
    reports = "\n\n".join(
        f"[{i.source}] {i.title}\n{i.summary}" for i in story.items
    )
    wcfg = cfg.get("writer", {})
    out = run_claude(NEWS_PROMPT.format(reports=reports), NEWS_SCHEMA,
                     wcfg.get("model", "sonnet"), int(wcfg.get("timeout_seconds", 180)))
    used_ai = out is not None
    if out is None:
        out = templates_text.news(story)
    points = [_trim(p, 120) for p in out["points"][:3] if p.strip()]
    return {"headline": _trim(out["headline"], 80), "points": points, "caption": _trim(out["caption"], 1200)}, used_ai


def write_fpl(slides: dict, cfg: dict) -> tuple[str, bool]:
    """Returns (caption, used_ai)."""
    compact = {
        "post": slides["cover"],
        "gameweeks": slides["gw_range"],
        "deadline": slides["deadline"],
        "slides": [
            {
                "title": s["title"],
                "subtitle": s["subtitle"],
                "rows": [
                    {k: r[k] for k in ("name", "team", "pos", "price", "stat_label", "stat", "note") if r.get(k)}
                    if s["type"] == "players" else
                    {"team": r["team"], "fixtures": [f["label"] for f in r["fixtures"]]}
                    for r in s["rows"]
                ],
            }
            for s in slides["slides"]
        ],
    }
    wcfg = cfg.get("writer", {})
    out = run_claude(FPL_PROMPT.format(data=json.dumps(compact, ensure_ascii=False, indent=1)), FPL_SCHEMA,
                     wcfg.get("model", "sonnet"), int(wcfg.get("timeout_seconds", 180)))
    if out is None:
        return templates_text.fpl(slides), False
    return _trim(out["caption"], 1600), True


def finish_caption(body: str, hashtags: list[str], source_line: str = "") -> str:
    parts = [body.strip()]
    if source_line:
        parts.append(source_line)
    if hashtags:
        parts.append(" ".join(hashtags))
    caption = "\n\n".join(parts)
    return caption[:2200]  # Instagram caption limit


def write_match(facts: dict, cfg: dict) -> tuple[str, bool]:
    """Returns (caption body, used_ai)."""
    wcfg = cfg.get("writer", {})
    out = run_claude(MATCH_PROMPT.format(data=json.dumps(facts, ensure_ascii=False, indent=1)), MATCH_SCHEMA,
                     wcfg.get("model", "sonnet"), int(wcfg.get("timeout_seconds", 180)))
    if out is None or not out.get("caption", "").strip():
        return templates_text.match(facts), False
    return _trim(out["caption"], 1200), True


def write_halftime(facts: dict, cfg: dict) -> tuple[str, bool]:
    """Half-time caption. Returns (caption body, used_ai)."""
    wcfg = cfg.get("writer", {})
    out = run_claude(HALFTIME_PROMPT.format(data=json.dumps(facts, ensure_ascii=False, indent=1)), MATCH_SCHEMA,
                     wcfg.get("model", "sonnet"), int(wcfg.get("timeout_seconds", 180)))
    if out is None or not out.get("caption", "").strip():
        return templates_text.halftime(facts), False
    return _trim(out["caption"], 800), True


def write_fpl_cards(data: dict, cfg: dict) -> tuple[list[str], str, str, bool]:
    """Our take on each FPL call. Returns (takes, move_take, caption body, used_ai)."""
    wcfg = cfg.get("writer", {})
    out = run_claude(FPL_CARDS_PROMPT.format(data=json.dumps(data, ensure_ascii=False, indent=1)), FPL_CARDS_SCHEMA,
                     wcfg.get("model", "sonnet"), int(wcfg.get("timeout_seconds", 180)))
    fallback = templates_text.fpl_cards(data)
    if out is None or len(out.get("takes", [])) != len(data["cards"]) or not out.get("caption", "").strip():
        return fallback["takes"], fallback["move_take"], fallback["caption"], False
    takes = [_trim(t, 160) or f for t, f in zip(out["takes"], fallback["takes"])]
    move_take = _trim(out.get("move_take", ""), 160) or fallback["move_take"]
    return takes, move_take, _trim(out["caption"], 1600), True


KIT_SCHEMA = {
    "type": "object",
    "properties": {
        "same_person_likely": {"type": "boolean"},
        "shirt_club": {"type": "string"},
        "verdict": {"type": "string", "enum": ["yes", "no", "unsure"]},
    },
    "required": ["shirt_club", "verdict"],
    "additionalProperties": False,
}

KIT_PROMPT = """Open the image file {file} in the current folder (use the Read tool) and look at the football shirt.

Question: is this a photo of a {club} player in a {club} shirt (home, away, third or training kit of {club})?
- "yes" only if the club badge, colours or sponsor clearly show {club}.
- "no" if the shirt is from another club or a national team.
- "unsure" if you cannot tell.
Also write which club's shirt it is in shirt_club."""


def check_kit(image: bytes, ext: str, club: str, cfg: dict | None = None) -> str:
    """Claude looks at a player photo: "yes" (current club's kit), "no", "unsure", or "" if Claude is unavailable."""
    wcfg = (cfg or {}).get("writer", {})
    name = f"photo.{ext}"
    out = run_claude(KIT_PROMPT.format(file=name, club=club), KIT_SCHEMA, wcfg.get("kit_model", "sonnet"),
                     int(wcfg.get("timeout_seconds", 180)), files={name: image})
    if not out:
        return ""
    log.info("kit check for %s: %s (shirt: %s)", club, out.get("verdict"), out.get("shirt_club"))
    return out.get("verdict", "")
