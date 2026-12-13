import httpx
import pytest
import respx

from akhbar.publish.instagram import Instagram, InstagramError

BASE = "https://graph.facebook.com"


import pytest

@pytest.fixture(autouse=True)
def mock_editor(monkeypatch):
    monkeypatch.setattr("agency_gate.approve",lambda channel,caption,sources: caption)

def make(client=None):
    return Instagram("123", "EAAtoken", poll_interval=0, poll_timeout=5, client=client or httpx.Client())


@respx.mock
def test_single_image_flow():
    create = respx.post(f"{BASE}/123/media").mock(return_value=httpx.Response(200, json={"id": "c1"}))
    status = respx.get(f"{BASE}/c1").mock(side_effect=[
        httpx.Response(200, json={"status_code": "IN_PROGRESS"}),
        httpx.Response(200, json={"status_code": "FINISHED"}),
    ])
    publish = respx.post(f"{BASE}/123/media_publish").mock(return_value=httpx.Response(200, json={"id": "m1"}))

    assert make().post_image("https://site/x.jpg", "hello") == "m1"
    body = create.calls[0].request.content.decode()
    assert "image_url=https%3A%2F%2Fsite%2Fx.jpg" in body and "caption=hello" in body
    assert status.call_count == 2
    assert "creation_id=c1" in publish.calls[0].request.content.decode()


@respx.mock
def test_carousel_flow():
    ids = iter(["k1", "k2", "parent"])
    create = respx.post(f"{BASE}/123/media").mock(side_effect=lambda req: httpx.Response(200, json={"id": next(ids)}))
    respx.get(url__regex=rf"{BASE}/(k1|k2|parent)").mock(return_value=httpx.Response(200, json={"status_code": "FINISHED"}))
    respx.post(f"{BASE}/123/media_publish").mock(return_value=httpx.Response(200, json={"id": "m2"}))

    assert make().post_carousel(["https://s/1.jpg", "https://s/2.jpg"], "cap") == "m2"
    assert "is_carousel_item=true" in create.calls[0].request.content.decode()
    parent_body = create.calls[2].request.content.decode()
    assert "media_type=CAROUSEL" in parent_body and "children=k1%2Ck2" in parent_body


@respx.mock
def test_api_error_raises():
    respx.post(f"{BASE}/123/media").mock(
        return_value=httpx.Response(400, json={"error": {"message": "Invalid image URL"}})
    )
    with pytest.raises(InstagramError, match="Invalid image URL"):
        make().post_image("https://bad", "x")


@respx.mock
def test_container_error_status_raises():
    respx.post(f"{BASE}/123/media").mock(return_value=httpx.Response(200, json={"id": "c1"}))
    respx.get(f"{BASE}/c1").mock(return_value=httpx.Response(200, json={"status_code": "ERROR"}))
    with pytest.raises(InstagramError, match="ERROR"):
        make().post_image("https://site/x.jpg", "x")


def test_instagram_login_token_uses_instagram_host():
    assert Instagram("1", "IGAAxyz").base == "https://graph.instagram.com"
    assert Instagram("1", "EAAxyz", api_version="v24.0").base == "https://graph.facebook.com/v24.0"


def test_carousel_size_limits():
    with pytest.raises(InstagramError):
        make().post_carousel(["only-one"], "x")
