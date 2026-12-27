"""The artist-similarity graph: seeds, expansion and reciprocal-rank fusion.

Purpose
    To build, from the listener's history outward, a weighted directed
    graph of artists in which an edge A -> B asserts "B resembles A",
    with evidence pooled from Last.fm and ListenBrainz.

Design
    Seeds
        Every credited artist in the history AND every named version agent
        (remixer, bootlegger, VIP author) -- the latter is how the Machaki
        of a cherished remix becomes a doorway in their own right.  Seed
        weight is log(1 + plays).
    Fusion
        The two services score on incommensurable scales (Last.fm 'match'
        in 0..1; ListenBrainz raw co-listening counts).  Magnitudes are
        therefore discarded and only rank is kept, combined by Reciprocal
        Rank Fusion: w(b) = sum over sources of 1 / (K + rank_s(b)), with
        K = 60, then divided by the best attainable sum so that 0 < w <= 1.
        A candidate attested by both services outranks one attested by
        either alone, which is the desired corroboration effect.
    Expansion
        Breadth-first for HOPS levels.  Because fan-out compounds
        geometrically, each new level's frontier is capped at
        FRONTIER_CAP artists, chosen by accumulated incoming weight.

Sources
    Cormack, Clarke & Buettcher (2009), "Reciprocal Rank Fusion
    outperforms Condorcet and individual rank learning methods", SIGIR '09.
    https://doi.org/10.1145/1571941.1572114
"""

import json
import math
from collections import defaultdict

from . import db
from .http import FetchError
from .normalize import fold

RRF_K = 60


def fuse(ranked, keep=25, k=RRF_K):
    """Fuse RANKED, a dict {source: [name, ...]} best-first, by RRF.

    Returns up to KEEP tuples (name, weight 0..1, provenance dict) sorted
    by descending weight.  Names are compared in folded form; the first
    spelling encountered is retained for display.
    """
    scores, display, prov = defaultdict(float), {}, defaultdict(dict)
    live = [s for s, names in ranked.items() if names]
    if not live:
        return []
    ceiling = len(live) / (k + 1)
    for source in live:
        for rank, name in enumerate(ranked[source], start=1):
            key = fold(name)
            if not key:
                continue
            display.setdefault(key, name)
            if source in prov[key]:
                continue                     # duplicate within one list
            scores[key] += 1.0 / (k + rank)
            prov[key][source] = rank
    best = sorted(scores, key=lambda x: -scores[x])[:keep]
    return [(display[x], scores[x] / ceiling, prov[x]) for x in best]


def seeds(conn):
    """Return {artist_key: (display_name, weight)} drawn from the history.

    Artists marked 'keep' in ``verdicts`` join the seeds at the weight of
    the median history seed, so that discoveries steer later digs.
    """
    plays = defaultdict(int)
    names = {}
    rows = conn.execute(
        "SELECT r.artist, r.version_sig, COUNT(p.id) AS n FROM recordings r"
        " JOIN uploads u ON u.recording_key = r.recording_key"
        " JOIN plays p ON p.video_id = u.video_id GROUP BY r.recording_key")
    for artist, sig, n in rows:
        credited = [artist] if artist else []
        # 'remix:machaki;vip:foo' -> agents ['machaki', 'foo']
        agents = [part.split(":", 1)[1] for part in sig.split(";")
                  if ":" in part and part.split(":", 1)[1]]
        for name in credited + agents:
            key = fold(name)
            if key:
                plays[key] += n
                names.setdefault(key, name)
    out = {k: (names[k], math.log1p(v)) for k, v in plays.items()}
    if out:
        median = sorted(w for _, w in out.values())[len(out) // 2]
        for (subject,) in conn.execute(
                "SELECT subject FROM verdicts WHERE verdict = 'keep'"
                " AND subject LIKE 'artist:%'"):
            key = subject.split(":", 1)[1]
            out.setdefault(key, (key, median))
    return out


def _upsert_artist(conn, name, mbid=None):
    """Insert NAME into ``artists`` (or fill its MBID); return its key."""
    key = fold(name)
    conn.execute("INSERT OR IGNORE INTO artists (artist_key, name, mbid)"
                 " VALUES (?,?,?)", (key, name, mbid))
    if mbid:
        conn.execute("UPDATE artists SET mbid = ? WHERE artist_key = ?"
                     " AND mbid IS NULL", (mbid, key))
    return key


def _mbid_for(conn, key, name, mb):
    """Return a stored MBID for KEY, resolving through MusicBrainz if absent."""
    row = conn.execute("SELECT mbid FROM artists WHERE artist_key = ?",
                       (key,)).fetchone()
    if row and row[0]:
        return row[0]
    if mb is None:
        return None
    try:
        mbid = mb.artist_mbid(name)
    except FetchError:
        return None
    if mbid:
        conn.execute("UPDATE artists SET mbid = ? WHERE artist_key = ?",
                     (mbid, key))
    return mbid


def expand(conn, lastfm=None, listenbrainz=None, musicbrainz=None,
           hops=2, fanout=25, frontier_cap=200, log=print):
    """Grow the graph outward from the history's seeds.

    Any service passed as None is simply omitted from fusion.  Returns
    the number of edges written.
    """
    seed_map = seeds(conn)
    for key, (name, _) in seed_map.items():
        _upsert_artist(conn, name)
    frontier = list(seed_map)
    expanded, written = set(), 0

    for hop in range(1, hops + 1):
        incoming = defaultdict(float)
        for i, key in enumerate(frontier):
            if key in expanded:
                continue
            expanded.add(key)
            name = conn.execute("SELECT name FROM artists WHERE artist_key=?",
                                (key,)).fetchone()[0]
            ranked = {}
            try:
                if lastfm:
                    sim = lastfm.similar_artists(name)
                    ranked["lastfm"] = [n for n, _, _ in sim]
                    for n, _, m in sim:      # harvest MBIDs for free
                        _upsert_artist(conn, n, m)
                if listenbrainz:
                    mbid = _mbid_for(conn, key, name, musicbrainz)
                    if mbid:
                        ranked["listenbrainz"] = [
                            n for n, _, _ in listenbrainz.similar_artists(mbid)]
            except FetchError as exc:
                log(f"honeyguide: {name}: {exc}")
                continue
            for dst_name, w, prov in fuse(ranked, keep=fanout):
                dst = _upsert_artist(conn, dst_name)
                if dst == key:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO edges (src, dst, weight,"
                    " provenance) VALUES (?,?,?,?)",
                    (key, dst, w, json.dumps(prov, sort_keys=True)))
                incoming[dst] += w
                written += 1
            if i % 25 == 0:
                conn.commit()
                log(f"honeyguide: hop {hop}: {i + 1}/{len(frontier)} expanded")
        frontier = [k for k in sorted(incoming, key=lambda x: -incoming[x])
                    if k not in expanded][:frontier_cap]

    db.log_change(conn, "expand", "edges",
                  {"hops": hops, "fanout": fanout, "edges_written": written,
                   "sources": [s for s, o in (("lastfm", lastfm),
                               ("listenbrainz", listenbrainz)) if o]})
    conn.commit()
    return written
