"""Finished matches and player stats from ESPN's public site API (free, no key)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import logging

import httpx

log = logging.getLogger(__name__)

BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
LEAGUES = {
    "eng.1": "Premier League",
    "esp.1": "La Liga",
    "uefa.champions": "Champions League",
}


@dataclass
class Team:
    id: str
    name: str
    abbr: str
    score: int
    color: str
    alt_color: str
    winner: bool
    logo: str = ""


@dataclass
class Goal:
    minute: str
    scorer: str
    assist: str
    team_id: str
    kind: str  # "goal", "penalty", "own goal"


@dataclass
class PlayerLine:
    name: str
    team_id: str
    jersey: str
    position: str
    starter: bool
    stats: dict[str, float] = field(default_factory=dict)
    athlete_id: str = ""

    def s(self, key: str) -> int:
        return int(self.stats.get(key, 0) or 0)


@dataclass
class Match:
    id: str
    league: str
    league_name: str
    kickoff: datetime
    venue: str
    home: Team
    away: Team
    goals: list[Goal]
    players: list[PlayerLine]
    team_stats: dict[str, dict[str, str]] = field(default_factory=dict)  # team id -> {stat: value}

    def team(self, team_id: str) -> Team:
        return self.home if self.home.id == team_id else self.away

    def opponent(self, team_id: str) -> Team:
        return self.away if self.home.id == team_id else self.home


def _client() -> httpx.Client:
    # ESPN refuses custom bot user agents; the plain httpx default identifies us honestly
    return httpx.Client(timeout=30, follow_redirects=True)


def finished_event_ids(now: datetime, max_age_hours: float = 14, min_minutes: float = 0,
                       leagues: list[str] | None = None) -> list[tuple[str, str]]:
    """(league, event_id) for finished matches that kicked off between max_age_hours and
    min_minutes ago (the gap gives the data providers time to settle the stats)."""
    out = []
    days = {now.date(), (now - timedelta(days=1)).date()}
    with _client() as http:
        for league in leagues or LEAGUES:
            for day in sorted(days):
                try:
                    r = http.get(f"{BASE}/{league}/scoreboard", params={"dates": day.strftime("%Y%m%d")})
                    r.raise_for_status()
                    events = r.json().get("events", [])
                except (httpx.HTTPError, ValueError) as exc:  # one slow league must not stop the rest
                    log.warning("ESPN scoreboard %s %s failed: %s", league, day, exc)
                    continue
                for ev in events:
                    status = ev["status"]["type"]
                    kickoff = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
                    age = now - kickoff
                    if status.get("completed") and status.get("state") == "post" \
                            and timedelta(minutes=min_minutes) <= age <= timedelta(hours=max_age_hours):
                        out.append((league, ev["id"]))
    return list(dict.fromkeys(out))


def _kind(type_text: str) -> str | None:
    t = type_text.lower()
    if "own goal" in t:
        return "own goal"
    if "penalty - scored" in t:
        return "penalty"
    if t.startswith("goal"):
        return "goal"
    return None


def parse_summary(league: str, data: dict) -> Match:
    comp = data["header"]["competitions"][0]
    teams = {}
    for c in comp["competitors"]:
        t = c["team"]
        teams[c["homeAway"]] = Team(
            id=str(t["id"]), name=t.get("displayName") or t.get("name"), abbr=t.get("abbreviation", ""),
            score=int(c.get("score") or 0), color="#" + (t.get("color") or "333333"),
            alt_color="#" + (t.get("alternateColor") or "999999"), winner=bool(c.get("winner")),
            logo=((t.get("logos") or [{}])[0].get("href") or t.get("logo")
                  or f"https://a.espncdn.com/i/teamlogos/soccer/500/{t['id']}.png"),
        )
    goals = []
    for k in data.get("keyEvents", []):
        kind = _kind(k.get("type", {}).get("text", ""))
        if not kind:
            continue
        parts = [p.get("athlete", {}).get("displayName", "") for p in k.get("participants", [])]
        goals.append(Goal(
            minute=k.get("clock", {}).get("displayValue", ""), scorer=parts[0] if parts else "",
            assist=parts[1] if len(parts) > 1 and kind != "own goal" else "",
            team_id=str((k.get("team") or {}).get("id", "")), kind=kind,
        ))
    players = []
    for roster in data.get("rosters", []):
        tid = str(roster["team"]["id"])
        for p in roster.get("roster", []):
            stats = {s["name"]: s.get("value") or 0 for s in p.get("stats", [])}
            if not stats.get("appearances"):
                continue
            players.append(PlayerLine(
                name=p["athlete"].get("displayName", ""), team_id=tid, jersey=str(p.get("jersey", "")),
                position=(p.get("position") or {}).get("abbreviation", ""), starter=bool(p.get("starter")),
                stats=stats, athlete_id=str(p["athlete"].get("id", "")),
            ))
    team_stats = {
        str(t["team"]["id"]): {x["name"]: x.get("displayValue", "") for x in t.get("statistics", [])}
        for t in (data.get("boxscore") or {}).get("teams", [])
    }
    return Match(
        id=str(data["header"]["id"]), league=league, league_name=LEAGUES.get(league, league),
        kickoff=datetime.fromisoformat(comp["date"].replace("Z", "+00:00")).astimezone(timezone.utc),
        venue=(data.get("gameInfo", {}).get("venue") or {}).get("fullName", ""),
        home=teams["home"], away=teams["away"], goals=goals, players=players, team_stats=team_stats,
    )


def fetch_match(league: str, event_id: str) -> Match:
    with _client() as http:
        r = http.get(f"{BASE}/{league}/summary", params={"event": event_id})
        r.raise_for_status()
        return parse_summary(league, r.json())


def league_teams(league: str = "eng.1") -> list[Team]:
    """Every club in a league with ESPN's colours and crest (used by the FPL cards)."""
    with _client() as http:
        r = http.get(f"{BASE}/{league}/teams")
        r.raise_for_status()
        data = r.json()
    out = []
    for entry in data["sports"][0]["leagues"][0]["teams"]:
        t = entry["team"]
        out.append(Team(
            id=str(t["id"]), name=t.get("displayName", ""), abbr=t.get("abbreviation", ""), score=0,
            color="#" + (t.get("color") or "333333"), alt_color="#" + (t.get("alternateColor") or "999999"),
            winner=False, logo=((t.get("logos") or [{}])[0].get("href") or ""),
        ))
    return out
