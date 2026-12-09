"""Picks the single best new Premier League story to post."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from rapidfuzz import fuzz

from .fetch import NewsItem


@dataclass
class Story:
    items: list[NewsItem] = field(default_factory=list)

    @property
    def primary(self) -> NewsItem:
        # The item with the longest summary gives the writer the most facts.
        return max(self.items, key=lambda i: len(i.summary))

    @property
    def sources(self) -> list[str]:
        seen: list[str] = []
        for i in self.items:
            if i.source not in seen:
                seen.append(i.source)
        return seen

    @property
    def newest(self) -> datetime:
        return max(i.published for i in self.items)


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", title.lower())


def same_story(a: str, b: str, threshold: int) -> bool:
    return fuzz.token_set_ratio(_norm(a), _norm(b)) >= threshold


def is_relevant(item: NewsItem, keywords: list[str], blocklist: list[str]) -> bool:
    title_l = item.title.lower()
    if any(word.lower() in title_l for word in blocklist):
        return False
    if item.pl_only_feed:
        return True
    text = f"{item.title} {item.summary}".lower()
    return any(k.lower() in text for k in keywords)


def already_posted(item: NewsItem, posted: list[dict], threshold: int) -> bool:
    for p in posted:
        if p.get("url") == item.url or same_story(item.title, p.get("title", ""), threshold):
            return True
    return False


def cluster(items: list[NewsItem], threshold: int) -> list[Story]:
    stories: list[Story] = []
    for item in sorted(items, key=lambda i: i.published, reverse=True):
        for story in stories:
            if any(same_story(item.title, other.title, threshold) for other in story.items):
                story.items.append(item)
                break
        else:
            stories.append(Story(items=[item]))
    return stories


def pick_story(
    items: list[NewsItem],
    posted: list[dict],
    news_cfg: dict,
    now: datetime,
) -> Story | None:
    threshold = int(news_cfg.get("dedupe_threshold", 85))
    cutoff = now - timedelta(hours=float(news_cfg.get("max_age_hours", 12)))
    fresh = [
        i
        for i in items
        if i.published >= cutoff
        and is_relevant(i, news_cfg.get("pl_keywords", []), news_cfg.get("blocklist", []))
        and not already_posted(i, posted, threshold)
    ]
    if not fresh:
        return None
    stories = cluster(fresh, threshold)
    # Most widely reported first, then newest. Needs some summary text to write from.
    stories = [s for s in stories if len(s.primary.summary) >= 40]
    if not stories:
        return None
    stories.sort(key=lambda s: (len(s.sources), s.newest), reverse=True)
    return stories[0]
