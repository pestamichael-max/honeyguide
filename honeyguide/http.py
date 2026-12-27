"""Cached, rate-limited JSON fetcher built on the standard library alone.

Purpose
    Every external answer is fetched once, stored in ``api_cache`` and
    thereafter read locally, so that the similarity graph is built from a
    durable private copy and the listener's artist list is disclosed to
    each outside service no more than once per TTL.

Design
    * Per-host minimum interval (MusicBrainz demands <= 1 request/second
      and a descriptive User-Agent; Last.fm asks for restraint).
    * The cache key is the full URL; credentials are stripped from the key
      so an API key never lands in the database.
    * Failures raise FetchError; callers decide whether to skip or halt.

Sources
    MusicBrainz API rate limiting:
        https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting
    Last.fm API terms: https://www.last.fm/api/tos
"""

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from . import db

USER_AGENT = "Honeyguide/0.1 (Griswold & Hamilton; personal research tool)"
SECRET_PARAMS = {"api_key", "token"}


class FetchError(Exception):
    """Raised when a remote resource cannot be obtained or decoded."""


def _cache_key(url):
    """Return URL with secret query parameters removed."""
    parts = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(parts.query) if k not in SECRET_PARAMS]
    return urlunparse(parts._replace(query=urlencode(q)))


class Fetcher:
    """JSON GETs with a SQLite cache and per-host pacing."""

    def __init__(self, conn, ttl_days=30, intervals=None, offline=False):
        self.conn = conn
        self.ttl = timedelta(days=ttl_days)
        # Seconds between requests, per host.
        self.intervals = intervals or {"musicbrainz.org": 1.1,
                                       "ws.audioscrobbler.com": 0.25,
                                       "labs.api.listenbrainz.org": 0.5}
        self.offline = offline            # cache-only mode for tests/replays
        self._last = {}

    def _pace(self, host):
        """Sleep as needed so HOST is not addressed faster than allowed."""
        gap = self.intervals.get(host, 0.5)
        wait = self._last.get(host, 0) + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def get_json(self, url):
        """Return the decoded JSON at URL, consulting the cache first."""
        key = _cache_key(url)
        row = self.conn.execute(
            "SELECT fetched_at, body FROM api_cache WHERE url = ?",
            (key,)).fetchone()
        if row:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(row[0])
            if age < self.ttl or self.offline:
                return json.loads(row[1])
        if self.offline:
            raise FetchError(f"{key}: not cached and offline mode is set")

        self._pace(urlparse(url).hostname)
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT,
                          "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError) as exc:
            raise FetchError(f"{key}: {exc}") from exc
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise FetchError(f"{key}: undecodable body") from exc
        self.conn.execute(
            "INSERT OR REPLACE INTO api_cache (url, fetched_at, body)"
            " VALUES (?,?,?)", (key, db.utc_now_iso(), body))
        self.conn.commit()
        return data
