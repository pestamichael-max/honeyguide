"""Takeout ingestion: watch-history.json -> plays, uploads, recordings.

Purpose
    To read the YouTube history in a Google Takeout export (JSON format,
    which must be chosen explicitly; Takeout defaults to HTML), retain
    the musical plays within a chosen window, and fold every upload onto
    its canonical recording.

Design
    * Entries headed "YouTube Music" are music by definition.
    * Entries headed "YouTube" are adjudicated by a transparent additive
      score (see ``music_score``).  At or above ACCEPT they are ingested;
      between REVIEW and ACCEPT they enter ``review_queue`` for the
      listener's ruling; below REVIEW they are ignored.  The listener's
      own example -- a remix on a promotional dubstep channel watched in
      the ordinary YouTube app -- is exactly what this score exists to
      catch.
    * Advertisements (details naming "From Google Ads") and removed videos
      (no titleUrl) are skipped.
    * Channels that ever appear under the YouTube Music header are learned
      as musical and lend weight to their ordinary-YouTube entries.

Sources
    Google Takeout: https://takeout.google.com (YouTube and YouTube Music,
    history, format JSON).  Field names verified against exports of the
    form {"header", "title", "titleUrl", "subtitles":[{"name","url"}],
    "time", "details"}.
"""

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from . import db
from .normalize import parse_title

ACCEPT = 0.5
REVIEW = 0.2

MUSIC_CHANNEL_WORDS = (
    "dubstep", "records", "recordings", "music", "vevo", "edm", "bass",
    "trap", "hardcore", "beats", "audio", "riddim", "dnb", "drum", "house",
    "techno", "trance", "phonk", "nightcore", "label", "sound")


def video_id(url):
    """Extract the 'v' parameter from a YouTube or YouTube Music URL."""
    if not url:
        return None
    q = parse_qs(urlparse(url).query)
    return q.get("v", [None])[0]


def music_score(entry, parsed, channel, music_channels):
    """Return an additive confidence that ENTRY is a piece of music.

    Each clause is independent evidence; weights were chosen so that any
    one strong signal (Topic channel, YouTube Music header, known musical
    channel plus a version tag) clears ACCEPT unaided.
    """
    if entry.get("header") == "YouTube Music":
        return 1.0
    score = 0.0
    if channel.endswith(" - Topic") or "VEVO" in channel:
        score += 1.0
    if channel in music_channels:
        score += 0.4
    if parsed.versions:
        score += 0.4
    if parsed.artist_source == "title":
        score += 0.2
    if any(w in channel.casefold() for w in MUSIC_CHANNEL_WORDS):
        score += 0.3
    return score


def load_entries(path):
    """Read the Takeout JSON array at PATH."""
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def ingest(conn, path, months=24, now=None):
    """Ingest PATH into CONN, keeping plays from the last MONTHS months.

    Returns a dict of counts for reporting.  Re-running is idempotent:
    plays are unique on (video_id, played_at).
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=round(months * 30.4375))
    entries = load_entries(path)

    # First pass: learn which channels YouTube Music itself vouches for.
    music_channels = {
        e["subtitles"][0]["name"] for e in entries
        if e.get("header") == "YouTube Music" and e.get("subtitles")}

    counts = {"seen": 0, "music": 0, "review": 0, "skipped": 0,
              "recordings_new": 0}
    for e in entries:
        counts["seen"] += 1
        vid = video_id(e.get("titleUrl"))
        details = " ".join(d.get("name", "") for d in e.get("details", []))
        if not vid or "From Google Ads" in details:
            counts["skipped"] += 1
            continue
        played = datetime.fromisoformat(e["time"].replace("Z", "+00:00"))
        if played < cutoff:
            counts["skipped"] += 1
            continue
        channel = (e.get("subtitles") or [{}])[0].get("name", "")
        parsed = parse_title(e.get("title", ""), channel)
        # YouTube Music subtitles name the artist, not an uploader.
        if (e.get("header") == "YouTube Music" and parsed.artist_source
                == "unknown" and channel):
            parsed.artist, parsed.artist_source = channel, "subtitle"
        score = music_score(e, parsed, channel, music_channels)
        # A prior ruling by the listener overrides the heuristic.
        ruling = conn.execute(
            "SELECT decision FROM review_queue WHERE video_id = ?",
            (vid,)).fetchone()
        if ruling and ruling[0] == "music":
            score = max(score, ACCEPT)
        elif ruling and ruling[0] == "not_music":
            counts["skipped"] += 1
            continue

        if score < REVIEW:
            counts["skipped"] += 1
            continue
        if score < ACCEPT:
            conn.execute(
                "INSERT OR IGNORE INTO review_queue"
                " (video_id, raw_title, channel, music_score) VALUES (?,?,?,?)",
                (vid, parsed.raw, channel, score))
            counts["review"] += 1
            continue

        cur = conn.execute(
            "INSERT OR IGNORE INTO recordings (recording_key, work_key, artist,"
            " base_title, version_sig, first_seen) VALUES (?,?,?,?,?,?)",
            (parsed.recording_key, parsed.work_key, parsed.artist or None,
             parsed.base_title, parsed.version_sig, db.utc_now_iso()))
        counts["recordings_new"] += cur.rowcount
        # An artist learnt later (a titled reupload) enriches an anonymous one.
        if parsed.artist:
            conn.execute(
                "UPDATE recordings SET artist = ? WHERE recording_key = ?"
                " AND artist IS NULL", (parsed.artist, parsed.recording_key))
        conn.execute(
            "INSERT OR IGNORE INTO uploads (video_id, recording_key, channel,"
            " raw_title) VALUES (?,?,?,?)",
            (vid, parsed.recording_key, channel, parsed.raw))
        conn.execute(
            "INSERT OR IGNORE INTO plays (video_id, played_at, header,"
            " music_score) VALUES (?,?,?,?)",
            (vid, played.isoformat(timespec="seconds"), e.get("header", ""),
             score))
        counts["music"] += 1

    db.log_change(conn, "ingest", "plays",
                  {"source": str(path), "months": months, **counts})
    conn.commit()
    return counts


def resolve_review(conn, video_id_, decision):
    """Record the listener's DECISION ('music'|'not_music') for a queued video."""
    conn.execute("UPDATE review_queue SET decision = ? WHERE video_id = ?",
                 (decision, video_id_))
    db.log_change(conn, "review", "review_queue",
                  {"video_id": video_id_, "decision": decision})
    conn.commit()
