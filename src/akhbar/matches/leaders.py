"""Weekly "top scorers & assists" carousel: for each competition one slide with the top scorers
and one with the top assist makers of the season (ESPN's league statistics, free, no key).

A competition is left out when its tables have not moved since the last post (international
break, summer), and the whole post is skipped when nothing moved anywhere.

RULE: no slide without the photo of the player who leads the table. If one verified photo is
missing (see headshots.py), nothing is posted: the bot says so on Telegram and looks again later."""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta
from pathlib import Path

from . import espn

log = logging.getLogger(__name__)

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MAX_SLIDES = 10          # Instagram's limit for a carousel
NO_ESPN = "ESPN could not be read"
NO_PHOTO = "no verified photo for "
RETRY_MINUTES = {NO_ESPN: 60, NO_PHOTO: 180}   # look again after this long; any other reason: done for the day
TABLES = (("scorers", "Scorers", "goal", "Golden Boot race"), ("assists", "Assists", "assist", "Playmaker race"))


def _cfg(cfg: dict) -> dict:
    return cfg.get("leaders", {})


def _zone(cfg: dict):
    from ..timefmt import zone

    return zone(cfg)


def leagues(cfg: dict) -> list[str]:
    return _cfg(cfg).get("leagues") or cfg.get("matches", {}).get("leagues") or list(espn.LEAGUES)


def due(cfg: dict, state: dict, now: datetime) -> bool:
    """On the configured weekday(s), after the posting time, once a day."""
    c = _cfg(cfg)
    if not c.get("enabled", True):
        return False
    local = now.astimezone(_zone(cfg))
    days = [str(d).lower()[:3] for d in c.get("days", ["tue"])]
    if DAYS[local.weekday()] not in days or local.strftime("%H:%M") < c.get("post_after_local", "13:00"):
        return False
    for e in state.get("leaders", []):
        if e.get("date") != local.date().isoformat():
            continue
        if not e.get("retry_at") or now < datetime.fromisoformat(e["retry_at"]):
            return False  # posted, nothing new today, or ESPN was unreadable less than an hour ago
    return True


def mark_checked(state: dict, cfg: dict, now: datetime, reason: str) -> tuple[bool, bool]:
    """A due post that was not built: remember it, so the 5-minute check stops asking (for a while
    when ESPN or a photo may still turn up, else for the day).
    Returns (the state changed, this is the first time today the post waits for a photo)."""
    if not due(cfg, state, now):
        return False, False
    today = now.astimezone(_zone(cfg)).date().isoformat()
    entries = state.setdefault("leaders", [])
    waited = any(e.get("date") == today and str(e.get("skipped", "")).startswith(NO_PHOTO) for e in entries)
    entries[:] = [e for e in entries if not (e.get("date") == today and e.get("retry_at"))]
    entry = {"date": today, "skipped": reason}
    minutes = next((m for start, m in RETRY_MINUTES.items() if reason.startswith(start)), 0)
    if minutes:
        entry["retry_at"] = (now + timedelta(minutes=minutes)).isoformat()
    entries.append(entry)
    return True, reason.startswith(NO_PHOTO) and not waited


def waiting_message(reason: str, cfg: dict) -> str:
    """Telegram text for a post that waits for a photo."""
    return (f"⏸️ {cfg.get('brand', {}).get('name', 'Pitch Pulse')}: the top scorers & assists post is waiting.\n\n"
            f"{reason[0].upper() + reason[1:]}.\n\n"
            f"No slide goes out without the player's photo, so nothing was posted. The bot looks again every "
            f"{RETRY_MINUTES[NO_PHOTO] // 60} hours today. If the photo stays missing, add the club's squad page "
            f"under club_sites in config.yaml.")


def top(rows: list[espn.Leader], n: int) -> tuple[list[espn.Leader], int]:
    """The first n players, and how many more are level with the last one shown."""
    shown = rows[:n]
    level = sum(1 for p in rows[n:] if shown and p.value == shown[-1].value)
    return shown, level


def signature(board: espn.LeaderBoard, n: int) -> str:
    """Changes whenever a shown player plays, scores or assists, or the order changes."""
    parts = [board.season]
    for key, *_ in TABLES:
        shown, level = top(getattr(board, key), n)
        parts.append(",".join(f"{p.athlete_id or p.name}:{p.value}:{p.matches}" for p in shown) + f"+{level}")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def last_signatures(state: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in state.get("leaders", []):
        out.update(e.get("sig") or {})
    return out


def boards(cfg: dict) -> tuple[list[espn.LeaderBoard], int]:
    """(competitions that have a table, how many could not be read)."""
    out, failed = [], 0
    for lg in leagues(cfg):
        b = espn.league_leaders(lg)
        if b is None:
            failed += 1
        elif b.scorers or b.assists:
            out.append(b)
    return out, failed


def caption(shown: list[espn.LeaderBoard], n: int = 3) -> str:
    lines = ["Who is leading the race? ⚽🎯", "Top scorers and top assist makers of the season so far."]
    for b in shown:
        lines += ["", f"{b.league_name.upper()} {b.season}".strip()]
        for key, _, _, _ in TABLES:
            rows = getattr(b, key)[:n]
            if rows:
                icon, word = ("⚽", "Goals") if key == "scorers" else ("🎯", "Assists")
                lines.append(f"{icon} {word}: " + " · ".join(f"{p.name} {p.value}" for p in rows))
    lines += ["", "Swipe for the full tables.", "Who finishes on top? 👇"]
    return "\n".join(lines)


def build(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str, force: bool = False) -> dict | str:
    """The post, or a sentence saying why there is none. force: every competition, changed or not."""
    from ..render.render import html, render_pages
    from ..writer import finish_caption
    from . import clubsite, headshots
    from .post import logo_uri, render_story
    from .themes import poster_for

    n = int(_cfg(cfg).get("top", 5))
    found, failed = boards(cfg)
    if not found:
        return NO_ESPN if failed else "no scorers yet this season"
    before = last_signatures(state)
    sigs = {b.league: signature(b, n) for b in found}
    shown = [b for b in found if force or before.get(b.league) != sigs[b.league]]
    for b in found:
        if b not in shown:
            log.info("%s: tables unchanged since the last post, left out", b.league_name)
    if not shown:
        return "no table has changed since the last post"
    shown = shown[: MAX_SLIDES // 2]

    local = now.astimezone(_zone(cfg))
    logos: dict[str, str] = {}
    photos: dict[str, object] = {}

    def logo(url: str) -> str:
        if url not in logos:
            logos[url] = logo_uri(url)
        return logos[url]

    def photo(p: espn.Leader):
        """Verified photo of a table leader (right player, current club's shirt), else None."""
        if p.athlete_id not in photos:
            photos[p.athlete_id] = (headshots.espn(p.athlete_id, p.team) or headshots.sportsdb(p.name, p.team)
                                    or clubsite.photo(p.name, p.team))
        return photos[p.athlete_id]

    slides_spec = [(b, t) for b in shown for t in TABLES if getattr(b, t[0])]
    leads = {(p.athlete_id or p.name): p for b, t in slides_spec for p in getattr(b, t[0])[:1]}
    missing = [f"{p.name} ({p.team})" for p in leads.values() if photo(p) is None]
    if missing:  # the rule: never a slide without the player's photo
        log.warning("top scorers post held: no verified photo for %s", ", ".join(missing))
        return NO_PHOTO + ", ".join(missing)
    pages = []
    for i, (b, (key, title, unit, race)) in enumerate(slides_spec):
        rows, level = top(getattr(b, key), n)
        lead = rows[0]
        color = lead.team_color if lead.team_color.lower() not in ("#ffffff", "#000000") else poster_for(b.league)["hot"]
        pages.append(html(
            "leaders.html.j2", p=poster_for(b.league), brand=cfg["brand"], label=b.league_name, date=f"{local:%d %b %Y}".upper(), season=b.season,
            title=title, unit=unit, race=race, lead=lead, lead_photo=photo(lead), lead_logo=logo(lead.team_logo),
            club=color, rows=[{"p": p, "logo": logo(p.team_logo)} for p in rows[1:]],
            level=level, last_value=rows[-1].value, more=i < len(slides_spec) - 1,
        ))
    out_dir = site_dir / run_id
    slides = render_pages(pages, out_dir, "leaders")
    story = render_story(slides[0], "Top scorers & assists", cfg, poster_for(shown[0].league), out_dir, "leaders")

    tags = list(cfg.get("hashtags", {}).get("leaders", ["#Football", "#TopScorers", "#GoldenBoot", "#Assists"]))
    tags += [t for b in shown for t in cfg.get("hashtags", {}).get("matches", {}).get(b.league, [])[:1]]
    names = ", ".join(b.league_name for b in shown)
    return {
        "kind": "carousel" if len(slides) > 1 else "single",
        "label": "Top scorers & assists",
        "images": [f"{run_id}/{s.name}" for s in slides],
        "story": f"{run_id}/{story.name}",
        "caption": finish_caption(caption(shown), list(dict.fromkeys(tags))),
        "used_ai": True,  # the caption is the tables themselves: nothing for Claude to write
        "state_update": {"leaders": [{"date": local.date().isoformat(),
                                      "sig": {b.league: sigs[b.league] for b in shown}}]},
        "summary": f"Top scorers & assists: {names}",
    }
