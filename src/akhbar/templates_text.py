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


def match(facts: dict) -> str:
    m = facts["mvp"]
    lines = [f"{facts['result']} | {facts['competition']}", ""]
    if facts.get("home_scorers") not in (None, "", "none") or facts.get("away_scorers") not in (None, "", "none"):
        goals = " / ".join(x for x in (facts.get("home_scorers"), facts.get("away_scorers")) if x and x != "none")
        lines.append(f"⚽ {goals}")
    lines.append(f"🏅 MVP: {m['name']} ({m['team']}): " + ", ".join(m["reasons"]))
    stats = facts.get("team_stats") or {}
    bits = [f"{k} {v}" for k, v in stats.items() if k in ("Possession", "Shots", "On target")]
    if bits:
        lines.append("📊 " + " · ".join(bits))
    lines += ["", "Who was your man of the match? 👇"]
    return "\n".join(lines)


def _fixtures_text(card: dict) -> str:
    return ", ".join(f.split(" FDR")[0] for f in card["fixtures"][:4])


def fpl_cards(data: dict) -> dict:
    """Template takes and caption for the FPL buy/sell post (numbers only, no opinion words beyond the call)."""
    rng = data["gameweeks"]
    takes = []
    for c in data["cards"]:
        if c["verdict"] == "BUY":
            if c["tag"] == "DIFFERENTIAL":
                t = f"Only {c['ownership']} owned but {c['projected']} projected pts for {rng}: a real differential."
            elif c["tag"] == "PRICE RISE":
                t = f"{c['net_transfers']} net transfers in this week: buy before the price goes up."
            elif c["tag"] == "EASY FIXTURES":
                t = f"Next up: {_fixtures_text(c)}. Form {c['form']} with {c['projected']} projected pts."
            else:
                t = f"Form {c['form']} and {c['projected']} projected pts for {rng}: a top buy at {c['price']}."
        else:
            t = f"{c['reason']}. Our model gives only {c['projected']} pts for {rng}."
        takes.append(t)
    mv = data.get("move")
    move_take = ""
    if mv:
        move_take = f"Swap {mv['sell']} for {mv['buy']}: {mv['gain']} projected pts for {rng}."
    lines = [f"{data['title']} 📊", f"Deadline: {data['deadline']}", ""]
    for c, t in zip(data["cards"], takes):
        mark = "✅ BUY" if c["verdict"] == "BUY" else "❌ SELL"
        lines.append(f"{mark} {c['name']} ({c['team']}, {c['price']}): {t}")
    if move_take:
        lines += ["", f"🔁 Our move: {move_take}"]
    lines += ["", "Calls come from the official FPL numbers (form, xGI, fixtures, minutes) run through our model.",
              "Who are you bringing in? 👇"]
    return {"takes": takes, "move_take": move_take, "caption": "\n".join(lines)}


def halftime(facts: dict) -> str:
    lines = [f"HT: {facts['half_time_score']} ⏱️"]
    goals = [g for g in (facts.get("home_scorers"), facts.get("away_scorers")) if g and g != "none"]
    if goals:
        lines.append("Goals: " + " | ".join(goals))
    stats = facts.get("first_half_stats") or {}
    if "Shots" in stats:
        lines.append(f"Shots {stats['Shots']}" + (f", possession {stats['Possession']}" if "Possession" in stats else ""))
    lines.append("Who takes the second half? 👇")
    return "\n".join(lines)
