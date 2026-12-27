"""Thread-safe HTTP client that transparently solves Tencent EdgeOne JS challenges."""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
DEFAULT_REFERER = "https://www.720yun.com/"


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    tmp_path = path.parent / tmp_name
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def is_eo_challenge(body: bytes, content_type: str = "") -> bool:
    if len(body) > 16384:
        return False
    ct_lower = (content_type or "").lower()
    if "html" in ct_lower and b"EO_Bot_Ssid=" in body:
        return True
    if b"<script>function a(a)" in body and b"EO_Bot_Ssid=" in body:
        return True
    return False


def solve_eo_challenge(html_bytes: bytes) -> Optional[str]:
    text = html_bytes.decode("utf-8", errors="replace")
    nums = [int(x) for x in re.findall(r"[A-Za-z0-9_]+:(\d{6,})", text)]
    m_ssid = re.search(r"EO_Bot_Ssid=.*?\(t,(\d+)\)", text)
    if not m_ssid:
        m_ssid = re.search(r"EO_Bot_Ssid[\"']?\s*[\+=]+\s*[\"']?(\d{6,})", text)
    if not nums or not m_ssid:
        return None
    return f"__tst_status={sum(nums)}#; EO_Bot_Ssid={m_ssid.group(1)}"


def validate_content(data: bytes, content_type: str, expected_kind: Optional[str]) -> bool:
    if not data:
        return False
    if is_eo_challenge(data, content_type):
        return False
    if not expected_kind:
        return True
    kind = expected_kind.lower().lstrip(".")
    if kind in ("jpg", "jpeg", "png", "gif", "webp"):
        return (
            data.startswith(b"\xff\xd8")
            or data.startswith(b"\x89PNG\r\n\x1a\n")
            or data.startswith(b"GIF87a")
            or data.startswith(b"GIF89a")
            or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        )
    if kind == "mp3":
        return len(data) > 256 and not is_eo_challenge(data[:2048], content_type)
    if kind in ("js", "css", "xml", "json", "html"):
        head = data[:2048]
        if b"EO_Bot_Ssid=" in head and b"<script>function a(a)" in head:
            return False
        return True
    return True


def guess_kind_from_path(path_or_url: str) -> Optional[str]:
    clean = urllib.parse.urlparse(path_or_url).path
    ext = Path(clean).suffix.lower().lstrip(".")
    if ext in ("jpg", "jpeg", "png", "gif", "webp", "mp3", "js", "css", "xml", "json"):
        return ext
    return None


class EdgeOneClient:
    """Per-host locked cookie-caching HTTP fetcher for *.720static.com."""

    def __init__(self, user_agent: str = DEFAULT_UA, referer: str = DEFAULT_REFERER, timeout: int = 25) -> None:
        self.user_agent = user_agent
        self.referer = referer
        self.timeout = timeout
        self._meta_lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._cookies: dict[str, str] = {}
        self._cookie_versions: dict[str, int] = {}

    def _get_host_lock(self, host: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._host_locks.get(host)
            if lock is None:
                lock = threading.Lock()
                self._host_locks[host] = lock
            return lock

    def _raw_get(self, url: str, cookie: Optional[str]) -> tuple[bytes, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Referer": self.referer,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        if cookie:
            headers["Cookie"] = cookie
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return resp.read(), resp.headers.get("Content-Type", "application/octet-stream")

    def _refresh_cookie(self, host: str, challenge_body: bytes, seen_version: int) -> Optional[str]:
        lock = self._get_host_lock(host)
        with lock:
            cur_ver = self._cookie_versions.get(host, 0)
            if cur_ver > seen_version and host in self._cookies:
                return self._cookies[host]
            cookie = solve_eo_challenge(challenge_body)
            if not cookie:
                return None
            time.sleep(1.3)
            self._cookies[host] = cookie
            self._cookie_versions[host] = cur_ver + 1
            return cookie

    def fetch(self, url: str, expected_kind: Optional[str] = None, max_retries: int = 4) -> tuple[bytes, str]:
        if expected_kind is None:
            expected_kind = guess_kind_from_path(url)
        host = urllib.parse.urlparse(url).netloc
        last_err: Optional[Exception] = None

        for attempt in range(max_retries):
            with self._meta_lock:
                cookie = self._cookies.get(host)
                version = self._cookie_versions.get(host, 0)
            try:
                body, ct = self._raw_get(url, cookie)
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code in (404, 403, 410):
                    raise
                if e.code in (429, 500, 502, 503, 504, 567) and attempt + 1 < max_retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise
            except Exception as e:
                last_err = e
                if attempt + 1 < max_retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise

            if is_eo_challenge(body, ct):
                new_cookie = self._refresh_cookie(host, body, version)
                if not new_cookie and attempt + 1 < max_retries:
                    time.sleep(1.0)
                    continue
                if not new_cookie:
                    raise RuntimeError(f"Unable to solve EdgeOne challenge for {url}")
                continue

            if not validate_content(body, ct, expected_kind):
                last_err = RuntimeError(f"Validation failed for {url} (kind={expected_kind}, ct={ct}, len={len(body)})")
                if attempt + 1 < max_retries:
                    time.sleep(0.6 * (attempt + 1))
                    continue
                raise last_err

            return body, ct

        if last_err:
            raise last_err
        raise RuntimeError(f"Failed to fetch {url}")
