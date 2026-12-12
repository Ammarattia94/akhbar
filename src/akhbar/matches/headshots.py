"""Player photos. RULE: never show the wrong player or an old club.

Allowed sources only:
  * Premier League: the official photo by FPL photo code, from the newest season folder
    (found automatically each season: premierleague25, premierleague26, ...).
  * ESPN headshot, by the same ESPN athlete id the match stats come from.
  * TheSportsDB, only when the name AND the player's current club both match.
Every photo must also be dated this season (since 1 July): an older file may show a
former club's kit, so it is refused, and the next source is tried.
No source passes -> None, and the card shows the club crest instead of a photo.
Wikimedia is not used for players: its photos are often years old (former clubs)."""
from __future__ import annotations

import base64
import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from ..config import USER_AGENT
from .photo import Photo

log = logging.getLogger(__name__)

FPL_URL = "https://resources.premierleague.com/premierleague{yy}/photos/players/{size}/{code}.png"


def season_start(now: datetime | None = None) -> datetime:
    """1 July of the current season (summer transfers are done by the first photos)."""
    now = now or datetime.now(timezone.utc)
    year = now.year if now.month >= 7 else now.year - 1
    return datetime(year, 7, 1, tzinfo=timezone.utc)


def fpl_urls(code, now: datetime | None = None) -> list[str]:
    """Newest season folder first, so a new season's photos are used as soon as they exist."""
    now = now or datetime.now(timezone.utc)
    yy = now.year % 100
    return [FPL_URL.format(yy=y, size=size, code=code) for y in (yy + 1, yy, yy - 1, yy - 2)
            for size in ("500x500", "110x140")]
ESPN_URL = "https://a.espncdn.com/i/headshots/soccer/players/full/{id}.png"


def _photo_date(r: httpx.Response) -> datetime | None:
    try:
        return parsedate_to_datetime(r.headers["last-modified"])
    except (KeyError, TypeError, ValueError):
        return None


def _fetch(url: str, headers: dict | None = None) -> tuple[bytes, datetime | None] | None:
    try:
        r = httpx.get(url, timeout=30, follow_redirects=True, headers=headers or {})
    except httpx.HTTPError as exc:
        log.warning("headshot %s failed: %s", url, exc)
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) < 2000:
        return None
    return r.content, _photo_date(r)


def _this_season(when: datetime | None) -> bool:
    return when is not None and when >= season_start()


def _get(url: str, headers: dict | None = None) -> bytes | None:
    """The image, only if it exists and was put up this season (older files can show an old club)."""
    got = _fetch(url, headers)
    if not got:
        return None
    data, when = got
    if not _this_season(when):
        log.info("headshot %s refused: dated %s, before this season", url, when.date() if when else "unknown")
        return None
    return data


def _kit_ok(url: str, data: bytes, when: datetime | None, club: str) -> bool:
    """Claude looks at the shirt: current club -> yes, other club -> no. If Claude cannot
    tell or is unavailable, only a photo put up this season is used."""
    from ..config import load_config
    from ..writer import check_kit

    ext = "png" if url.lower().split("?")[0].endswith(".png") else "jpg"
    verdict = check_kit(data, ext, club, load_config()) if club else ""
    if verdict == "yes":
        return True
    if verdict == "no":
        log.warning("headshot %s refused: shirt is not %s", url, club)
        return False
    if _this_season(when):
        return True
    log.info("headshot %s refused: kit not confirmed and dated %s", url, when.date() if when else "unknown")
    return False


def _photo(data: bytes, credit: str) -> Photo:
    return Photo(data_uri="data:image/png;base64," + base64.b64encode(data).decode(), credit=credit, kind="cutout")


def fpl(code: int | str | None) -> Photo | None:
    if not code:
        return None
    for url in fpl_urls(code):
        data = _get(url, {"User-Agent": USER_AGENT})
        if data:
            return _photo(data, "Photo: Premier League")
    return None


def fpl_code_for(name: str, club: str) -> int:
    """The FPL photo code of a player at a Premier League club, found by club + name; 0 when the club is not in
    the Premier League or no FPL player at that club has that name."""
    from rapidfuzz import fuzz

    from . import fpl_mvp

    if not name or not club:
        return 0
    try:
        boot, _ = fpl_mvp.load()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("FPL not reachable for photos: %s", exc)
        return 0
    teams = [t for t in boot.get("teams", []) if fpl_mvp._team_score(club, t) >= 80]
    if not teams:
        return 0
    team = max(teams, key=lambda t: fpl_mvp._team_score(club, t))
    want, best, best_score = _plain(name), 0, 0.0
    surname = want.split()[-1] if want.split() else ""
    for el in boot.get("elements", []):
        if el.get("team") != team["id"]:
            continue
        full, web = _plain(f"{el['first_name']} {el['second_name']}"), _plain(el.get("web_name", ""))
        score = max(fuzz.token_set_ratio(want, full), 100.0 if web and web == want else 0.0,
                    95.0 if surname and _plain(el["second_name"]).split()[-1:] == [surname] else 0.0)
        if score > best_score:
            best, best_score = int(el.get("code") or 0), score
    return best if best_score >= 90 else 0


def player(name: str, club: str, league: str = "", athlete_id: str | None = None, fpl_code: int = 0) -> Photo | None:
    """THE photo of a player, for every kind of post.
      * Premier League match: only the official Premier League photo (FPL). None -> the club crest.
      * Other competitions: a player of a Premier League club (e.g. Newcastle in the Champions League) gets the
        FPL photo first too; then ESPN, TheSportsDB and the club's own site, as before.
    On 12 Dec 2026 a Newcastle scorer got the club site's generic share picture instead of his photo."""
    from . import clubsite

    code = fpl_code or fpl_code_for(name, club)
    pic = fpl(code) if code else None
    if pic or league == "eng.1":
        return pic
    return espn(athlete_id, club) or sportsdb(name, club) or clubsite.photo(name, club)


def espn(athlete_id: str | None, club: str = "") -> Photo | None:
    if not athlete_id:
        return None
    url = ESPN_URL.format(id=athlete_id)
    got = _fetch(url)
    if not got or not _kit_ok(url, got[0], got[1], club):
        return None
    return _photo(got[0], "Photo: ESPN")


SPORTSDB = "https://www.thesportsdb.com/api/v1/json/123/searchplayers.php"


def _plain(text: str) -> str:
    """Lower case without accents: "Álex" -> "alex"."""
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).lower().strip()


_team_names: dict[str, list[str]] = {}


def _tsdb(endpoint: str, params: dict) -> dict:
    """TheSportsDB JSON. The free plan answers 429 when asked too fast: wait and retry
    (up to ~1.5 minutes) instead of giving up on the photo."""
    import time

    url = SPORTSDB.replace("searchplayers.php", endpoint)
    for wait in (0, 5, 15, 30, 45):
        time.sleep(wait)
        try:
            r = httpx.get(url, params=params, timeout=30, follow_redirects=True)
        except httpx.HTTPError as exc:
            log.warning("TheSportsDB %s failed: %s", endpoint, exc)
            continue
        if r.status_code == 429:
            log.info("TheSportsDB busy (429); retrying")
            continue
        try:
            return r.json() or {}
        except ValueError:
            return {}
    log.warning("TheSportsDB %s gave up after retries", endpoint)
    return {}


def _names_of_team(team_id: str) -> list[str]:
    """TheSportsDB's names for a club: main name, alternates ("Athletic Club, Athletic Bilbao") and short name."""
    if not team_id:
        return []
    if team_id not in _team_names:
        t = (_tsdb("lookupteam.php", {"id": team_id}).get("teams") or [{}])[0]
        names = [t.get("strTeam") or ""] + [n.strip() for n in (t.get("strTeamAlternate") or "").split(",")]
        _team_names[team_id] = [n for n in names if n]
    return _team_names[team_id]


def club_matches(club: str, player: dict) -> bool:
    """Is the player's CURRENT club on TheSportsDB the same club (by any of its names)?"""
    from . import teamnames

    if teamnames.score(club, player.get("strTeam") or "") >= 85:
        return True
    return any(teamnames.score(club, n) >= 85 for n in _names_of_team(player.get("idTeam") or ""))


def sportsdb(name: str, club: str) -> Photo | None:
    """TheSportsDB cut-out, used only when both the player's name and current club match."""
    from rapidfuzz import fuzz

    from . import teamnames

    if not name or not club:
        return None
    players = _tsdb("searchplayers.php", {"p": name}).get("player") or []
    at_club = [p for p in players if club_matches(club, p)]
    surname = _plain(name).split()[-1] if name.split() else ""
    same_surname = [p for p in at_club if _plain(p.get("strPlayer") or "").split()[-1:] == [surname]]
    for p in at_club:
        full = fuzz.WRatio(_plain(name), _plain(p.get("strPlayer") or "")) >= 90
        # "Alejandro Grimaldo" vs "Álex Grimaldo": same surname at the same current club, and the only one there
        short = len(same_surname) == 1 and p is same_surname[0] and len(surname) >= 3
        if not (full or short):
            continue
        for key, kind in (("strCutout", "cutout"), ("strRender", "cutout"), ("strThumb", "photo")):
            url = p.get(key)
            got = _fetch(url) if url else None
            data = got[0] if got and _kit_ok(url, got[0], got[1], club) else None
            if data:
                ctype = "image/png" if url.lower().endswith(".png") else "image/jpeg"
                return Photo(data_uri=f"data:{ctype};base64," + base64.b64encode(data).decode(),
                             credit="Photo: TheSportsDB", kind=kind)
    return None
