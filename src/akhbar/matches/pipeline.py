"""Finds finished matches that are ready to post and builds one post per match."""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import httpx

from . import clubsite, espn, fpl_mvp
from .mvp import MVP

log = logging.getLogger(__name__)

MAX_TRIES = 3  # a match that fails to build this many times is given up


def key(league: str, event_id: str) -> str:
    return f"{league}:{event_id}"


def finished_keys(state: dict) -> set[str]:
    """Matches already posted, or given up after repeated failures."""
    return {e["id"] for e in state.get("matches", [])
            if e.get("status") == "posted" or int(e.get("tries", 0)) >= MAX_TRIES}


def pending(state: dict, cfg: dict, now: datetime) -> list[espn.Match]:
    """Finished, not yet posted matches whose data is final, oldest first."""
    mcfg = cfg.get("matches", {})
    ids = espn.finished_event_ids(
        now, float(mcfg.get("max_age_hours", 14)), float(mcfg.get("min_minutes_after_kickoff", 125)),
        mcfg.get("leagues"),
    )
    done = finished_keys(state)
    out: list[espn.Match] = []
    for league, event_id in ids:
        if key(league, event_id) in done:
            continue
        try:
            match = espn.fetch_match(league, event_id)
        except httpx.HTTPError as exc:
            log.warning("ESPN summary %s failed: %s", event_id, exc)
            continue
        if not match.players:
            log.info("%s: no player stats yet", event_id)
            continue
        if league == "eng.1":
            try:
                if fpl_mvp.status(match) == "waiting":
                    log.info("%s v %s: waiting for FPL to confirm bonus points", match.home.name, match.away.name)
                    continue
            except httpx.HTTPError as exc:
                log.warning("FPL unavailable (%s); trying again next run", exc)
                continue
        out.append(match)
    out.sort(key=lambda m: m.kickoff)
    return out


def ht_key(league: str, event_id: str) -> str:
    return f"ht:{league}:{event_id}"


def pending_halftime(state: dict, cfg: dict, now: datetime) -> list[espn.Match]:
    """Matches at half time (or just after) that have no half-time post yet."""
    mcfg = cfg.get("matches", {})
    if not mcfg.get("halftime", True):
        return []
    done = finished_keys(state)
    out: list[espn.Match] = []
    for league, event_id in espn.halftime_event_ids(now, mcfg.get("leagues"), int(mcfg.get("halftime_late_minutes", 15))):
        if ht_key(league, event_id) in done:
            continue
        try:
            out.append(espn.fetch_match(league, event_id))
        except httpx.HTTPError as exc:
            log.warning("ESPN summary %s failed: %s", event_id, exc)
    out.sort(key=lambda m: m.kickoff)
    return out


def build_halftime_post(match: espn.Match, cfg: dict, site_dir: Path, run_id: str) -> dict:
    from ..writer import finish_caption, write_halftime
    from . import post

    prefix = f"ht-{match.league.replace('.', '')}-{match.id}"
    out = post.render_halftime(match, cfg, site_dir / run_id, prefix)
    facts = post.ht_facts(match)
    if out.get("top"):
        facts["top_player_first_half"] = {"name": out["top"].player.name,
                                          "team": match.team(out["top"].player.team_id).name,
                                          "reasons": out["top"].reasons}
    body, used_ai = write_halftime(facts, cfg)
    h, a = post.ht_score(match)
    title = f"HT {match.home.name} {h}-{a} {match.away.name}"
    log.info("%s", title)
    tags = [t for t in hashtags(match, cfg) if t != "#MatchReport" and t != "#MVP"] + ["#HalfTime"]
    return {
        "kind": "carousel" if len(out["slides"]) > 1 else "single",
        "label": f"{match.league_name} · Half time",
        "images": [f"{run_id}/{p.name}" for p in out["slides"]],
        "story": f"{run_id}/{out['story'].name}",
        "caption": finish_caption(body, tags),
        "used_ai": used_ai,
        "state_update": {"matches": [{"id": ht_key(match.league, match.id), "status": "posted", "title": title}]},
        "summary": title,
    }


def choose_mvp(match: espn.Match) -> MVP | None:
    """Premier League: official FPL BPS. Other competitions (or FPL not found): our stats model."""
    from . import mvp

    if match.league == "eng.1":
        try:
            found = fpl_mvp.pick(match)
            if found:
                return found
            log.warning("FPL fixture not found for %s v %s; using the stats model", match.home.name, match.away.name)
        except fpl_mvp.NotReady:
            raise
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            log.warning("FPL MVP failed (%s); using the stats model", exc)
    return mvp.pick(match)


def hashtags(match: espn.Match, cfg: dict) -> list[str]:
    tags = list(cfg.get("hashtags", {}).get("matches", {}).get(match.league, []))
    for team in (match.home, match.away):
        tag = "#" + "".join(ch for ch in team.name if ch.isalnum())
        if tag not in tags:
            tags.append(tag)
    return tags


def build_post(match: espn.Match, cfg: dict, site_dir: Path, run_id: str) -> dict:
    """Images, Story and caption for one match, as a manifest entry."""
    from ..writer import finish_caption, write_match
    from . import headshots, post

    best = choose_mvp(match)
    if best is None:
        raise RuntimeError(f"no MVP for event {match.id}")
    team = match.team(best.player.team_id)
    # only ID- or current-club-verified photos (see headshots.py); none -> club crest
    pic = (headshots.fpl(best.fpl_code) or headshots.espn(best.player.athlete_id, team.name)
           or headshots.sportsdb(best.player.name, team.name)
           or clubsite.photo(best.player.name, team.name))
    prefix = f"{match.league.replace('.', '')}-{match.id}"
    out = post.render(match, best, pic, cfg, site_dir / run_id, prefix)
    body, used_ai = write_match(post.facts(match, best), cfg)
    title = f"{match.home.name} {match.home.score}-{match.away.score} {match.away.name}"
    log.info("%s | MVP %s (%s)", title, best.player.name, ", ".join(best.reasons))
    if pic is None:
        log.warning("%s: no verified photo for MVP %s (%s); club badge used", title, best.player.name, team.name)
    return {
        "kind": "carousel" if len(out["slides"]) > 1 else "single",
        "label": match.league_name + ("" if pic else f" ⚠️ no verified photo for {best.player.name}"),
        "images": [f"{run_id}/{p.name}" for p in out["slides"]],
        "story": f"{run_id}/{out['story'].name}",
        "caption": finish_caption(body, hashtags(match, cfg)),
        "used_ai": used_ai,
        "state_update": {"matches": [{"id": key(match.league, match.id), "status": "posted", "title": title}]},
        "summary": f"{title} | MVP {best.player.name}",
    }


def record_failure(state: dict, match_key: str, error: str, at: str) -> None:
    for e in state.setdefault("matches", []):
        if e["id"] == match_key:
            e["tries"] = int(e.get("tries", 0)) + 1
            e["error"], e["at"] = error[:200], at
            return
    state["matches"].append({"id": match_key, "status": "failed", "tries": 1, "error": error[:200], "at": at})
