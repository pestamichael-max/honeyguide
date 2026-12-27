"""Command-line front end, conforming to the GNU Coding Standards.

Purpose
    One verb per stratum, so each may be run, inspected and re-run alone:

        ingest   Takeout JSON -> database
        review   list or rule on borderline videos
        expand   build the similarity graph (network)
        dig      lateral dig across artists
        versions vertical dig across versions of cherished works
        picks    print a run's picks with their trails
        verdict  keep/skip an artist or recording to steer later digs
        spotify-auth / spotify-export   (from March 2027)

Design (GNU Coding Standards, sections 4.7 and 4.8)
    * --help and --version are honoured and exit 0.
    * Diagnostics have the form 'honeyguide: message' on standard error.
    * Exit status 0 on success, 1 on operational failure, 2 on misuse
      (argparse's own convention for misuse).
    * Secrets come from the environment (LASTFM_API_KEY,
      SPOTIFY_CLIENT_ID), never from arguments, so they stay out of shell
      history.

Sources
    GNU Coding Standards: https://www.gnu.org/prep/standards/
"""

import argparse
import json
import os
import sys

from . import __version__, db, ingest as ingest_mod
from .http import Fetcher, FetchError
from .sources import LastFm, ListenBrainz, MusicBrainz

PROG = "honeyguide"


def die(msg):
    """Print a GNU-form diagnostic and exit with status 1."""
    print(f"{PROG}: {msg}", file=sys.stderr)
    sys.exit(1)


def _lastfm(fetcher, required=False):
    """Return a LastFm adapter if LASTFM_API_KEY is set (or die if REQUIRED)."""
    key = os.environ.get("LASTFM_API_KEY")
    if not key:
        if required:
            die("LASTFM_API_KEY is not set")
        return None
    return LastFm(fetcher, key)


def cmd_ingest(conn, a):
    """Handle 'ingest'."""
    counts = ingest_mod.ingest(conn, a.takeout, months=a.months)
    print(json.dumps(counts, indent=2))


def cmd_review(conn, a):
    """Handle 'review': list pending rows, or record a ruling."""
    if a.video_id:
        ingest_mod.resolve_review(conn, a.video_id, a.decision)
        return
    for vid, title, ch, score in conn.execute(
            "SELECT video_id, raw_title, channel, music_score FROM review_queue"
            " WHERE decision IS NULL ORDER BY music_score DESC"):
        print(f"{vid}\t{score:.2f}\t{ch}\t{title}")


def cmd_expand(conn, a):
    """Handle 'expand'."""
    from .graph import expand
    f = Fetcher(conn)
    lf = None if a.no_lastfm else _lastfm(f, required=False)
    lb = None if a.no_listenbrainz else ListenBrainz(f)
    if not lf and not lb:
        die("no similarity source enabled")
    n = expand(conn, lastfm=lf, listenbrainz=lb, musicbrainz=MusicBrainz(f),
               hops=a.hops, fanout=a.fanout,
               log=lambda m: print(m, file=sys.stderr))
    print(f"{PROG}: {n} edges written")


class _Tolerant:
    """Last.fm lookups for 'dig' that skip failures instead of halting.

    A failed lookup yields the empty answer 'dig' already copes with: no
    audience figure, or no track list.  After GIVE_UP failures in a row the
    service is taken to be down and is asked no more, since each try can
    wait out a 30-second timeout.  An offline run never gives up: a miss
    costs nothing and a later answer may be cached.
    """

    GIVE_UP = 5

    def __init__(self, lastfm, offline=False):
        self.lf, self.offline = lastfm, offline
        self.failed = self.in_a_row = self.unasked = 0
        self.first = None

    def _try(self, lookup, name, empty):
        if self.in_a_row >= self.GIVE_UP and not self.offline:
            self.unasked += 1
            return empty
        try:
            answer = lookup(name)
        except FetchError as exc:
            self.failed += 1
            self.in_a_row += 1
            self.first = self.first or str(exc)
            return empty
        self.in_a_row = 0
        return answer

    def listeners(self, name):
        """Audience of NAME, or None if unknown or unavailable."""
        return self._try(self.lf.listeners, name, None)

    def top_tracks(self, name):
        """Top tracks of NAME, or [] if unavailable."""
        return self._try(self.lf.top_tracks, name, [])

    def report(self):
        """Say once, on standard error, what was missed."""
        if self.failed:
            print(f"{PROG}: {self.failed} Last.fm lookups failed and"
                  f" {self.unasked} were not tried; results may lack track"
                  f" titles or audience sizes (first: {self.first})",
                  file=sys.stderr)


def cmd_dig(conn, a):
    """Handle 'dig'."""
    from .dig import dig
    lf = _lastfm(Fetcher(conn, offline=a.offline))
    lf = _Tolerant(lf, a.offline) if lf else None
    run_id, picks = dig(conn, restart=a.restart, beta=a.beta, limit=a.limit,
                        per_artist=a.per_artist,
                        listeners=lf.listeners if lf else None,
                        tracks=lf.top_tracks if lf else None)
    if lf:
        lf.report()
    print(run_id)
    _print_picks(picks)


def cmd_versions(conn, a):
    """Handle 'versions'."""
    from .versions import versions_dig
    f = Fetcher(conn, offline=a.offline)
    run_id, picks = versions_dig(conn, musicbrainz=MusicBrainz(f),
                                 lastfm=_lastfm(f), top_works=a.works,
                                 limit=a.limit, beta=a.beta)
    print(run_id)
    _print_picks(picks)


def _print_picks(picks):
    """Render picks with their trails, one block each."""
    for i, p in enumerate(picks, start=1):
        what = f"{p['artist']} - {p['title']}" if p["title"] else p["artist"]
        print(f"{i:3d}. {what}   [{p['score']:.3g}]")
        print("     " + " -> ".join(p["trail"]))


def cmd_picks(conn, a):
    """Handle 'picks': show a stored run (latest if none named)."""
    run = a.run_id or (conn.execute(
        "SELECT run_id FROM picks ORDER BY run_id DESC LIMIT 1").fetchone()
        or [None])[0]
    if not run:
        die("no runs stored")
    rows = conn.execute("SELECT kind, artist, title, score, trail FROM picks"
                        " WHERE run_id = ? ORDER BY rank", (run,))
    _print_picks([{"artist": r[1], "title": r[2], "score": r[3],
                   "trail": json.loads(r[4])} for r in rows])


def cmd_verdict(conn, a):
    """Handle 'verdict'."""
    conn.execute("INSERT OR REPLACE INTO verdicts (subject, verdict,"
                 " decided_at) VALUES (?,?,?)",
                 (a.subject, a.verdict, db.utc_now_iso()))
    db.log_change(conn, "verdict", "verdicts",
                  {"subject": a.subject, "verdict": a.verdict})
    conn.commit()


def cmd_spotify_auth(conn, a):
    """Handle 'spotify-auth'."""
    from . import spotify
    cid = os.environ.get("SPOTIFY_CLIENT_ID") or die("SPOTIFY_CLIENT_ID is not set")
    spotify.authorize(cid, a.token)


def cmd_spotify_export(conn, a):
    """Handle 'spotify-export'."""
    from . import spotify
    cid = os.environ.get("SPOTIFY_CLIENT_ID") or die("SPOTIFY_CLIENT_ID is not set")
    client = spotify.Client(spotify.access_token(cid, a.token))
    pid, ok, missed = spotify.export_run(conn, client, a.run_id, a.name)
    db.log_change(conn, "spotify-export", "picks",
                  {"run_id": a.run_id, "playlist": pid, "matched": ok,
                   "unmatched": missed})
    conn.commit()
    print(f"{PROG}: playlist {pid}: {ok} matched, {missed} unmatched")


def build_parser():
    """Construct the argument parser."""
    p = argparse.ArgumentParser(
        prog=PROG, description="Personal crate-digging music recommender.")
    p.add_argument("--version", action="version",
                   version=f"{PROG} (Griswold & Hamilton) {__version__}")
    p.add_argument("--db", default="honeyguide.db",
                   help="database file (default: %(default)s)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("ingest", help="read Takeout watch-history.json")
    s.add_argument("takeout")
    s.add_argument("--months", type=float, default=24)
    s.set_defaults(fn=cmd_ingest)

    s = sub.add_parser("review", help="list or rule on borderline videos")
    s.add_argument("video_id", nargs="?")
    s.add_argument("decision", nargs="?", choices=["music", "not_music"])
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("expand", help="build the similarity graph")
    s.add_argument("--hops", type=int, default=2)
    s.add_argument("--fanout", type=int, default=25)
    s.add_argument("--no-lastfm", action="store_true")
    s.add_argument("--no-listenbrainz", action="store_true")
    s.set_defaults(fn=cmd_expand)

    for name, fn in (("dig", cmd_dig), ("versions", cmd_versions)):
        s = sub.add_parser(name)
        s.add_argument("--limit", type=int, default=40)
        s.add_argument("--beta", type=float, default=0.35,
                       help="obscurity bias; 0 is neutral")
        s.add_argument("--offline", action="store_true",
                       help="use cached API answers only")
        if name == "dig":
            s.add_argument("--restart", type=float, default=0.15,
                           help="depth dial: lower digs deeper")
            s.add_argument("--per-artist", type=int, default=2)
        else:
            s.add_argument("--works", type=int, default=50)
        s.set_defaults(fn=fn)

    s = sub.add_parser("picks", help="show a stored run")
    s.add_argument("run_id", nargs="?")
    s.set_defaults(fn=cmd_picks)

    s = sub.add_parser("verdict", help="keep or skip an artist/recording")
    s.add_argument("subject", help="'artist:<folded name>' or 'rec:<key>'")
    s.add_argument("verdict", choices=["keep", "skip"])
    s.set_defaults(fn=cmd_verdict)

    s = sub.add_parser("spotify-auth")
    s.add_argument("--token", default="spotify-token.json")
    s.set_defaults(fn=cmd_spotify_auth)

    s = sub.add_parser("spotify-export")
    s.add_argument("run_id")
    s.add_argument("name")
    s.add_argument("--token", default="spotify-token.json")
    s.set_defaults(fn=cmd_spotify_export)
    return p


def main(argv=None):
    """Program entry point; returns the exit status."""
    a = build_parser().parse_args(argv)
    try:
        conn = db.connect(a.db)
    except Exception as exc:                  # surfaced as a GNU diagnostic
        die(f"{a.db}: {exc}")
    a.fn(conn, a)
    return 0
