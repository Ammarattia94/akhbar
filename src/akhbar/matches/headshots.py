"""Official player headshots (transparent cut-outs), picked by official player ID, so the
person shown is always the right player: FPL photo code for Premier League players, ESPN
athlete id for everyone else. Returns None when the source has no photo."""
from __future__ import annotations

import base64
import logging

import httpx

from ..config import USER_AGENT
from .photo import Photo

log = logging.getLogger(__name__)

FPL_URLS = (  # this season's photo first (current club kit); last season's only as a fallback
    "https://resources.premierleague.com/premierleague25/photos/players/500x500/{code}.png",
    "https://resources.premierleague.com/premierleague25/photos/players/110x140/{code}.png",
    "https://resources.premierleague.com/premierleague/photos/players/250x250/p{code}.png",
)
ESPN_URL = "https://a.espncdn.com/i/headshots/soccer/players/full/{id}.png"


def _get(url: str, headers: dict | None = None) -> bytes | None:
    try:
        r = httpx.get(url, timeout=30, follow_redirects=True, headers=headers or {})
    except httpx.HTTPError as exc:
        log.warning("headshot %s failed: %s", url, exc)
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) < 2000:
        return None
    return r.content


def _photo(data: bytes, credit: str) -> Photo:
    return Photo(data_uri="data:image/png;base64," + base64.b64encode(data).decode(), credit=credit, kind="cutout")


def fpl(code: int | str | None) -> Photo | None:
    if not code:
        return None
    for url in FPL_URLS:
        data = _get(url.format(code=code), {"User-Agent": USER_AGENT})
        if data:
            return _photo(data, "Photo: Premier League")
    return None


def espn(athlete_id: str | None) -> Photo | None:
    if not athlete_id:
        return None
    data = _get(ESPN_URL.format(id=athlete_id))
    return _photo(data, "Photo: ESPN") if data else None


SPORTSDB = "https://www.thesportsdb.com/api/v1/json/123/searchplayers.php"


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
    for p in players:
        if fuzz.WRatio(name, p.get("strPlayer") or "") < 90 or teamnames.score(club, p.get("strTeam") or "") < 85:
            continue
        for key, kind in (("strCutout", "cutout"), ("strRender", "cutout"), ("strThumb", "photo")):
            url = p.get(key)
            data = _get(url) if url else None
            if data:
                ctype = "image/png" if url.lower().endswith(".png") else "image/jpeg"
                return Photo(data_uri=f"data:{ctype};base64," + base64.b64encode(data).decode(),
                             credit="Photo: TheSportsDB", kind=kind)
    return None
