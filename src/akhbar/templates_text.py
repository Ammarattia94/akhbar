"""Plain template text, used when Claude is unavailable. Only restates the source data."""
from __future__ import annotations

import re


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if len(p.strip()) > 15]


def news(story) -> dict:
    item = story.primary
    points = _sentences(item.summary)[:3] or [item.summary]
    return {
        "headline": item.title,
        "points": points,
        "caption": f"{item.title}\n\n{item.summary}\n\nWhat do you make of this? Let us know below 👇",
    }


def fpl(slides: dict) -> str:
    lines = [f"{slides['cover']['title']} ({slides['gw_range']})", f"Deadline: {slides['deadline']}", ""]
    for s in slides["slides"]:
        lines.append(f"▶ {s['title']}")
        for r in s["rows"][:5]:
            if s["type"] == "players":
                lines.append(f"• {r['name']} ({r['team']}, {r['price']}) {r['stat_label']}: {r['stat']}")
            else:
                lines.append(f"• {r['team']}: " + ", ".join(f["label"] for f in r["fixtures"]))
        lines.append("")
    lines.append("Who are you bringing in this week? 👇")
    return "\n".join(lines)
