"""League table after each round: one post per competition, the whole table over two or three
slides, with the zones (Champions League places, relegation, ...) and an arrow for every club
that moved since our last table post.

When: the morning after a competition's games, on a day that competition has no game. "Games were
played" comes from the bot's own match posts, so the 5-minute check needs no extra request on
quiet days. No player is featured, so the post never waits for a photo."""
from __future__ import annotations

import hashlib
import logging
import math
from datetime import datetime, timedelta
from pathlib import Path

from . import espn

log = logging.getLogger(__name__)

NO_ESPN = "ESPN could not be read"
RETRY_MINUTES = 30       # ESPN unreadable: look again after this long (inside the morning window)
LOOK_BACK_DAYS = 3       # before the first table post: games this recent count as "a round was played"
MAX_SLIDES = 10
# zone colours, in table order from the top; ESPN's own pastels are too alike to tell apart
ZONE_COLORS = ["#22d37f", "#3d9bff", "#ffb020", "#c77dff"]
ZONE_OUT = "#ff5570"     # relegation, eliminated


def _cfg(cfg: dict) -> dict:
    return cfg.get("tables", {})


def _zone(cfg: dict):
    from ..timefmt import zone

    return zone(cfg)


def leagues(cfg: dict) -> list[str]:
    return _cfg(cfg).get("leagues") or cfg.get("matches", {}).get("leagues") or list(espn.LEAGUES)


def _when(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def last_post(state: dict, league: str) -> dict | None:
    """Our last table post for this competition (it holds every club's place then)."""
    posts = [e for e in state.get("tables", []) if e.get("league") == league and e.get("pos")]
    return posts[-1] if posts else None


def _in_window(cfg: dict, now: datetime) -> bool:
    c = _cfg(cfg)
    local = now.astimezone(_zone(cfg))
    start = datetime.strptime(c.get("post_after_local", "10:00"), "%H:%M")
    minutes = local.hour * 60 + local.minute - (start.hour * 60 + start.minute)
    return 0 <= minutes < float(c.get("window_hours", 3)) * 60


def _played_since_last(state: dict, league: str, now: datetime) -> bool:
    """Has the bot posted a full-time result of this competition since the last time its table
    was posted (or looked at and found unchanged)?"""
    seen = [_when(e.get("at", "")) for e in state.get("tables", []) if e.get("league") == league and not e.get("retry_at")]
    since = max([t for t in seen if t] or [now - timedelta(days=LOOK_BACK_DAYS)])
    for m in state.get("matches", []):
        at = _when(m.get("at", ""))
        if str(m.get("id", "")).startswith(league + ":") and m.get("status") == "posted" and at and at > since:
            return True
    return False


def candidates(cfg: dict, state: dict, now: datetime) -> list[str]:
    """Competitions whose table may be due, from the bot's own notes only (no request)."""
    if not _cfg(cfg).get("enabled", True) or not _in_window(cfg, now):
        return []
    today = now.astimezone(_zone(cfg)).date().isoformat()
    out = []
    for lg in leagues(cfg):
        waits = [e for e in state.get("tables", []) if e.get("league") == lg and e.get("date") == today]
        if any(not e.get("retry_at") or now < (_when(e["retry_at"]) or now) for e in waits):
            continue  # posted or looked at today, or ESPN was unreadable a moment ago
        if _played_since_last(state, lg, now):
            out.append(lg)
    return out


def ready(cfg: dict, state: dict, now: datetime) -> list[str]:
    """Competitions whose round is over: games were played since the last table and none is on today."""
    found = candidates(cfg, state, now)
    if not found:
        return []
    tz = _zone(cfg)
    playing = {f.league for f in espn.fixtures_on(now.astimezone(tz).date(), tz, found)}
    for lg in found:
        if lg in playing:
            log.info("%s: more games today, the table waits", lg)
    return [lg for lg in found if lg not in playing]


def signature(table: espn.Table) -> str:
    text = "|".join(f"{r.rank}:{r.team_id}:{r.played}:{r.points}:{r.gd}" for r in table.rows)
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def set_moves(table: espn.Table, before: dict | None) -> None:
    """Places gained (+) or lost (-) by each club since our last table post."""
    old = (before or {}).get("pos") or {}
    for r in table.rows:
        r.move = old[r.team_id] - r.rank if r.team_id in old else None


def color_zones(table: espn.Table) -> None:
    """One clear colour per zone: green, blue, amber from the top; red for going down or out."""
    colors: dict[str, str] = {}
    for r in table.rows:
        if not r.zone:
            r.zone_color = ""
            continue
        if r.zone not in colors:
            out = any(w in r.zone.lower() for w in ("relegat", "eliminat"))
            used = sum(1 for c in colors.values() if c != ZONE_OUT)
            colors[r.zone] = ZONE_OUT if out else ZONE_COLORS[used % len(ZONE_COLORS)]
        r.zone_color = colors[r.zone]


def chunks(rows: list, most: int = 12) -> list[list]:
    """The table in equal parts of at most `most` rows: 20 clubs -> 10 + 10, 36 -> 12 + 12 + 12."""
    parts = max(1, math.ceil(len(rows) / most))
    size = math.ceil(len(rows) / parts)
    return [rows[i:i + size] for i in range(0, len(rows), size)]


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def caption(table: espn.Table) -> str:
    rows = table.rows
    lines = [f"{table.league_name} table after matchday {table.matchday} 📊", ""]
    lines += [f"{r.rank}. {r.name} · {r.points} pts" for r in rows[:5]]
    down = [r for r in rows if "relegat" in r.zone.lower()]
    if down:
        lines += ["", "Relegation zone: " + " · ".join(f"{r.name} ({r.points})" for r in down)]
    movers = sorted([r for r in rows if r.move], key=lambda r: (-abs(r.move), r.rank))[:3]
    if movers:
        lines += [""] + [f"{'⬆️' if r.move > 0 else '⬇️'} {r.name} {'up' if r.move > 0 else 'down'} {abs(r.move)} "
                         f"to {_ordinal(r.rank)}" for r in movers]
    lines += ["", "Swipe for the full table.", "Where does your club finish? 👇"]
    return "\n".join(lines)


def build_post(table: espn.Table, cfg: dict, now: datetime, site_dir: Path, run_id: str) -> dict:
    from ..render.render import html, render_pages
    from ..writer import finish_caption
    from .post import logo_uri, render_story
    from .themes import poster_for

    local = now.astimezone(_zone(cfg))
    p = poster_for(table.league)
    color_zones(table)
    logos = {r.team_id: logo_uri(r.logo) for r in table.rows}
    parts = chunks(table.rows)[:MAX_SLIDES]
    pages = []
    for i, part in enumerate(parts):
        zones = list(dict.fromkeys((r.zone, r.zone_color) for r in part if r.zone))
        pages.append(html(
            "table.html.j2", p=p, brand=cfg["brand"], label=table.league_name, date=f"{local:%d %b %Y}".upper(),
            matchday=table.matchday, rows=part, logos=logos, zones=zones, first=part[0].rank, last=part[-1].rank,
            lead=i == 0, more=i < len(parts) - 1,
        ))
    prefix = f"table-{table.league.replace('.', '')}"
    out_dir = site_dir / run_id
    slides = render_pages(pages, out_dir, prefix)
    title = f"{table.league_name} table after matchday {table.matchday}"
    story = render_story(slides[0], f"{table.league_name} table", cfg, p, out_dir, prefix)
    tags = list(cfg.get("hashtags", {}).get("tables", ["#Football", "#LeagueTable"]))
    tags += cfg.get("hashtags", {}).get("matches", {}).get(table.league, [])[:1]
    return {
        "kind": "carousel" if len(slides) > 1 else "single",
        "label": "League table",
        "images": [f"{run_id}/{s.name}" for s in slides],
        "story": f"{run_id}/{story.name}",
        "caption": finish_caption(caption(table), list(dict.fromkeys(tags))),
        "used_ai": True,  # the caption is the table itself: nothing for Claude to write
        "state_update": {"tables": [{
            "league": table.league, "date": local.date().isoformat(), "at": now.isoformat(),
            "matchday": table.matchday, "sig": signature(table), "pos": {r.team_id: r.rank for r in table.rows},
        }]},
        "summary": title,
    }


def build(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str, force: bool = False) -> tuple[list[dict], bool]:
    """(posts, the bot's notes changed). The scheduled run builds the competitions whose round is
    over; a run started by hand outside that moment builds every table that changed since its last
    post (force: every table)."""
    due = ready(cfg, state, now)
    local = now.astimezone(_zone(cfg))
    posts, changed = [], False

    def note(lg: str, reason: str, retry: bool) -> None:
        """A due table that was not built: remembered, so the 5-minute check stops asking."""
        nonlocal changed
        entries = state.setdefault("tables", [])
        today = local.date().isoformat()
        entries[:] = [e for e in entries if not (e.get("league") == lg and e.get("date") == today and e.get("retry_at"))]
        entry = {"league": lg, "date": today, "at": now.isoformat(), "skipped": reason}
        if retry:
            entry["retry_at"] = (now + timedelta(minutes=RETRY_MINUTES)).isoformat()
        entries.append(entry)
        changed = True

    for lg in (due or leagues(cfg)):
        table = espn.league_table(lg)
        if table is None or not table.rows:
            log.warning("%s: no table from ESPN", lg)
            if lg in due:
                note(lg, NO_ESPN, retry=True)
            continue
        before = last_post(state, lg)
        if not force and before and before.get("sig") == signature(table):
            log.info("%s: table unchanged since the last post", table.league_name)
            if lg in due:
                note(lg, "table unchanged", retry=False)
            continue
        set_moves(table, before)
        posts.append(build_post(table, cfg, now, site_dir, run_id))
    return posts, changed
