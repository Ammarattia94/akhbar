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


def _get(url: str, headers: dict | None = None) -> bytes | None:
    """The image, only if it exists and was put up this season (older files can show an old club)."""
    try:
        r = httpx.get(url, timeout=30, follow_redirects=True, headers=headers or {})
    except httpx.HTTPError as exc:
        log.warning("headshot %s failed: %s", url, exc)
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) < 2000:
        return None
    when = _photo_date(r)
    if when is None or when < season_start():
        log.info("headshot %s refused: dated %s, before this season", url, when.date() if when else "unknown")
        return None
    return r.content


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


def espn(athlete_id: str | None) -> Photo | None:
    if not athlete_id:
        return None
    data = _get(ESPN_URL.format(id=athlete_id))
    return _photo(data, "Photo: ESPN") if data else None


SPORTSDB = "https://www.thesportsdb.com/api/v1/json/123/searchplayers.php"


def _plain(text: str) -> str:
    """Lower case without accents: "Álex" -> "alex"."""
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).lower().strip()


def sportsdb(name: str, club: str) -> Photo | None:
    """TheSportsDB cut-out, used only when both the player's name and current club match."""
    from rapidfuzz import fuzz

    from . import teamnames

    if not name or not club:
        return None
    try:
        r = httpx.get(SPORTSDB, params={"p": name}, timeout=30, follow_redirects=True)
        players = (r.json() or {}).get("player") or []
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("TheSportsDB lookup for %s failed: %s", name, exc)
        return None
    at_club = [p for p in players if teamnames.score(club, p.get("strTeam") or "") >= 85]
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
            data = _get(url) if url else None
            if data:
                ctype = "image/png" if url.lower().endswith(".png") else "image/jpeg"
                return Photo(data_uri=f"data:{ctype};base64," + base64.b64encode(data).decode(),
                             credit="Photo: TheSportsDB", kind=kind)
    return None
