"""Last photo source: the player's photo from his CLUB'S OWN website (men's first-team squad page).

Rule (agreed with the owner): when the Premier League, ESPN and TheSportsDB have no verified photo,
always try the club website before falling back to the crest.

How it works:
  1. The club's site comes from config `club_sites` (exact squad page, best) or TheSportsDB's strWebsite.
  2. robots.txt is respected: a page the site disallows is never read.
  3. From the home page, links that look like the squad page (squad, effectif, plantilla, kader, rosa,
     first team, players...) are followed, one level deeper too, until a page names the player.
  4. Images next to the player's name, and the images of his own player page, are candidates; those whose
     file name has his name come first.
  5. The usual kit check runs (Claude looks at the shirt; otherwise only a photo put up this season).
"""
from __future__ import annotations

import base64
import logging
import re
from html import unescape
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .photo import Photo

log = logging.getLogger(__name__)

UA = {"User-Agent": "Mozilla/5.0 (compatible; PitchPulseBot/1.0)"}
SQUAD_WORDS = ("squad", "effectif", "plantilla", "kader", "rosa", "first-team", "firstteam", "primer-equipo",
               "equipe-pro", "equipe-premiere", "players", "jugadores", "spieler", "giocatori", "team/men",
               "men", "elenco", "plantel", "selectie", "/team", "joueurs", "profis")
MAX_PAGES = 14

_robots: dict[str, RobotFileParser | None] = {}


def _allowed(url: str) -> bool:
    p = urlparse(url)
    root = f"{p.scheme}://{p.netloc}"
    if root not in _robots:
        rp = RobotFileParser()
        try:
            r = httpx.get(root + "/robots.txt", headers=UA, timeout=20, follow_redirects=True)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except httpx.HTTPError:
            rp.parse([])
        _robots[root] = rp
    return _robots[root].can_fetch(UA["User-Agent"], url)


def _html(url: str) -> str:
    if not _allowed(url):
        log.info("club site: robots.txt disallows %s", url)
        return ""
    try:
        r = httpx.get(url, headers=UA, timeout=25, follow_redirects=True)
    except httpx.HTTPError:
        return ""
    return r.text if r.status_code == 200 and "html" in r.headers.get("content-type", "") else ""


def _plain(text: str) -> str:
    from .headshots import _plain as p

    return p(text)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", _plain(text)).strip("-")


def _links(html: str, base: str) -> list[tuple[str, str]]:
    out = []
    for m in re.finditer(r'<a\b[^>]*href="([^"#]+)"[^>]*>(.*?)</a>', html, re.S | re.I):
        out.append((urljoin(base, unescape(m.group(1))), re.sub(r"<[^>]+>", " ", m.group(2))))
    return out


def _imgs(chunk: str, base: str) -> list[str]:
    urls = []
    for m in re.finditer(r'(?:src|data-src|srcset|content)="([^"]+\.(?:png|jpe?g|webp)[^" ,]*)', chunk, re.I):
        urls.append(urljoin(base, unescape(m.group(1).split(" ")[0])))
    return urls


def site_for(club: str, cfg: dict) -> str:
    from . import teamnames
    from .headshots import _tsdb

    for name, url in (cfg.get("club_sites") or {}).items():
        if teamnames.score(club, name) >= 85:
            return url
    for t in _tsdb("searchteams.php", {"t": club}).get("teams") or []:
        if t.get("strSport") == "Soccer" and t.get("strWebsite"):
            site = t["strWebsite"]
            return site if site.startswith("http") else "https://" + site
    return ""


def _names_player(html: str, name: str) -> bool:
    surname = _plain(name).split()[-1]
    return surname in _plain(re.sub(r"<[^>]+>", " ", html))


def candidates(html: str, page: str, name: str) -> tuple[list[str], list[str]]:
    """(image urls near the player's name, links to his own page)."""
    parts = _plain(name).split()
    surname, slug = parts[-1], _slug(name)
    imgs, pages = [], []
    low = _plain(html)
    for m in re.finditer(re.escape(surname), low):
        imgs += _imgs(html[max(0, m.start() - 3000): m.end() + 1500], page)
    for href, text in _links(html, page):
        h = _plain(href)
        if slug in h or (surname in h and surname in _plain(text)):
            pages.append(href)
    named = [u for u in imgs if any(p in _plain(u) for p in parts if len(p) >= 3)]
    rest = [u for u in imgs if u not in named]
    return list(dict.fromkeys(named + rest)), list(dict.fromkeys(pages))


def _find_squad_page(site: str, name: str) -> str:
    seen, queue = set(), [site]
    host = urlparse(site).netloc.removeprefix("www.")
    while queue and len(seen) < MAX_PAGES:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        html = _html(url)
        if not html:
            continue
        if url != site and _names_player(html, name):
            return url
        for href, text in _links(html, url):
            if urlparse(href).netloc.removeprefix("www.") != host:
                continue
            key = _plain(href + " " + text)
            if any(w in key for w in SQUAD_WORDS) and "women" not in key and "feminin" not in key \
                    and "academy" not in key and href not in seen:
                queue.append(href)
    return ""


def photo(name: str, club: str, cfg: dict | None = None) -> Photo | None:
    from ..config import load_config
    from .headshots import _fetch, _kit_ok

    cfg = cfg if cfg is not None else load_config()
    if not name or not club:
        return None
    site = site_for(club, cfg)
    if not site:
        log.info("club site: no website known for %s", club)
        return None
    page = site if _names_player(_html(site), name) else _find_squad_page(site, name)
    if not page:
        log.info("club site: %s not found on %s", name, site)
        return None
    imgs, players = candidates(_html(page), page, name)
    for p in players[:2]:
        more, _ = candidates(_html(p), p, name)
        imgs = more + [u for u in imgs if u not in more]
    got_all = []
    for url in imgs[:12]:
        if not _allowed(url):
            continue
        got = _fetch(url, UA)
        if got and len(got[0]) >= 15000:  # skip icons and thumbnails
            got_all.append((url, got))
    # only images whose file name has the player's name: an unnamed image on his page is often the club's generic
    # share picture (12 Dec 2026: Newcastle's "nufc-prem-4" banner went out instead of a scorer's photo)
    named = [g for g in got_all if any(p in _plain(g[0]) for p in _plain(name).split() if len(p) >= 3)]
    for url, got in sorted(named, key=lambda g: -len(g[1][0])):  # biggest (poster-sized) first
        if _kit_ok(url, got[0], got[1], club):
            ext = "png" if ".png" in url.lower() else "jpeg"
            log.info("club site photo for %s: %s", name, url)
            return Photo(data_uri=f"data:image/{ext};base64," + base64.b64encode(got[0]).decode(),
                         credit="", kind="cutout" if ext == "png" else "photo")
    log.info("club site: no usable photo of %s on %s", name, page)
    return None
