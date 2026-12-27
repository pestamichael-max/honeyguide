"""Honeyguide (GH-HONEYGUIDE-001): a personal crate-digging recommender.

Purpose
    To take the listening record preserved in a Google Takeout export and
    use it as a point of departure, not a destination: the apparatus walks
    outward from the listener's established taste through open similarity
    data, surfaces unfamiliar versions (remixes, VIPs, bootlegs, covers) of
    works already cherished, and collapses the multitude of reuploads of a
    single recording into one canonical identity.

Design (one module per stratum; each may be broken off and rebuilt alone)
    db         -- SQLite schema and ISO 8601 change log.
    normalize  -- title parsing, version-tag extraction, identity keys.
    ingest     -- Takeout ``watch-history.json`` -> plays and recordings.
    http       -- cached, rate-limited JSON fetcher (stdlib only).
    sources    -- Last.fm, ListenBrainz and MusicBrainz clients.
    graph      -- artist-similarity graph built by reciprocal-rank fusion.
    dig        -- personalized PageRank walk, obscurity bias, trails.
    versions   -- the "same flavour, new pressing" dig over works.
    spotify    -- PKCE authorization, track matching, playlist writing.
    cli        -- GNU-style command-line front end.

Sources
    See DESIGN-SPEC.md for the full bibliography of APIs consulted.
"""

__version__ = "0.1.0"
