"""Builds the daily FPL carousel: cover, one slide per BUY/SELL call, and our suggested move."""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import httpx

log = logging.getLogger(__name__)


def _club_info(bootstrap: dict) -> dict[int, dict]:
    """FPL team id -> {name, color, crest} using ESPN's club list (crest + colours)."""
    from ..matches import espn, teamnames
    from ..matches.post import logo_uri

    try:
        clubs = espn.league_teams("eng.1")
    except httpx.HTTPError as exc:
        log.warning("ESPN club list unavailable: %s", exc)
        clubs = []
    by_id = {c.id: c for c in clubs}
    names = {c.id: c.name for c in clubs}
    out: dict[int, dict] = {}
    for t in bootstrap["teams"]:
        match_id = teamnames.best(t["name"], names) if names else None
        club = by_id.get(match_id) if match_id else None
        if club is None:
            out[t["id"]] = {"name": t["name"], "color": "#3a3f55", "crest": ""}
            continue
        color = club.color if club.color.lower() not in ("#ffffff", "#000000") else club.alt_color
        out[t["id"]] = {"name": club.name, "color": color, "crest_url": club.logo, "crest": ""}
    return out


def build(cfg: dict, state: dict, now: datetime, site_dir: Path, run_id: str, force: bool) -> dict | str:
    from ..matches import headshots, photo
    from ..matches.post import logo_uri, render_story
    from ..matches.themes import FPL as T
    from ..render.render import html, render_pages
    from ..writer import finish_caption, write_fpl_cards
    from .analysis import analyse, choose_theme
    from .api import fetch_data
    from .picks import plan as make_plan, writer_data

    today = now.date().isoformat()
    if not force and any(e.get("date") == today for e in state["fpl"]):
        return "FPL post already made today"

    bootstrap, fixtures = fetch_data()
    a = analyse(bootstrap, fixtures, int(cfg["fpl"].get("horizon_gws", 4)), now)
    if a is None:
        return "no upcoming gameweek"
    theme = choose_theme(a, cfg["fpl"], now)
    recent: set[int] = set()
    for e in state["fpl"][-2:]:
        recent.update(e.get("players", []))
    p = make_plan(a, theme, cfg["fpl"], exclude=recent)
    if not p.buys:
        return "no FPL calls this time"
    log.info("FPL GW%s theme=%s buys=%s sells=%s", p.gw, theme,
             [c.player.name for c in p.buys], [c.player.name for c in p.sells])

    clubs = _club_info(bootstrap)
    crest_cache: dict[str, str] = {}

    def crest(team_id: int) -> str:
        url = clubs.get(team_id, {}).get("crest_url", "")
        if url and url not in crest_cache:
            crest_cache[url] = logo_uri(url)
        return crest_cache.get(url, "")

    people = [c.player for c in p.cards] + ([p.move.buy] if p.move and p.move.buy not in [c.player for c in p.cards] else [])
    crests = {pl.id: crest(pl.team_id) for pl in people}
    photos = {}
    for pl in people:
        club = clubs.get(pl.team_id, {}).get("name", pl.team)
        photos[pl.id] = (headshots.fpl(pl.code) or headshots.sportsdb(pl.full_name or pl.name, club)
                         or photo.find(pl.full_name or pl.name, club))

    takes, move_take, body, used_ai = write_fpl_cards(writer_data(p), cfg)
    for c, take in zip(p.cards, takes):
        c.take = take
    if p.move:
        p.move.take = move_take

    brand = cfg["brand"]
    total = 1 + len(p.cards) + (1 if p.move else 0)
    hero = p.buys[0].player
    pages = [html("fpl_cover.v2.html.j2", t=T, brand=brand, plan=p, crests=crests, hero_photo=photos.get(hero.id),
                  hero_crest=crests.get(hero.id), hero_color=clubs.get(hero.team_id, {}).get("color", "#3a3f55"))]
    for i, c in enumerate(p.cards, start=2):
        info = clubs.get(c.player.team_id, {})
        pages.append(html("fpl_call.html.j2", t=T, brand=brand, card=c, gw=p.gw, gw_range=p.gw_range,
                          index=i, total=total, photo=photos.get(c.player.id), crest=crests.get(c.player.id),
                          club_name=info.get("name", c.player.team), club_color=info.get("color", "#3a3f55")))
    if p.move:
        credits = " · ".join(ph.credit.replace("Photo: ", "") for ph in
                             (photos.get(p.move.sell.id), photos.get(p.move.buy.id)) if ph)
        pages.append(html("fpl_move.html.j2", t=T, brand=brand, plan=p, index=total, total=total,
                          photos=photos, crests=crests, credits=("Photos: " + credits) if credits else "Data: official FPL API · our model"))
    out_dir = site_dir / run_id
    slides = render_pages(pages, out_dir, "fpl")
    story = render_story(slides[0], p.title, cfg, T["bg"], T["buy"], T["buy_ink"], out_dir, "fpl")

    return {
        "kind": "carousel",
        "label": "FPL",
        "images": [f"{run_id}/{s.name}" for s in slides],
        "story": f"{run_id}/{story.name}",
        "caption": finish_caption(body, cfg["hashtags"]["fpl"]),
        "used_ai": used_ai,
        "state_update": {"fpl": [{"date": today, "gw": p.gw, "theme": theme, "players": p.player_ids()}]},
        "summary": p.title,
    }
