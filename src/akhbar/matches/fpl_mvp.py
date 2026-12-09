"""Premier League MVP from the official FPL data: the player with the highest
Bonus Points System (BPS) score in the fixture. FPL's BPS is the Premier League's
own per-match performance rating, built from Opta data.

We use a fixture from the final whistle (`finished_provisional`), so the post goes out at full
time; FPL only confirms the bonus later, and the top BPS player almost never changes by then.
"""
from __future__ import annotations

import httpx
from rapidfuzz import fuzz

from ..config import USER_AGENT
from . import teamnames
from .espn import Match, PlayerLine
from .mvp import MVP, _plural, winning_goal

BASE = "https://fantasy.premierleague.com/api"
POSITIONS = {1: "G", 2: "D", 3: "M", 4: "F"}

_cache: dict[str, object] = {}


class NotReady(Exception):
    """FPL has not confirmed this fixture yet; try again on a later run."""


def _client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30, follow_redirects=True)


def load(http: httpx.Client | None = None) -> tuple[dict, list]:
    """bootstrap-static and all fixtures, fetched once per process."""
    if "boot" not in _cache:
        client = http or _client()
        try:
            boot = client.get(f"{BASE}/bootstrap-static/")
            boot.raise_for_status()
            fixtures = client.get(f"{BASE}/fixtures/")
            fixtures.raise_for_status()
        finally:
            if http is None:
                client.close()
        _cache["boot"], _cache["fixtures"] = boot.json(), fixtures.json()
    return _cache["boot"], _cache["fixtures"]  # type: ignore[return-value]


def clear_cache() -> None:
    _cache.clear()


def _team_score(espn_name: str, fpl_team: dict) -> float:
    return max(teamnames.score(espn_name, fpl_team["name"]), teamnames.score(espn_name, fpl_team["short_name"]))


def find_fixture(match: Match, teams: dict, fixtures: list) -> dict | None:
    day = match.kickoff.strftime("%Y-%m-%d")
    best, best_score = None, 0.0
    for f in fixtures:
        if not (f.get("kickoff_time") or "").startswith(day):
            continue
        score = min(_team_score(match.home.name, teams[f["team_h"]]), _team_score(match.away.name, teams[f["team_a"]]))
        if score > best_score:
            best, best_score = f, score
    return best if best_score >= 80 else None


def status(match: Match, http: httpx.Client | None = None) -> str:
    """'ready' once FPL has confirmed the fixture, 'waiting' before that, 'missing' if not found."""
    boot, fixtures = load(http)
    fixture = find_fixture(match, {t["id"]: t for t in boot["teams"]}, fixtures)
    if fixture is None:
        return "missing"
    # finished_provisional = final whistle; the BPS scores are already final for the top player in practice
    return "ready" if fixture.get("finished") or fixture.get("finished_provisional") else "waiting"


def _name_score(a: str, b: str) -> float:
    return fuzz.token_set_ratio(a.lower(), b.lower())


def _stats(fixture: dict) -> dict[int, dict[str, int]]:
    """element id -> {identifier: value} for everything FPL recorded in the fixture."""
    out: dict[int, dict[str, int]] = {}
    for s in fixture.get("stats", []):
        for side in ("h", "a"):
            for row in s.get(side, []):
                out.setdefault(row["element"], {})[s["identifier"]] = row["value"]
    return out


def _espn_player(match: Match, team_id: str, el: dict) -> PlayerLine | None:
    names = [f"{el['first_name']} {el['second_name']}", el["web_name"]]
    best, best_score = None, 0.0
    for p in match.players:
        if p.team_id != team_id:
            continue
        score = max(_name_score(p.name, n) for n in names)
        if score > best_score:
            best, best_score = p, score
    return best if best_score >= 80 else None


def pick(match: Match, http: httpx.Client | None = None) -> MVP | None:
    boot, fixtures = load(http)
    teams = {t["id"]: t for t in boot["teams"]}
    elements = {e["id"]: e for e in boot["elements"]}

    fixture = find_fixture(match, teams, fixtures)
    if fixture is None:
        return None
    if not (fixture.get("finished") or fixture.get("finished_provisional")):
        raise NotReady(f"FPL fixture {fixture['id']} not confirmed yet")

    stats = _stats(fixture)
    ranked = sorted(stats.items(), key=lambda kv: (kv[1].get("bps", 0), kv[1].get("bonus", 0),
                                                   kv[1].get("goals_scored", 0)), reverse=True)
    if not ranked or ranked[0][1].get("bps", 0) <= 0:
        return None
    el_id, st = ranked[0]
    el = elements[el_id]

    espn_team = match.home if el["team"] == fixture["team_h"] else match.away
    player = _espn_player(match, espn_team.id, el) or PlayerLine(
        name=f"{el['first_name']} {el['second_name']}", team_id=espn_team.id, jersey="",
        position=POSITIONS.get(el["element_type"], ""), starter=True, stats={})

    reasons: list[str] = []
    win_goal = winning_goal(match)
    scored_winner = bool(win_goal and win_goal.scorer == player.name)
    if scored_winner:
        reasons.append(f"Scored the winner ({win_goal.minute})")
    if st.get("goals_scored"):
        txt = _plural(st["goals_scored"], "goal")
        pens = sum(1 for g in match.goals if g.scorer == player.name and g.kind == "penalty")
        if pens:
            txt += f" ({pens} pen)"
        reasons.append(txt)
    if st.get("assists"):
        reasons.append(_plural(st["assists"], "assist"))
    if st.get("penalties_saved"):
        reasons.append(_plural(st["penalties_saved"], "penalty save"))
    if st.get("saves"):
        reasons.append(_plural(st["saves"], "save"))
    if el["element_type"] in (1, 2) and match.opponent(espn_team.id).score == 0:
        reasons.append("Clean sheet")
    if st.get("defensive_contribution", 0) >= 10 and len(reasons) < 2:
        reasons.append(f"{st['defensive_contribution']} defensive actions")
    reasons = reasons[:2] + [f"Top FPL bonus score ({st['bps']} BPS)"]
    return MVP(player=player, points=float(st["bps"]), reasons=reasons,
               winner_minute=win_goal.minute if scored_winner else "", source="fpl",
               fpl_code=int(el.get("code") or 0))
