"""Offline verification of every Honeyguide stratum.

Purpose
    To prove the deterministic machinery -- parsing, deduplication,
    ingestion, fusion, the walk, the version admission rules and the
    Spotify matcher -- without a single network call.  Outside services
    are replaced by small fakes whose answers are fixed in this file.

Design
    One TestCase per stratum; each builds a fresh in-memory database.
    The fixture ``fixtures/watch-history.json`` reproduces the listener's
    own example (the Machaki remix on a promotional channel) alongside a
    reupload of it, an advertisement, a removed video, an out-of-window
    play and a borderline non-music upload.

Sources
    Python unittest: https://docs.python.org/3/library/unittest.html
"""

import contextlib
import io
import json
import os
import unittest
from argparse import Namespace
from datetime import datetime, timezone
from unittest import mock

from honeyguide import cli, db
from honeyguide.dig import dig, ppr
from honeyguide.graph import fuse, seeds
from honeyguide.http import FetchError
from honeyguide.ingest import ingest
from honeyguide.normalize import fold, parse_title
from honeyguide.spotify import match_score
from honeyguide.versions import versions_dig

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures",
                       "watch-history.json")
NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


def fresh():
    """Return a new in-memory database with the fixture ingested."""
    conn = db.connect(":memory:")
    ingest(conn, FIXTURE, months=24, now=NOW)
    return conn


class TestNormalize(unittest.TestCase):

    def test_fold(self):
        self.assertEqual(fold("t.A.T.u."), "tatu")
        self.assertEqual(fold("Beyoncé & Jay-Z"), "beyonce and jay z")

    def test_example_remix(self):
        p = parse_title("Watched ALL THE THINGS SHE SAID (MACHAKI REMIX)",
                        "Dubstep uNk")
        self.assertEqual(p.base_title, "ALL THE THINGS SHE SAID")
        self.assertEqual(p.version_sig, "remix:machaki")
        self.assertEqual(p.artist_source, "unknown")

    def test_reuploads_collapse(self):
        a = parse_title("ALL THE THINGS SHE SAID (MACHAKI REMIX)", "Dubstep uNk")
        b = parse_title("t.A.T.u. - All The Things She Said (Machaki Remix) [HD]",
                        "Bass Nation")
        c = parse_title("All The Things She Said - Machaki Remix")
        self.assertEqual(a.recording_key, b.recording_key)
        self.assertEqual(a.recording_key, c.recording_key)

    def test_versions_differ_from_original(self):
        orig = parse_title("t.A.T.u. - All The Things She Said")
        remix = parse_title("t.A.T.u. - All The Things She Said (Machaki Remix)")
        self.assertEqual(orig.work_key, remix.work_key)
        self.assertNotEqual(orig.recording_key, remix.recording_key)

    def test_noise_and_feat(self):
        p = parse_title("Artist - Song ft. Guest (Official Music Video) [4K]")
        self.assertEqual((p.artist, p.base_title), ("Artist", "Song"))
        self.assertEqual(p.featured, ["Guest"])
        self.assertEqual(p.versions, [])

    def test_kinds(self):
        self.assertEqual(parse_title("X - Y (Foo VIP)").version_sig, "vip:foo")
        self.assertEqual(parse_title("X - Y (Original Mix)").version_sig, "")
        self.assertEqual(parse_title("X - Y (Radio Edit)").version_sig, "radio:")
        self.assertEqual(parse_title("X - Y (Chris Remix)").version_sig,
                         "remix:chris")

    def test_unknown_artist_kept_apart(self):
        a = parse_title("Intro")
        b = parse_title("Somebody - Intro")
        self.assertNotEqual(a.recording_key, b.recording_key)

    def test_retained_segment(self):
        self.assertEqual(parse_title("A - Song (Part 2)").base_title,
                         "Song (Part 2)")


class TestIngest(unittest.TestCase):

    def test_counts_and_dedupe(self):
        conn = fresh()
        recs = conn.execute("SELECT recording_key, artist FROM recordings"
                            " WHERE work_key = 'w:all the things she said'"
                            ).fetchall()
        # Two uploads, three plays, ONE recording; artist learnt from reupload.
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0][1], "t.A.T.u.")
        n = conn.execute("SELECT COUNT(*) FROM plays p JOIN uploads u"
                         " ON u.video_id = p.video_id WHERE u.recording_key=?",
                         (recs[0][0],)).fetchone()[0]
        self.assertEqual(n, 3)

    def test_filters(self):
        conn = fresh()
        vids = {v for (v,) in conn.execute("SELECT video_id FROM uploads")}
        self.assertNotIn("EEEE0000005", vids)       # bike tutorial
        self.assertNotIn("FFFF0000006", vids)       # advertisement
        self.assertNotIn("GGGG0000007", vids)       # outside window
        queued = {v for (v,) in conn.execute("SELECT video_id FROM review_queue")}
        self.assertEqual(queued, {"HHHH0000008"})

    def test_ytmusic_and_topic_artists(self):
        conn = fresh()
        arts = {a for (a,) in conn.execute("SELECT artist FROM recordings")}
        self.assertIn("CLSM", arts)
        self.assertIn("Cube::Hard", arts)

    def test_idempotent_and_logged(self):
        conn = fresh()
        ingest(conn, FIXTURE, months=24, now=NOW)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM plays"
                                      ).fetchone()[0], 5)
        at = conn.execute("SELECT at FROM change_log").fetchone()[0]
        self.assertTrue(at.endswith("+00:00"))      # ISO 8601 with offset


class TestGraphAndDig(unittest.TestCase):

    def test_fuse_corroboration(self):
        out = fuse({"lastfm": ["A", "B", "C"], "listenbrainz": ["C", "D"]})
        names = [n for n, _, _ in out]
        self.assertEqual(names[0], "C")             # attested twice wins
        self.assertTrue(all(0 < w <= 1 for _, w, _ in out))

    def test_seeds_include_remixer(self):
        s = seeds(fresh())
        self.assertIn("machaki", s)
        self.assertIn("tatu", s)

    def test_ppr_conserves_mass(self):
        adj = {"s": [("a", 0.5), ("b", 0.5)], "a": [("c", 1.0)]}
        r = ppr(adj, {"s": 1.0}, restart=0.2)
        self.assertAlmostEqual(sum(r.values()), 1.0, places=6)
        self.assertGreater(r["c"], 0)

    def test_dig_novelty_depth_obscurity(self):
        conn = fresh()
        for k, name, n in [("machaki", "Machaki", 1000), ("tatu", "t.A.T.u.", 9e5),
                           ("near", "Near", 5_000_000), ("far", "Far", 800),
                           ("niche", "Niche", 900)]:
            conn.execute("INSERT OR REPLACE INTO artists VALUES (?,?,NULL,?)",
                         (k, name, n))
        for src, dst, w in [("machaki", "near", 1.0), ("machaki", "niche", 0.9),
                            ("niche", "far", 1.0), ("tatu", "machaki", 0.5)]:
            conn.execute("INSERT INTO edges VALUES (?,?,?,'{}')", (src, dst, w))
        run, picks = dig(conn, restart=0.15, beta=0.35, limit=5, per_artist=1,
                         tracks=lambda name: [(f"{name} Hit {i}", 0)
                                              for i in range(10)])
        artists = [p["artist"] for p in picks]
        self.assertNotIn("Machaki", artists)        # known: never returned
        self.assertEqual(artists[0], "Niche")       # obscurity beats 'Near'
        self.assertEqual(picks[0]["title"], "Niche Hit 3")   # deep cut
        far = next(p for p in picks if p["artist"] == "Far")
        self.assertEqual(far["trail"][-2:], ["Niche", "Far"])


class FakeLastFm:
    """Last.fm stand-in that fails for the artists named in BAD."""

    def __init__(self, bad):
        self.bad, self.calls = bad, 0

    def _answer(self, name, answer):
        self.calls += 1
        if self.bad is None or name in self.bad:
            raise FetchError(f"{name}: busy")
        return answer

    def listeners(self, name):
        return self._answer(name, 900)

    def top_tracks(self, name):
        return self._answer(name, [(f"{name} Hit {i}", 0) for i in range(10)])


class TestDigSurvivesFailedLookups(unittest.TestCase):

    def run_dig(self, lastfm, offline=False):
        """Run the 'dig' command over eight neighbours of a known artist."""
        conn = fresh()
        conn.execute("INSERT INTO artists VALUES ('machaki','Machaki',NULL,NULL)")
        for i in range(8):
            conn.execute("INSERT OR REPLACE INTO artists VALUES (?,?,NULL,NULL)",
                         (f"n{i}", f"N{i}"))
            conn.execute("INSERT INTO edges VALUES ('machaki',?,?,'{}')",
                         (f"n{i}", 1.0 - i / 10))
        out, err = io.StringIO(), io.StringIO()
        args = Namespace(restart=0.15, beta=0.35, limit=8, per_artist=1,
                         offline=offline)
        with mock.patch.object(cli, "_lastfm", return_value=lastfm), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            cli.cmd_dig(conn, args)
        return out.getvalue(), err.getvalue()

    def test_one_failure_costs_only_its_own_titles(self):
        out, err = self.run_dig(FakeLastFm({"N2"}))
        self.assertIn("N1 - N1 Hit 3", out)
        self.assertIn(" N2   [", out)               # kept, without a title
        self.assertEqual(len(err.splitlines()), 1)
        self.assertTrue(err.startswith("honeyguide: 2 Last.fm lookups failed"
                                       " and 0 were not tried"))

    def test_dead_service_is_soon_left_alone(self):
        lastfm = FakeLastFm(None)
        out, err = self.run_dig(lastfm)
        self.assertIn(" N0   [", out)
        self.assertEqual(lastfm.calls, 5)
        self.assertIn("5 Last.fm lookups failed and 11 were not tried", err)

    def test_offline_run_keeps_looking_in_the_cache(self):
        out, _ = self.run_dig(FakeLastFm({f"N{i}" for i in range(7)}),
                              offline=True)
        self.assertIn("N7 - N7 Hit 3", out)

    def test_no_failure_no_message(self):
        self.assertEqual(self.run_dig(FakeLastFm(set()))[1], "")


class FakeMB:
    """MusicBrainz stand-in returning fixed recordings."""

    def recordings(self, title):
        return [
            {"title": "All the Things She Said (Machaki remix)", "artist": "t.A.T.u.",
             "first_release_date": "2026-06-02", "mbid": "1", "disambiguation": ""},
            {"title": "All the Things She Said (Zomboy VIP)", "artist": "t.A.T.u.",
             "first_release_date": "2024-01-01", "mbid": "2", "disambiguation": ""},
            {"title": "All the Things She Said (Nightcore)", "artist": "Nightcorer",
             "first_release_date": "2020-01-01", "mbid": "3", "disambiguation": ""},
            {"title": "All the Things She Said", "artist": "Some Indie Band",
             "first_release_date": "2011-01-01", "mbid": "4", "disambiguation": ""},
            {"title": "All the Things She Said (Pegboard Bootleg)",
             "artist": "Pegboard", "first_release_date": "2019-01-01",
             "mbid": "5", "disambiguation": ""},
        ] if "all the things" in title.lower() else []


class TestVersions(unittest.TestCase):

    def test_admission(self):
        run, picks = versions_dig(fresh(), musicbrainz=FakeMB(), lastfm=None)
        titles = [p["title"] for p in picks]
        self.assertIn("All the Things She Said (Zomboy VIP)", titles)
        self.assertIn("All the Things She Said (Pegboard Bootleg)", titles)
        self.assertNotIn("All the Things She Said (Machaki remix)", titles)  # heard
        self.assertNotIn("All the Things She Said (Nightcore)", titles)      # excluded
        self.assertNotIn("All the Things She Said", titles)                  # homonym guard


class TestSpotifyMatch(unittest.TestCase):

    def test_remix_never_matches_original(self):
        self.assertEqual(match_score("All The Things She Said (Machaki Remix)",
                                     "t.A.T.u.", "All The Things She Said",
                                     ["t.A.T.u."]), 0.0)

    def test_remix_matches_spotify_style(self):
        s = match_score("All The Things She Said (Machaki Remix)", "t.A.T.u.",
                        "All The Things She Said - Machaki Remix", ["t.A.T.u."])
        self.assertGreater(s, 0.85)

    def test_remixer_credited_as_artist(self):
        s = match_score("All The Things She Said (Machaki Remix)", "t.A.T.u.",
                        "All The Things She Said", ["t.A.T.u.", "Machaki"])
        self.assertGreater(s, 0.85)


if __name__ == "__main__":
    unittest.main()
