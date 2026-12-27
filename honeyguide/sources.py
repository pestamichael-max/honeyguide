"""Outside oracles: Last.fm, ListenBrainz and MusicBrainz clients.

Purpose
    Thin, uniform adapters that turn each service's idiosyncratic JSON
    into plain Python tuples, so the graph and dig strata never touch a
    vendor's schema directly.  Should a service change or vanish, only its
    adapter need be rebuilt.

Design
    Every adapter method returns plain data and swallows nothing silently:
    malformed answers raise ``FetchError`` (from ``http``) or yield an empty
    list where the service legitimately has no data.

    LastFm.similar_artists     artist.getSimilar   -> [(name, match, mbid)]
    LastFm.listeners           artist.getInfo      -> int | None
    LastFm.top_tracks          artist.getTopTracks -> [(title, playcount)]
    LastFm.track_search        track.search        -> [(title, artist, listeners)]
    MusicBrainz.artist_mbid    /ws/2/artist search -> mbid | None
    MusicBrainz.recordings     /ws/2/recording search -> [dict]
    ListenBrainz.similar_artists  Labs similar-artists -> [(name, score, mbid)]

Sources
    Last.fm API: https://www.last.fm/api/show/artist.getSimilar,
        .../artist.getInfo, .../artist.getTopTracks, .../track.search
    MusicBrainz web service v2 and search syntax:
        https://musicbrainz.org/doc/MusicBrainz_API
        https://musicbrainz.org/doc/MusicBrainz_API/Search
    ListenBrainz Labs similar artists:
        https://labs.api.listenbrainz.org/similar-artists
    VERIFY BEFORE FIRST LIVE RUN: the Labs endpoint requires an
    ``algorithm`` parameter whose accepted value has changed over time;
    the default below is the one documented in 2025 and is exposed as a
    constructor argument precisely so it can be replaced without surgery.
"""

from urllib.parse import quote, urlencode

LASTFM_ROOT = "https://ws.audioscrobbler.com/2.0/"
MB_ROOT = "https://musicbrainz.org/ws/2/"
LB_LABS = "https://labs.api.listenbrainz.org/similar-artists/json"
LB_DEFAULT_ALGORITHM = (
    "session_based_days_7500_session_300_contribution_5_threshold_10"
    "_limit_100_filter_True_skip_30")


def _lucene(text):
    """Escape TEXT for a quoted Lucene phrase (MusicBrainz search)."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _as_list(obj):
    """Last.fm returns a bare object when a list has one member; normalise."""
    if obj is None:
        return []
    return obj if isinstance(obj, list) else [obj]


class LastFm:
    """Adapter for the Last.fm 2.0 API (requires a free API key)."""

    def __init__(self, fetcher, api_key):
        self.f = fetcher
        self.key = api_key

    def _call(self, method, **params):
        """Invoke METHOD with PARAMS and return decoded JSON."""
        q = urlencode({"method": method, "api_key": self.key,
                       "format": "json", "autocorrect": 1, **params})
        data = self.f.get_json(f"{LASTFM_ROOT}?{q}")
        if "error" in data:               # e.g. 6 = artist not found
            return {}
        return data

    def similar_artists(self, name, limit=100):
        """Artists similar to NAME as (name, match 0..1, mbid-or-None)."""
        d = self._call("artist.getsimilar", artist=name, limit=limit)
        return [(a["name"], float(a.get("match", 0)), a.get("mbid") or None)
                for a in _as_list(d.get("similarartists", {}).get("artist"))]

    def listeners(self, name):
        """Total Last.fm listener count for NAME, or None if unknown."""
        d = self._call("artist.getinfo", artist=name)
        try:
            return int(d["artist"]["stats"]["listeners"])
        except (KeyError, TypeError, ValueError):
            return None

    def top_tracks(self, name, limit=50):
        """NAME's tracks in descending popularity as (title, playcount)."""
        d = self._call("artist.gettoptracks", artist=name, limit=limit)
        return [(t["name"], int(t.get("playcount", 0)))
                for t in _as_list(d.get("toptracks", {}).get("track"))]

    def track_search(self, query, limit=50):
        """Free-text track search as (title, artist, listeners)."""
        d = self._call("track.search", track=query, limit=limit)
        matches = d.get("results", {}).get("trackmatches", {})
        return [(t["name"], t.get("artist", ""), int(t.get("listeners", 0)))
                for t in _as_list(matches.get("track"))]


class MusicBrainz:
    """Adapter for the MusicBrainz v2 web service (no key; 1 req/s)."""

    def __init__(self, fetcher):
        self.f = fetcher

    def artist_mbid(self, name, min_score=90):
        """Best-matching artist MBID for NAME, if its search score >= MIN_SCORE."""
        q = quote(f'artist:"{_lucene(name)}"')
        d = self.f.get_json(f"{MB_ROOT}artist?query={q}&fmt=json&limit=3")
        for a in d.get("artists", []):
            if int(a.get("score", 0)) >= min_score:
                return a["id"]
        return None

    def recordings(self, title, limit=100):
        """Recordings whose title matches TITLE, as dicts.

        Each dict carries title, artist (joined credit), mbid,
        first_release_date ('' if unknown) and disambiguation.
        """
        q = quote(f'recording:"{_lucene(title)}"')
        d = self.f.get_json(
            f"{MB_ROOT}recording?query={q}&fmt=json&limit={limit}")
        out = []
        for r in d.get("recordings", []):
            credit = "".join(c.get("name", "") + c.get("joinphrase", "")
                             for c in r.get("artist-credit", []))
            out.append({"title": r.get("title", ""), "artist": credit,
                        "mbid": r.get("id"),
                        "first_release_date": r.get("first-release-date", ""),
                        "disambiguation": r.get("disambiguation", "")})
        return out


class ListenBrainz:
    """Adapter for the ListenBrainz Labs similar-artists dataset."""

    def __init__(self, fetcher, algorithm=LB_DEFAULT_ALGORITHM):
        self.f = fetcher
        self.algorithm = algorithm

    def similar_artists(self, mbid):
        """Artists similar to MBID as (name, raw score, mbid).

        Raw scores are counts on an unbounded scale; the graph stratum
        uses only their rank order, never their magnitude.
        """
        q = urlencode({"artist_mbids": mbid, "algorithm": self.algorithm})
        d = self.f.get_json(f"{LB_LABS}?{q}")
        # The Labs API has answered both a bare list and a list wrapped in
        # {"data": [...]} over its history; accept either.
        rows = d.get("data", d) if isinstance(d, dict) else d
        out = []
        for r in rows or []:
            if r.get("artist_mbid") == mbid:
                continue                    # the seed itself
            out.append((r.get("name", ""), float(r.get("score", 0)),
                        r.get("artist_mbid")))
        out.sort(key=lambda t: -t[1])
        return out
