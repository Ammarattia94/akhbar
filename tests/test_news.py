from datetime import timedelta

from akhbar.news.fetch import NewsItem, parse_feed
from akhbar.news.select import pick_story
from conftest import NOW

CFG = {
    "max_age_hours": 12,
    "dedupe_threshold": 85,
    "pl_keywords": ["Arsenal", "Chelsea", "Premier League"],
    "blocklist": ["live:", "quiz"],
}

SUMMARY = "A long enough summary sentence describing what happened in the story today."


def item(title, source, hours_ago=1, pl_only=False, url=None, summary=SUMMARY):
    return NewsItem(title=title, summary=summary, url=url or f"https://x/{source}/{abs(hash(title))}",
                    source=source, published=NOW - timedelta(hours=hours_ago), pl_only_feed=pl_only)


def test_parse_feed():
    rss = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
    <item><title><![CDATA[Arsenal sign striker]]></title><link>https://ex.com/a?at_medium=rss</link>
    <description><![CDATA[<p>Arsenal &amp; friends.</p>]]></description>
    <pubDate>Wed, 09 Dec 2026 10:00:00 GMT</pubDate></item>
    <item><title>No date</title><link>https://ex.com/b</link></item>
    </channel></rss>"""
    items = parse_feed(rss, "Test", pl_only=True)
    assert len(items) == 1
    assert items[0].url == "https://ex.com/a"
    assert items[0].summary == "Arsenal & friends."
    assert items[0].pl_only_feed


def test_filters_irrelevant_old_and_blocked():
    items = [
        item("Barcelona win in Spain", "ESPN"),                      # not PL
        item("Arsenal beat Spurs", "ESPN", hours_ago=30),             # too old
        item("Live: Chelsea v Arsenal", "BBC", pl_only=True),          # live blog
    ]
    assert pick_story(items, [], CFG, NOW) is None


def test_prefers_story_reported_by_more_sources():
    items = [
        item("Chelsea appoint new head coach", "BBC", hours_ago=3, pl_only=True),
        item("Chelsea appoint new head coach in shock move", "Sky", hours_ago=2),
        item("Arsenal midfielder ruled out", "BBC", hours_ago=0.5, pl_only=True),
    ]
    story = pick_story(items, [], CFG, NOW)
    assert story.sources == ["Sky", "BBC"]
    assert "Chelsea" in story.primary.title


def test_skips_already_posted():
    items = [item("Chelsea appoint new head coach", "BBC", pl_only=True, url="https://bbc/1")]
    posted = [{"url": "https://other", "title": "Chelsea appoint new head coach"}]
    assert pick_story(items, posted, CFG, NOW) is None
    posted = [{"url": "https://bbc/1", "title": "something else"}]
    assert pick_story(items, posted, CFG, NOW) is None


def test_needs_summary_text():
    items = [item("Arsenal news", "BBC", pl_only=True, summary="Short.")]
    assert pick_story(items, [], CFG, NOW) is None
