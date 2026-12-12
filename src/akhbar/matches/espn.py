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
    ht: int | None = None  # first-half goals (ESPN linescores)


@dataclass
class Goal:
    minute: str
    scorer: str
    assist: str
    team_id: str
    kind: str  # "goal", "penalty", "own goal"
    scorer_id: str = ""  # ESPN athlete id (for a verified photo)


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
    status: str = ""      # ESPN status name, e.g. STATUS_HALFTIME, STATUS_FULL_TIME
    period: int = 0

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


def _first_half(competitor: dict) -> int | None:
    try:
        return int(competitor["linescores"][0]["displayValue"])
    except (KeyError, IndexError, TypeError, ValueError):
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
            ht=_first_half(c),
        )
    goals = []
    for k in data.get("keyEvents", []):
        kind = _kind(k.get("type", {}).get("text", ""))
        if not kind:
            continue
        parts = [p.get("athlete", {}).get("displayName", "") for p in k.get("participants", [])]
        ids = [str(p.get("athlete", {}).get("id", "")) for p in k.get("participants", [])]
        goals.append(Goal(
            minute=k.get("clock", {}).get("displayValue", ""), scorer=parts[0] if parts else "",
            assist=parts[1] if len(parts) > 1 and kind != "own goal" else "",
            team_id=str((k.get("team") or {}).get("id", "")), kind=kind, scorer_id=ids[0] if ids else "",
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
        status=((comp.get("status") or {}).get("type") or {}).get("name", ""),
        period=int((comp.get("status") or {}).get("period") or 0),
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


def _clock_minutes(text: str) -> int:
    """"52'" -> 52, "45'+3'" -> 45, "" -> 0."""
    digits = ""
    for ch in text or "":
        if not ch.isdigit():
            break
        digits += ch
    return int(digits) if digits else 0


def _events(http: httpx.Client, league: str, day) -> list[dict]:
    try:
        r = http.get(f"{BASE}/{league}/scoreboard", params={"dates": day.strftime("%Y%m%d")})
        r.raise_for_status()
        return r.json().get("events", [])
    except (httpx.HTTPError, ValueError) as exc:  # one slow league must not stop the rest
        log.warning("ESPN scoreboard %s %s failed: %s", league, day, exc)
        return []


def halftime_event_ids(now: datetime, leagues: list[str] | None = None, late_minutes: int = 15) -> list[tuple[str, str]]:
    """(league, event_id) for matches at half time, or at most late_minutes into the second
    half (so a delayed check still catches the break; the score is then the half-time one)."""
    out = []
    with _client() as http:
        for league in leagues or LEAGUES:
            for ev in _events(http, league, now.date()):
                st = ev["status"]
                name, state = st["type"].get("name", ""), st["type"].get("state", "")
                second = state == "in" and int(st.get("period") or 0) == 2 \
                    and _clock_minutes(st.get("displayClock", "")) <= 45 + late_minutes
                if name == "STATUS_HALFTIME" or second:
                    out.append((league, ev["id"]))
    return list(dict.fromkeys(out))


@dataclass
class Fixture:
    id: str
    league: str
    league_name: str
    kickoff: datetime
    home: Team
    away: Team
    venue: str = ""


def _fixture(league: str, ev: dict) -> Fixture | None:
    comp = ev["competitions"][0]
    teams = {}
    for c in comp.get("competitors", []):
        t = c.get("team", {})
        teams[c.get("homeAway")] = Team(
            id=str(t.get("id", "")), name=t.get("displayName") or t.get("name", ""), abbr=t.get("abbreviation", ""),
            score=0, color="#" + (t.get("color") or "333333"), alt_color="#" + (t.get("alternateColor") or "999999"),
            winner=False, logo=t.get("logo") or f"https://a.espncdn.com/i/teamlogos/soccer/500/{t.get('id')}.png",
        )
    if "home" not in teams or "away" not in teams:
        return None
    return Fixture(
        id=str(ev["id"]), league=league, league_name=LEAGUES.get(league, league),
        kickoff=datetime.fromisoformat(ev["date"].replace("Z", "+00:00")).astimezone(timezone.utc),
        home=teams["home"], away=teams["away"], venue=(comp.get("venue") or {}).get("fullName", ""),
    )


def fixtures_on(day, tz, leagues: list[str] | None = None) -> list[Fixture]:
    """Matches kicking off on `day` in time zone `tz`, by competition then kick-off."""
    out: list[Fixture] = []
    seen: set[str] = set()
    with _client() as http:
        for league in leagues or LEAGUES:
            for d in (day - timedelta(days=1), day, day + timedelta(days=1)):  # ESPN groups days in US time
                for ev in _events(http, league, d):
                    if ev["id"] in seen:
                        continue
                    name = ev["status"]["type"].get("name", "")
                    if name in ("STATUS_POSTPONED", "STATUS_CANCELED", "STATUS_ABANDONED"):
                        continue
                    fx = _fixture(league, ev)
                    if fx and fx.kickoff.astimezone(tz).date() == day:
                        seen.add(ev["id"])
                        out.append(fx)
    order = {lg: i for i, lg in enumerate(leagues or LEAGUES)}
    out.sort(key=lambda f: (order.get(f.league, 99), f.kickoff, f.home.name))
    return out


# ---- season leaders: top scorers and top assists ------------------------------------------
@dataclass
class Leader:
    athlete_id: str
    name: str
    team: str
    team_logo: str
    team_color: str
    value: int         # goals in the scorers table, assists in the assists table
    matches: int = 0
    goals: int = 0
    assists: int = 0
    rank: int = 0      # 1, 2, 2, 4: players level on the number share a rank


@dataclass
class LeaderBoard:
    league: str
    league_name: str
    season: str                 # "2026/27"
    scorers: list[Leader]
    assists: list[Leader]


def _season_label(season: dict) -> str:
    import re

    m = re.match(r"(\d{4})-(\d{2})\b", season.get("displayName") or "")
    if m:
        return f"{m.group(1)}/{m.group(2)}"
    return str(season.get("year") or "")


def _leaders(stat: dict, other: str) -> list[Leader]:
    """One ESPN leader list, best first. Level on the number: more of the other stat (assists for
    scorers, goals for assist makers), then fewer games, then name."""
    import re

    out = []
    for entry in stat.get("leaders") or []:
        a = entry.get("athlete") or {}
        t = a.get("team") or {}
        value = int(entry.get("value") or 0)
        if value <= 0 or not a.get("displayName"):
            continue
        nums = {k: int(v) for k, v in re.findall(r"\b([MGA]):\s*(\d+)", entry.get("shortDisplayValue") or "")}
        out.append(Leader(
            athlete_id=str(a.get("id") or ""), name=a["displayName"],
            team=t.get("displayName") or t.get("name") or "",
            team_logo=((t.get("logos") or [{}])[0].get("href") or ""),
            team_color="#" + (t.get("color") or "333333"),
            value=value, matches=nums.get("M", 0), goals=nums.get("G", 0), assists=nums.get("A", 0),
        ))
    out.sort(key=lambda p: (-p.value, -getattr(p, other), p.matches or 999, p.name))
    for i, p in enumerate(out):
        p.rank = out[i - 1].rank if i and out[i - 1].value == p.value else i + 1
    return out


def parse_leaders(league: str, data: dict) -> LeaderBoard:
    stats = {s.get("name"): s for s in data.get("stats") or []}
    return LeaderBoard(
        league=league, league_name=LEAGUES.get(league, (data.get("league") or {}).get("abbreviation") or league),
        season=_season_label(data.get("season") or {}),
        scorers=_leaders(stats.get("goalsLeaders") or {}, "assists"),
        assists=_leaders(stats.get("assistsLeaders") or {}, "goals"),
    )


def league_leaders(league: str, tries: int = 3) -> LeaderBoard | None:
    """This season's top scorers and assist makers, or None if ESPN cannot be read."""
    import time

    with _client() as http:
        for n in range(tries):
            try:
                r = http.get(f"{BASE}/{league}/statistics")
                r.raise_for_status()
                return parse_leaders(league, r.json())
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                log.warning("ESPN leaders %s failed (try %d): %s", league, n + 1, exc)
                if n + 1 < tries:
                    time.sleep(2 * (n + 1))
    return None


# ---- league table -------------------------------------------------------------------------
STANDINGS = "https://site.api.espn.com/apis/v2/sports/soccer"
ZONE_NAMES = {
    "qualifies for round of 16": "Round of 16",
    "knockout phase playoffs - seeded": "Play-offs (seeded)",
    "knockout phase playoffs - unseeded": "Play-offs (unseeded)",
    "conference league qualifying": "Conference League",
    "champions league qualifying": "Champions League qualifying",
}


@dataclass
class TableRow:
    rank: int
    team_id: str
    name: str
    short: str          # "Man City", "Brighton": fits a table row
    logo: str
    played: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    gd: int = 0
    points: int = 0
    zone: str = ""      # "Champions League", "Relegation", ... ("" = mid-table)
    zone_color: str = ""
    move: int | None = None   # places gained (+) or lost (-) since our last table post; None = no earlier post


@dataclass
class Table:
    league: str
    league_name: str
    season: str
    rows: list[TableRow]

    @property
    def matchday(self) -> int:
        """Games most clubs have played (a few may be one ahead or behind)."""
        played = [r.played for r in self.rows]
        return max(set(played), key=lambda n: (played.count(n), n)) if played else 0


def _zone_color(text: str) -> str:
    import re

    text = "#" + (text or "").lstrip("#")
    return text if re.fullmatch(r"#[0-9a-fA-F]{6}", text) else ""


def parse_table(league: str, data: dict) -> Table | None:
    """The single league table of a competition, or None when there is none (cup, groups)."""
    groups = [c for c in data.get("children") or [] if (c.get("standings") or {}).get("entries")]
    if len(groups) != 1:
        return None
    st = groups[0]["standings"]
    rows = []
    for n, e in enumerate(st["entries"], start=1):
        t = e.get("team") or {}
        s = {x.get("name"): x.get("value") or 0 for x in e.get("stats") or []}
        note = e.get("note") or {}
        zone = (note.get("description") or "").strip()
        rows.append(TableRow(
            rank=int(s.get("rank") or n), team_id=str(t.get("id") or ""), name=t.get("displayName") or "",
            short=t.get("shortDisplayName") or t.get("displayName") or "",
            logo=((t.get("logos") or [{}])[0].get("href") or ""),
            played=int(s.get("gamesPlayed", 0)), wins=int(s.get("wins", 0)), draws=int(s.get("ties", 0)),
            losses=int(s.get("losses", 0)), gd=int(s.get("pointDifferential", 0)), points=int(s.get("points", 0)),
            zone=ZONE_NAMES.get(zone.lower(), zone), zone_color=_zone_color(note.get("color", "")),
        ))
    rows.sort(key=lambda r: r.rank)
    # a zone is a block of places: ESPN sometimes marks one stray mid-table club, which is dropped
    marked = [bool(r.zone) for r in rows]
    for i, r in enumerate(rows):
        alone = not (i and marked[i - 1]) and not (i + 1 < len(rows) and marked[i + 1])
        if r.zone and alone and 0 < i < len(rows) - 1:
            r.zone = r.zone_color = ""
    return Table(league=league, league_name=LEAGUES.get(league, data.get("name") or league),
                 season=_season_label({"displayName": st.get("seasonDisplayName") or "", "year": st.get("season")}),
                 rows=rows)


def league_table(league: str, tries: int = 3) -> Table | None:
    """The current table, or None if ESPN cannot be read or the competition has no single table."""
    import time

    with _client() as http:
        for n in range(tries):
            try:
                r = http.get(f"{STANDINGS}/{league}/standings")
                r.raise_for_status()
                return parse_table(league, r.json())
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                log.warning("ESPN table %s failed (try %d): %s", league, n + 1, exc)
                if n + 1 < tries:
                    time.sleep(2 * (n + 1))
    return None
