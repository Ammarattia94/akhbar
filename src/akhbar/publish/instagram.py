"""Publishes to an Instagram Business/Creator account through the official Graph API.

Flow: create a media container from a public JPEG URL -> wait until Instagram has fetched
and processed it (status_code FINISHED) -> publish. Carousels create one container per
image (is_carousel_item), then a CAROUSEL container that lists them.

Works with both token types:
  * Facebook Login tokens (Page linked to the IG account)  -> graph.facebook.com
  * Instagram Login tokens (start with "IG")                -> graph.instagram.com
"""
from __future__ import annotations

import logging
import time

import httpx

log = logging.getLogger(__name__)


class InstagramError(RuntimeError):
    pass


class Instagram:
    def __init__(
        self,
        ig_user_id: str,
        access_token: str,
        api_version: str = "",
        host: str = "",
        poll_interval: float = 5.0,
        poll_timeout: float = 300.0,
        client: httpx.Client | None = None,
    ):
        host = host or ("graph.instagram.com" if access_token.startswith("IG") else "graph.facebook.com")
        version = f"/{api_version.strip('/')}" if api_version else ""
        self.base = f"https://{host}{version}"
        self.user = ig_user_id
        self.token = access_token
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.http = client or httpx.Client(timeout=60.0)

    # ---- low level ------------------------------------------------------------------------
    def _call(self, method: str, path: str, **params) -> dict:
        params["access_token"] = self.token
        if method == "GET":
            resp = self.http.get(f"{self.base}/{path}", params=params)
        else:
            resp = self.http.post(f"{self.base}/{path}", data=params)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code >= 400 or "error" in body:
            err = body.get("error", {})
            raise InstagramError(f"{method} {path} -> {resp.status_code}: {err.get('message') or resp.text[:300]}")
        return body

    def _create(self, **params) -> str:
        return self._call("POST", f"{self.user}/media", **params)["id"]

    def wait_ready(self, container_id: str) -> None:
        deadline = time.monotonic() + self.poll_timeout
        while True:
            status = self._call("GET", container_id, fields="status_code,status").get("status_code")
            if status in ("FINISHED", "PUBLISHED"):
                return
            if status in ("ERROR", "EXPIRED"):
                raise InstagramError(f"container {container_id} status {status}")
            if time.monotonic() > deadline:
                raise InstagramError(f"container {container_id} not ready after {self.poll_timeout}s ({status})")
            time.sleep(self.poll_interval)

    def _publish(self, container_id: str) -> str:
        return self._call("POST", f"{self.user}/media_publish", creation_id=container_id)["id"]

    # ---- public ---------------------------------------------------------------------------
    def post_image(self, image_url: str, caption: str) -> str:
        import agency_gate
        caption = agency_gate.approve("pitchpulse", caption, [image_url])
        cid = self._create(image_url=image_url, caption=caption)
        self.wait_ready(cid)
        media_id = self._publish(cid)
        log.info("published image %s", media_id)
        return media_id

    def post_carousel(self, image_urls: list[str], caption: str) -> str:
        if not 2 <= len(image_urls) <= 10:
            raise InstagramError(f"carousel needs 2-10 images, got {len(image_urls)}")
        import agency_gate
        caption = agency_gate.approve("pitchpulse", caption, image_urls)
        children = [self._create(image_url=u, is_carousel_item="true") for u in image_urls]
        for c in children:
            self.wait_ready(c)
        parent = self._create(media_type="CAROUSEL", children=",".join(children), caption=caption)
        self.wait_ready(parent)
        media_id = self._publish(parent)
        log.info("published carousel %s", media_id)
        return media_id

    def post_story(self, image_url: str) -> str:
        import agency_gate
        agency_gate.approve("story", "", [image_url])
        cid = self._create(image_url=image_url, media_type="STORIES")
        self.wait_ready(cid)
        media_id = self._publish(cid)
        log.info("published story %s", media_id)
        return media_id

    def permalink(self, media_id: str) -> str:
        try:
            return self._call("GET", media_id, fields="permalink").get("permalink", "")
        except InstagramError:
            return ""

    def check(self) -> dict:
        """Confirms the token works for this account. Raises InstagramError if not."""
        return self._call("GET", self.user, fields="id,username")
