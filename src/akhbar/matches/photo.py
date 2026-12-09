"""Free-licensed player photos from Wikimedia Commons, via Wikidata.

A photo is used only when the Wikidata person is a footballer AND lists a club that
matches the club in the match, so a namesake is never shown. Returns None otherwise.
"""
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass

import httpx
from rapidfuzz import fuzz

log = logging.getLogger(__name__)

UA = {"User-Agent": "akhbar-bot/0.1 (football Instagram bot; contact via GitHub)"}
WD = "https://www.wikidata.org/w/api.php"
COMMONS = "https://commons.wikimedia.org/w/api.php"
FREE = ("cc0", "cc by", "cc-by", "public domain", "pd")


@dataclass
class Photo:
    data_uri: str
    credit: str  # e.g. "Photo: Corne van Rossum / CC BY-SA 4.0"
    kind: str = "photo"  # "photo" = full picture (Wikimedia), "cutout" = transparent headshot


def _strip(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html or "")).strip()


def _norm_club(name: str) -> str:
    name = name.lower()
    name = re.sub(r"\b(fc|cf|afc|sc|cd|rcd|ud|sd|ca|club|de|f\.c\.|football)\b", " ", name)
    return re.sub(r"[^a-z0-9 ]", "", name).strip()


def clubs_match(a: str, b: str) -> bool:
    a, b = _norm_club(a), _norm_club(b)
    return bool(a and b) and (fuzz.token_set_ratio(a, b) >= 85 or a in b or b in a)


def find(player: str, club: str, width: int = 1080, http: httpx.Client | None = None) -> Photo | None:
    http = http or httpx.Client(headers=UA, timeout=30, follow_redirects=True)
    try:
        hits = http.get(WD, params={"action": "wbsearchentities", "search": player, "language": "en",
                                    "type": "item", "format": "json", "limit": 7}).json().get("search", [])
        ids = [h["id"] for h in hits if re.search(r"football|soccer", (h.get("description") or ""), re.I)]
        if not ids:
            return None
        ents = http.get(WD, params={"action": "wbgetentities", "ids": "|".join(ids), "props": "claims",
                                    "format": "json"}).json()["entities"]
        for qid in ids:
            claims = ents[qid].get("claims", {})
            if "P18" not in claims:
                continue
            team_ids = [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get("P54", [])
                        if c["mainsnak"].get("datavalue")]
            if not team_ids:
                continue
            labels = http.get(WD, params={"action": "wbgetentities", "ids": "|".join(team_ids[-25:]),
                                          "props": "labels", "languages": "en", "format": "json"}).json()["entities"]
            names = [v.get("labels", {}).get("en", {}).get("value", "") for v in labels.values()]
            if not any(clubs_match(n, club) for n in names):
                continue
            filename = claims["P18"][0]["mainsnak"]["datavalue"]["value"]
            info = http.get(COMMONS, params={"action": "query", "titles": f"File:{filename}", "prop": "imageinfo",
                                             "iiprop": "url|extmetadata", "iiurlwidth": width,
                                             "format": "json"}).json()
            ii = next(iter(info["query"]["pages"].values()))["imageinfo"][0]
            md = ii.get("extmetadata", {})
            lic = _strip(md.get("LicenseShortName", {}).get("value", ""))
            if not lic.lower().startswith(FREE):
                continue
            artist = _strip(md.get("Artist", {}).get("value", "")) or "Wikimedia Commons"
            img = http.get(ii.get("thumburl") or ii["url"])
            img.raise_for_status()
            ctype = img.headers.get("content-type", "image/jpeg").split(";")[0]
            uri = f"data:{ctype};base64," + base64.b64encode(img.content).decode()
            return Photo(data_uri=uri, credit=f"Photo: {artist[:60]} / {lic} via Wikimedia Commons")
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        log.warning("photo lookup failed for %s: %s", player, exc)
    return None
