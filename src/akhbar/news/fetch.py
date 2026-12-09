"""Pulls football stories from RSS feeds."""
from __future__ import annotations

import calendar
import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import feedparser
import httpx

from ..config import USER_AGENT

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


@dataclass
class NewsItem:
    title: str
    summary: str
    url: str
    source: str
    published: datetime
    pl_only_feed: bool = False


def clean_text(text: str) -> str:
    text = html.unescape(_TAG_RE.sub(" ", text or ""))
    return _WS_RE.sub(" ", text).strip()


def _published(entry) -> datetime | None:
    for key in ("published_parsed", "updated_parsed"):
        t = entry.get(key)
        if t:
            return datetime.fromtimestamp(calendar.timegm(t), tz=timezone.utc)
    return None


def parse_feed(content: bytes | str, source: str, pl_only: bool = False) -> list[NewsItem]:
    parsed = feedparser.parse(content)
    items = []
    for entry in parsed.entries:
        title = clean_text(entry.get("title", ""))
        url = entry.get("link", "")
        published = _published(entry)
        if not title or not url or published is None:
            continue
        items.append(
            NewsItem(
                title=title,
                summary=clean_text(entry.get("summary", "") or entry.get("description", "")),
                url=url.split("?")[0],
                source=source,
                published=published,
                pl_only_feed=pl_only,
            )
        )
    return items


def fetch_all(feeds: list[dict], timeout: float = 20.0) -> list[NewsItem]:
    """Fetch every configured feed. A failing feed is logged and skipped."""
    items: list[NewsItem] = []
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=timeout, follow_redirects=True) as client:
        for feed in feeds:
            try:
                resp = client.get(feed["url"])
                resp.raise_for_status()
                got = parse_feed(resp.content, feed["name"], bool(feed.get("pl_only")))
                log.info("feed %s: %d items", feed["name"], len(got))
                items.extend(got)
            except Exception as exc:  # one broken feed must not stop the post
                log.warning("feed %s failed: %s", feed["name"], exc)
    return items
