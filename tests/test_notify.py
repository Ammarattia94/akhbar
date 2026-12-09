import httpx
import respx

from akhbar.notify import _caption, send_post

BASE = "https://api.telegram.org/botT"


def imgs(tmp_path, n):
    out = []
    for i in range(n):
        p = tmp_path / f"x-{i}.jpg"
        p.write_bytes(b"\xff\xd8jpeg")
        out.append(p)
    return out


def test_skips_without_secrets(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert send_post(imgs(tmp_path, 1), "news", "cap") is False


@respx.mock
def test_single_photo(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "T")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    route = respx.post(f"{BASE}/sendPhoto").mock(return_value=httpx.Response(200, json={"ok": True}))
    assert send_post(imgs(tmp_path, 1), "news", "hello", "https://instagram.com/p/x", client=httpx.Client())
    body = route.calls[0].request.content
    assert b"hello" in body and b"https://instagram.com/p/x" in body and b'name="chat_id"' in body


@respx.mock
def test_carousel_album(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "T")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    route = respx.post(f"{BASE}/sendMediaGroup").mock(return_value=httpx.Response(200, json={"ok": True}))
    assert send_post(imgs(tmp_path, 4), "fpl", "cap", client=httpx.Client())
    body = route.calls[0].request.content
    assert b"attach://img3" in body


def test_caption_fits_telegram_limit():
    assert len(_caption("fpl", "x" * 5000, "https://instagram.com/p/x")) <= 1024


def _fx(i, home, away, hour):
    from datetime import datetime, timezone
    from akhbar.matches.espn import Fixture, Team
    t = lambda n: Team(id=n, name=n, abbr=n[:3].upper(), score=0, color="", alt_color="", winner=False)
    return Fixture(id=str(i), league="uefa.champions", league_name="Champions League",
                   kickoff=datetime(2026, 12, 9, hour, tzinfo=timezone.utc), home=t(home), away=t(away))


def test_board_shows_done_now_and_remaining():
    from zoneinfo import ZoneInfo
    from akhbar.notify import board_text
    games = [_fx(1, "Arsenal", "Real Madrid", 20), _fx(2, "Dortmund", "Inter", 20), _fx(3, "PSV", "Atletico", 20)]
    text = board_text(games, {"uefa.champions:1"}, "uefa.champions:2", ZoneInfo("Africa/Cairo"), "Dortmund 2-1 Inter")
    assert "2/3 posted" in text
    assert "Posting now (full time): Dortmund 2-1 Inter" in text
    assert "• Arsenal v Real Madrid" in text.split("✅ Done")[1].split("⏳")[0]
    assert "• PSV v Atletico · 22:00" in text


def test_board_morning_plan_and_repost():
    from zoneinfo import ZoneInfo
    from akhbar.notify import board_text
    games = [_fx(1, "Arsenal", "Real Madrid", 20), _fx(2, "Dortmund", "Inter", 20)]
    plan = board_text(games, set(), "", ZoneInfo("Africa/Cairo"))
    assert "Today's plan: 2 matches" in plan and "Remaining" in plan
    rep = board_text(games, {"uefa.champions:1", "uefa.champions:2"}, "uefa.champions:2", ZoneInfo("Africa/Cairo"))
    assert "Posting now (repost)" in rep and "2/2 posted" in rep and "every game today" in rep
