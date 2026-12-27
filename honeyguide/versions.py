"""The vertical dig: new pressings of works already cherished.

Purpose
    The listener's example -- a 2026 Machaki remix of a familiar
    song -- names a distinct appetite: the same composition, freshly
    realised, "the same flavour but not the same".  This stratum takes the
    works played most and hunts for other versions of them
    (remixes, VIPs, bootlegs, flips, covers), returning each distinct
    recording once however many times it has been reuploaded.

Design
    * Candidates come from MusicBrainz recording search and Last.fm track
      search on the work's base title; each is passed through the same
      ``normalize.parse_title`` used at ingestion, so identity is decided
      by one rule everywhere.
    * Admission:
        - same work_key as the cherished work;
        - recording_key not already in the history;
        - no version kind in EXCLUDE_KINDS (by default the pitch-shift
          family -- nightcore, sped-up, slowed -- which are alterations
          rather than new readings);
        - collision guard: an unversioned candidate is a different song
          that merely shares a title unless its artist is one of the
          work's known artists; a versioned candidate is admitted when its
          credit names a known artist or the version agent, and otherwise
          admitted at half weight and marked 'unverified'.
    * Score = work_weight * kind_affinity * recency * obscurity * guard,
        work_weight    log(1 + plays of the work);
        kind_affinity  share of the listener's plays that are of this kind
                       (Laplace-smoothed), so taste for remixes over
                       acoustics is learnt, not assumed;
        recency        1 + 0.1 * max(0, year - 2015), favouring the new;
        obscurity      (listeners + 1) ** -BETA where Last.fm reports it.
    * Duplicates across the two sources collapse on recording_key, the
      best-scored spelling surviving.

Sources
    MusicBrainz search syntax: https://musicbrainz.org/doc/MusicBrainz_API/Search
    Last.fm track.search: https://www.last.fm/api/show/track.search
"""

import json
import math
from collections import Counter, defaultdict

from . import db
from .http import FetchError
from .normalize import fold, parse_title

EXCLUDE_KINDS = frozenset({"nightcore", "sped_up", "slowed"})


def kind_affinity(conn):
    """Return {kind: smoothed share of plays} learnt from the history."""
    counts = Counter()
    for sig, n in conn.execute(
            "SELECT r.version_sig, COUNT(p.id) FROM recordings r"
            " JOIN uploads u ON u.recording_key = r.recording_key"
            " JOIN plays p ON p.video_id = u.video_id"
            " GROUP BY r.version_sig"):
        kinds = [part.split(":", 1)[0] for part in sig.split(";") if part]
        for k in kinds or ["original"]:
            counts[k] += n
    total = sum(counts.values())
    # Laplace smoothing over the ~18 known kinds keeps unseen kinds alive.
    return defaultdict(lambda: 1.0 / (total + 18),
                       {k: (v + 1.0) / (total + 18) for k, v in counts.items()})


def cherished_works(conn, top=50):
    """Return [(work_key, base_title, plays, {folded artists})], most played first."""
    rows = conn.execute(
        "SELECT r.work_key, r.base_title, r.artist, COUNT(p.id) FROM recordings r"
        " JOIN uploads u ON u.recording_key = r.recording_key"
        " JOIN plays p ON p.video_id = u.video_id"
        " GROUP BY r.recording_key")
    plays, title, artists = Counter(), {}, defaultdict(set)
    for wk, bt, artist, n in rows:
        plays[wk] += n
        title.setdefault(wk, bt)
        if artist:
            artists[wk].add(fold(artist))
    return [(wk, title[wk], n, artists[wk])
            for wk, n in plays.most_common(top)]


def _candidates(base_title, musicbrainz, lastfm):
    """Yield (title, artist, year, listeners, source) for BASE_TITLE."""
    if musicbrainz:
        try:
            for r in musicbrainz.recordings(base_title):
                year = r["first_release_date"][:4]
                yield (r["title"], r["artist"],
                       int(year) if year.isdigit() else None, None, "musicbrainz")
        except FetchError:
            pass
    if lastfm:
        try:
            for t, a, n in lastfm.track_search(base_title):
                yield (t, a, None, n, "lastfm")
        except FetchError:
            pass


def score_candidate(work_weight, parsed, artists, affinity, year, listeners,
                    beta):
    """Score one admitted candidate; return (score, verified) or None to reject."""
    credited = fold(parsed.artist)
    agents = {fold(v.agent) for v in parsed.versions if v.agent}
    if not parsed.versions:
        if credited not in artists:
            return None                       # a homonymous song, not a version
        verified = True
    else:
        verified = bool(credited in artists or credited in agents
                        or (agents and not artists))
    kinds = [v.kind for v in parsed.versions] or ["original"]
    aff = max(affinity[k] for k in kinds)
    recency = 1 + 0.1 * max(0, (year or 2015) - 2015)
    obscurity = (listeners + 1) ** -beta if listeners is not None else 1.0
    guard = 1.0 if verified else 0.5
    return work_weight * aff * recency * obscurity * guard, verified


def versions_dig(conn, musicbrainz=None, lastfm=None, top_works=50,
                 limit=60, beta=0.35, exclude_kinds=EXCLUDE_KINDS):
    """Run one vertical dig and store its picks; return (run_id, picks)."""
    heard = {k for (k,) in conn.execute("SELECT recording_key FROM recordings")}
    affinity = kind_affinity(conn)
    best = {}
    for work_key, base_title, plays, artists in cherished_works(conn, top_works):
        weight = math.log1p(plays)
        for title, artist, year, listeners, source in _candidates(
                base_title, musicbrainz, lastfm):
            p = parse_title(title)
            if p.artist_source == "unknown":
                p.artist = artist
            if p.work_key != work_key or p.recording_key in heard:
                continue
            if any(v.kind in exclude_kinds for v in p.versions):
                continue
            verdict = score_candidate(weight, p, artists, affinity, year,
                                      listeners, beta)
            if verdict is None:
                continue
            score, verified = verdict
            if score > best.get(p.recording_key, {}).get("score", -1):
                version = ", ".join(f"{v.kind} by {v.agent}" if v.agent
                                    else v.kind for v in p.versions)
                best[p.recording_key] = {
                    "kind": "version", "artist": p.artist, "title": title,
                    "score": score,
                    "trail": [f"you played '{base_title}' {plays} times",
                              f"version: {version or 'alternate recording'}",
                              f"source: {source}"
                              + ("" if verified else " (unverified credit)")]}

    picks = sorted(best.values(), key=lambda d: -d["score"])[:limit]
    run_id = db.utc_now_iso() + "/version"
    for i, p in enumerate(picks, start=1):
        conn.execute(
            "INSERT INTO picks (run_id, rank, kind, artist, title, score,"
            " trail) VALUES (?,?,?,?,?,?,?)",
            (run_id, i, p["kind"], p["artist"], p["title"], p["score"],
             json.dumps(p["trail"])))
    db.log_change(conn, "versions", "picks",
                  {"run_id": run_id, "works": top_works, "picks": len(picks)})
    conn.commit()
    return run_id, picks
