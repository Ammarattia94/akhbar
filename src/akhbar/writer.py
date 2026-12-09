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


def _claude_path() -> str | None:
    return shutil.which("claude")


def run_claude(prompt: str, schema: dict, model: str, timeout: int) -> dict[str, Any] | None:
    """Return Claude's structured output, or None if anything goes wrong."""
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
        "--tools", "",
        "--no-session-persistence",
        "--setting-sources", "",
        "--strict-mcp-config",
    ]
    with tempfile.TemporaryDirectory(prefix="akhbar-claude-") as cwd:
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
