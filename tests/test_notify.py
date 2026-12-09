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
