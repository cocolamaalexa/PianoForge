"""MuseScore fetcher: resolve a score URL to its MIDI bytes and cache it.

The public download flow redirects to a signed S3 URL; Cloudflare blocks
plain requests, so browser-like headers + a ``Referer`` are sent. Everything
is injectable (``fetch=``) so the logic is testable without a network.
"""

from __future__ import annotations

import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

# Reusable fetch signature: fetch(url, headers) -> (status, content_type, body)
FetchFn = Callable[[str, dict[str, str]], tuple[int, str, bytes]]

_SCORE_ID = re.compile(r"(?:scores|score)/(\d+)")
_MIDI_URL = re.compile(r"https?://[^\"'\\ ]+?(?:\.midi?|type=midi)[^\"'\\ ]*")

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://musescore.com/",
}


class MuseScoreError(RuntimeError):
    pass


def extract_score_id(url: str) -> str:
    """Pull the numeric score id out of a MuseScore URL."""
    match = _SCORE_ID.search(url)
    if not match:
        raise MuseScoreError(f"could not find a score id in {url!r}")
    return match.group(1)


def _default_fetch(url: str, headers: dict[str, str]) -> tuple[int, str, bytes]:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = response.read()
            return response.status, response.headers.get("Content-Type", ""), body
    except urllib.error.HTTPError as exc:  # pragma: no cover - network path
        return exc.code, exc.headers.get("Content-Type", "") if exc.headers else "", b""
    except urllib.error.URLError as exc:  # pragma: no cover - network path
        raise MuseScoreError(f"network error fetching {url}: {exc}") from exc


def _looks_like_midi(body: bytes) -> bool:
    return body[:4] == b"MThd"


def fetch_midi(
    score_id: str,
    *,
    cache_dir: str | os.PathLike | None = None,
    fetch: FetchFn | None = None,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Return raw MIDI bytes for ``score_id`` (caching to disk when given)."""
    fetch = fetch or _default_fetch
    headers = headers or dict(_BROWSER_HEADERS)

    cache_path = None
    if cache_dir is not None:
        cache_path = Path(cache_dir) / f"musescore_{score_id}.mid"
        if cache_path.is_file():
            return cache_path.read_bytes()

    # 1) Direct download endpoint (follows redirects to the signed S3 URL).
    direct = f"https://musescore.com/score/{score_id}/download/midi"
    status, _ctype, body = fetch(direct, headers)
    if _looks_like_midi(body):
        return _cache(cache_path, body)

    # 2) Scrape the score page for a signed MIDI URL and fetch that.
    page_url = f"https://musescore.com/score/{score_id}"
    _status, _ctype, page = fetch(page_url, headers)
    text = page.decode("utf-8", errors="ignore")
    candidates = _MIDI_URL.findall(text)
    if not candidates:
        candidates = re.findall(r"https?://[^\"'\\ ]+s3[^\"'\\ ]+", text)

    for url in candidates:
        _s, _ct, data = fetch(url, headers)
        if _looks_like_midi(data):
            return _cache(cache_path, data)

    raise MuseScoreError(
        "could not resolve a signed MIDI URL (Cloudflare protection or "
        "score is unavailable). Try exporting the MIDI from MuseScore and "
        "importing the .mid file directly."
    )


def fetch_from_url(
    url: str,
    *,
    cache_dir: str | os.PathLike | None = None,
    fetch: FetchFn | None = None,
) -> bytes:
    return fetch_midi(extract_score_id(url), cache_dir=cache_dir, fetch=fetch)


def _cache(path: Path | None, body: bytes) -> bytes:
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    return body
