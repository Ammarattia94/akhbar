"""igstats: the dashboard's growth numbers (the same test file lives in all three bots)."""
import json
from datetime import datetime, timedelta, timezone

from akhbar import igstats

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)      # 14:00 Cairo


class FakeIG:
    """Answers like the Graph API. insights=False: every insights read is refused, as with a token without permission."""
    user = "1"

    def __init__(self, insights=True, limit_after=None, followers=120):
        self.insights, self.limit_after, self.followers, self.calls = insights, limit_after, followers, []

    def _call(self, method, path, **params):
        self.calls.append(path)
        if self.limit_after is not None and len(self.calls) > self.limit_after:
            raise RuntimeError(f"GET {path} -> 403: Application request limit reached")
        if path.endswith("/insights"):
            if not self.insights:
                raise RuntimeError(f"GET {path} -> 400: (#10) Application does not have permission for this action")
            if path == "1/insights":
                return {"data": [{"name": n, "total_value": {"value": v}} for n, v in
                                 (("reach", 900), ("views", 3000), ("accounts_engaged", 80), ("total_interactions", 150))]}
            return {"data": [{"name": n, "values": [{"value": v}]} for n, v in (("reach", 300), ("views", 500), ("saved", 4))]}
        if path == "1":
            return {"followers_count": self.followers, "follows_count": 10, "media_count": 40}
        return {"like_count": 12, "comments_count": 3}


def posts(*ages_days):
    return [{"media_id": str(100 + i), "kind": "quiz", "summary": f"post {i}", "at": (NOW - timedelta(days=d)).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for i, d in enumerate(ages_days)]


def read(tmp_path, name):
    return json.loads((tmp_path / name).read_text(encoding="utf-8"))


def test_followers_and_post_numbers_without_the_insights_permission(tmp_path):
    ig = FakeIG(insights=False)
    line = igstats.collect(ig, posts(0, 1, 2, 3), tmp_path, now=NOW)
    stats, growth = read(tmp_path, "stats.json")["posts"], read(tmp_path, "growth.json")["days"]
    assert stats["100"]["likes"] == 12 and stats["100"]["comments"] == 3 and "reach" not in stats["100"]
    assert growth == [{"date": "2026-12-12", "followers": 120, "follows": 10, "media": 40,
                       "insights_read": "2026-12-12T12:00:00Z", "read": "2026-12-12T12:00:00Z"}]
    # after two refused insights reads it stops asking: 1 account + 1 account insights + 4 posts + 2 post insights
    assert len(ig.calls) == 8 and "no insights permission" in line


def test_insights_when_the_token_may_read_them(tmp_path):
    igstats.collect(FakeIG(), posts(0), tmp_path, now=NOW)
    assert {"likes": 12, "reach": 300, "views": 500, "saved": 4}.items() <= read(tmp_path, "stats.json")["posts"]["100"].items()
    day = read(tmp_path, "growth.json")["days"][0]
    assert day["reach_7d"] == 900 and day["views_7d"] == 3000 and day["accounts_engaged_7d"] == 80


def test_one_row_a_day_older_posts_once_a_day_and_nothing_older_than_two_weeks(tmp_path):
    record = posts(0, 10, 20)
    igstats.collect(FakeIG(), record, tmp_path, now=NOW)
    assert set(read(tmp_path, "stats.json")["posts"]) == {"100", "101"}            # 20 days old: dropped
    ig = FakeIG(followers=125)
    igstats.collect(ig, record, tmp_path, now=NOW + timedelta(hours=3))             # same day: overwritten
    assert [d["followers"] for d in read(tmp_path, "growth.json")["days"]] == [125]
    assert "101" not in ig.calls and "1/insights" not in ig.calls                   # old post and insights: once a day
    igstats.collect(FakeIG(followers=130), record, tmp_path, now=NOW + timedelta(days=1))
    assert [d["followers"] for d in read(tmp_path, "growth.json")["days"]] == [125, 130]
    old_days = [{"date": (NOW - timedelta(days=i)).date().isoformat(), "followers": 1} for i in range(1, 500)]
    (tmp_path / "growth.json").write_text(json.dumps({"days": old_days}), encoding="utf-8")
    igstats.collect(FakeIG(), record, tmp_path, now=NOW)
    days = read(tmp_path, "growth.json")["days"]
    assert len(days) == igstats.GROWTH_DAYS and days[-1]["date"] == "2026-12-12"


def test_a_deleted_post_is_remembered_and_not_asked_for_again(tmp_path):
    class Deleted(FakeIG):
        def _call(self, method, path, **params):
            if path.startswith("101"):
                self.calls.append(path)
                raise RuntimeError(f"GET {path} -> 400: Unsupported get request. Object with ID '{path}' does not exist")
            return super()._call(method, path, **params)
    line = igstats.collect(Deleted(insights=False), posts(0, 1), tmp_path, now=NOW)
    data = read(tmp_path, "stats.json")
    assert set(data["posts"]) == {"100"} and data["gone"] == ["101"] and "0 failed" in line
    ig = Deleted(insights=False)
    igstats.collect(ig, posts(0, 1), tmp_path, now=NOW + timedelta(hours=3))
    assert "101" not in ig.calls and read(tmp_path, "stats.json")["gone"] == ["101"]


def test_it_stops_at_instagrams_limit_and_keeps_the_last_numbers(tmp_path):
    record = posts(0, 1, 2)
    igstats.collect(FakeIG(insights=False), record, tmp_path, now=NOW)
    ig = FakeIG(limit_after=3)
    line = igstats.collect(ig, record, tmp_path, now=NOW + timedelta(hours=3))
    stats = read(tmp_path, "stats.json")["posts"]
    assert set(stats) == {"100", "101", "102"} and "stopped at Instagram's limit" in line
    assert len(ig.calls) == 4                                                       # nothing more after the refusal
