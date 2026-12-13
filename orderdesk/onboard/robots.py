"""Polite HTTP client respecting robots.txt and rate limits (never bypasses blocks)."""

from __future__ import annotations

import time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

USER_AGENT = "AIOrderDeskDemoBot/0.1 (+public-catalog-demo)"


class RobotsBlockedError(RuntimeError):
    """Raised when robots.txt disallows access or a site blocks automated reads."""


class PoliteHttpClient:
    """Rate-limited HTTP client (~1 req/sec default) that checks robots.txt before every URL."""

    def __init__(self, delay_seconds: float = 1.0, timeout: float = 15.0, transport: httpx.BaseTransport | None = None) -> None:
        self.delay_seconds = max(0.0, delay_seconds)
        self._last_request_by_host: dict[str, float] = {}
        self._robots_cache: dict[str, RobotFileParser | None] = {}
        self._client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/html,application/xml;q=0.9,*/*;q=0.8"},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "PoliteHttpClient":
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def _throttle(self, host: str) -> None:
        if self.delay_seconds <= 0:
            return
        last = self._last_request_by_host.get(host, 0.0)
        wait = self.delay_seconds - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        self._last_request_by_host[host] = time.monotonic()

    def _get_robots(self, base_url: str) -> RobotFileParser | None:
        parsed = urlparse(base_url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin in self._robots_cache:
            return self._robots_cache[origin]
        rp = RobotFileParser()
        robots_url = f"{origin}/robots.txt"
        try:
            self._throttle(parsed.netloc)
            resp = self._client.get(robots_url)
            if resp.status_code == 200:
                rp.parse(resp.text.splitlines())
                self._robots_cache[origin] = rp
                return rp
        except Exception:
            pass
        self._robots_cache[origin] = None
        return None

    def can_fetch(self, url: str) -> bool:
        rp = self._get_robots(url)
        if rp is None:
            return True
        return rp.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> httpx.Response:
        if not self.can_fetch(url):
            raise RobotsBlockedError(f"Blocked by robots.txt: {url}")
        host = urlparse(url).netloc
        self._throttle(host)
        resp = self._client.get(url)
        if resp.status_code in (401, 403, 429):
            raise RobotsBlockedError(f"HTTP {resp.status_code} at {url} — refusing to bypass; use CSV fallback.")
        return resp

    def discover_logo_url(self, base_url: str) -> str | None:
        """Best-effort extract og:image or favicon from homepage."""
        try:
            resp = self.get(base_url)
            if resp.status_code != 200 or "html" not in resp.headers.get("content-type", "").lower():
                return None
            soup = BeautifulSoup(resp.text, "html.parser")
            og = soup.find("meta", attrs={"property": "og:image"})
            if og and og.get("content"):
                return urljoin(base_url, str(og["content"]).strip())
            icon = soup.find("link", rel=lambda v: v and "icon" in str(v).lower())
            if icon and icon.get("href"):
                return urljoin(base_url, str(icon["href"]).strip())
        except Exception:
            return None
        return None
