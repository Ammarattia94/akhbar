"""Daily "today's matches" post: every Premier League, La Liga and Champions League game of the day,
one slide per competition (7 games per slide), kick-off times in the configured time zone."""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import espn

log = logging.getLogger(__name__)
PER_SLIDE = 7


def _cfg(cfg: dict) -> dict:
    return cfg.get("fixtures", {})


def tz(cfg: dict) -> ZoneInfo:
    from ..timefmt import zone

    return zone(cfg)


def tz_label(cfg: dict) -> str:
    from ..timefmt import display

    return display(cfg)["label"]


def due(cfg: dict, state: dict, now: datetime) -> bool:
    """After the posting time, once a day."""
    f = _cfg(cfg)
    if not f.get("enabled", True):
        return False
    local = now.astimezone(tz(cfg))
    if any(e.get("date") == local.date().isoformat() for e in state.get("fixtures", [])):
        return False
    return local.strftime("%H:%M") >= f.get("post_after_local", "09:00")  # in the display time zone


def todays(cfg: dict, now: datetime) -> list[espn.Fixture]:
    return espn.fixtures_on(now.astimezone(tz(cfg)).date(), tz(cfg), cfg.get("matches", {}).get("leagues"))


def caption(games: list[espn.Fixture], cfg: dict, zone: ZoneInfo) -> str:
    lines = ["Today's matches 🗓️"]
    league = None
    for g in games:
        if g.league != league:
            league = g.league
            lines += ["", g.league_name.upper()]
        lines.append(f"{g.home.name} v {g.away.name} · {g.kickoff.astimezone(zone):%H:%M}")
    lines += ["", f"Times: {tz_label(cfg)}. Half-time and full-time posts after every game.",
              "Who are you backing today? 👇"]
    return "\n".join(lines)


def build(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str) -> dict | str:
    from ..render.render import html, render_pages
    from ..writer import finish_caption
    from .post import logo_uri, render_story
    from .themes import poster_for, theme_for

    zone = tz(cfg)
    games = todays(cfg, now)
    if not games:
        return "no games today"
    local = now.astimezone(zone)
    label = tz_label(cfg).upper()
    logos: dict[str, str] = {}

    def logo(team) -> str:
        if team.logo not in logos:
            logos[team.logo] = logo_uri(team.logo)
        return logos[team.logo]

    groups: list[tuple[str, list[espn.Fixture]]] = []
    for g in games:
        if not groups or groups[-1][0] != g.league:
            groups.append((g.league, []))
        groups[-1][1].append(g)
    chunks = [(lg, gs[i:i + PER_SLIDE], len(gs)) for lg, gs in groups for i in range(0, len(gs), PER_SLIDE)]
    pages = []
    for n, (lg, gs, count) in enumerate(chunks):
        rows = [{"home": g.home, "away": g.away, "time": f"{g.kickoff.astimezone(zone):%H:%M}",
                 "home_logo": logo(g.home), "away_logo": logo(g.away)} for g in gs]
        pages.append(html("fixtures.html.j2", p=poster_for(lg), brand=cfg["brand"], label=theme_for(lg)["label"],
                          date=f"{local:%a %d %b}".upper(), rows=rows, count=count, tz_label=label,
                          more=n < len(chunks) - 1))
    out_dir = site_dir / run_id
    slides = render_pages(pages, out_dir, "fixtures")
    story = render_story(slides[0], f"Today's matches · {local:%d %b}", cfg, poster_for(chunks[0][0]), out_dir, "fixtures")
    tags = ["#Football", "#Matchday"] + [t for lg, _ in groups for t in cfg.get("hashtags", {}).get("matches", {}).get(lg, [])[:1]]
    return {
        "kind": "carousel" if len(slides) > 1 else "single",
        "label": "Today's matches",
        "images": [f"{run_id}/{s.name}" for s in slides],
        "story": f"{run_id}/{story.name}",
        "caption": finish_caption(caption(games, cfg, zone), list(dict.fromkeys(tags))),
        "used_ai": True,
        "state_update": {"fixtures": [{"date": local.date().isoformat(), "games": len(games)}]},
        "summary": f"Today's matches: {len(games)} games",
    }
