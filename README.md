<h1 align="center">Honeyguide</h1>

<p align="center"><strong>Find music you have not heard, starting from your own YouTube listening history</strong></p>

<p align="center">
  <a href="#licence"><img alt="Licence: Apache-2.0" src=".github/brand/badges/honeyguide-badge-licence.svg"></a>
  <a href="ChangeLog"><img alt="Version 0.1.1" src=".github/brand/badges/honeyguide-badge-version.svg"></a>
  <img alt="Language: Python" src=".github/brand/badges/honeyguide-badge-language.svg">
  <img alt="Status: alpha" src=".github/brand/badges/honeyguide-badge-status.svg">
  <a href="https://github.com/pestamichael-max/honeyguide/actions/workflows/check.yml"><img alt="Tests" src="https://github.com/pestamichael-max/honeyguide/actions/workflows/check.yml/badge.svg"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="DESIGN-SPEC.md">Design</a> ·
  <a href="ChangeLog">ChangeLog</a> ·
  <a href="https://github.com/pestamichael-max/honeyguide/issues">Issues</a>
</p>

> [!WARNING]
> **Alpha.** The tests pass on Python 3.11 and 3.12. It has not yet been run
> on a full listening history, and the Last.fm and Spotify connections are
> untested.

## What it is

Honeyguide is an engine for crate digging, built upon the listener's own
record rather than upon a streaming service's commercial assumptions. From a
YouTube and YouTube Music history exported through Google Takeout it digs in
two directions: laterally, toward artists you have never played whom open
similarity data connects to your taste, leaning deliberately toward the
obscure; and vertically, toward new versions of songs you already cherish, the
remix, VIP, bootleg or cover that is the same flavour but not the same.

### Highlights

- **Your history, not a platform's.** It starts from what you actually played.
- **Never the same few songs.** A novelty filter keeps what you already know
  out of the picks.
- **New versions of old favourites.** Remixes and covers are found, and their
  remixers become starting points for the next dig.
- **Two similarity sources, fairly merged.** Last.fm and ListenBrainz rankings
  are combined by reciprocal-rank fusion.
- **Standard library only.** No third-party packages, so the whole of it can
  be audited.

## Quickstart

> **One-click installer:** coming. A shared Griswold & Hamilton setup wizard is
> planned; until then, run it from source as below.

Requirements: Python 3.11 or later, and no other packages.

1. Export your history from [Google Takeout](https://takeout.google.com).
   Choose **JSON**; the default is HTML.
2. Run:

```sh
export LASTFM_API_KEY=...                  # optional; gives track names
python3 -m honeyguide ingest watch-history.json   # reads your history
python3 -m honeyguide review               # rules on borderline videos
python3 -m honeyguide expand --hops 1 --fanout 5  # builds the similarity graph
python3 -m honeyguide dig                  # picks unfamiliar artists and tracks
python3 -m honeyguide versions             # finds new versions of songs you like
```

## Using it

Each step reads and writes one local database, `honeyguide.db`, so any step
can be run again alone. `spotify-auth` and `spotify-export` send the picks to
a Spotify playlist; Spotify is the turntable only and has no say in what is
picked.

**Privacy.** `honeyguide.db` holds your listening history and
`spotify-token.json` holds a login. Git ignores both; do not share them.
Artist names, and for `versions` song titles, are sent to the services you
use.

## Known limitations

- Busy services are not retried. When a Last.fm lookup fails, `dig` carries on
  without that artist's track titles and says so once at the end; after five
  failures in a row it stops asking.
- A missing or malformed Takeout file gives an error trace rather than a plain
  message.
- A remix whose title carries no version note is keyed as the original.
- A cover is admitted only when its title says "cover" or its credit names a
  known artist.
- The review queue has no interface beyond the command line.

## Documentation

- **[Design](DESIGN-SPEC.md)**: requirements, decisions, algorithms and
  sources.
- **[ChangeLog](ChangeLog)**: every change, newest first.
- **Tests:** `python3 -m unittest discover -s tests` (24 tests, no network).

## Help and contributing

- **Bugs and questions:** open an [issue](https://github.com/pestamichael-max/honeyguide/issues).
  Please include your Python version and the version number.
- **Contributions:** we are not yet accepting outside pull requests while our
  contributor agreement is prepared. Issues and suggestions are welcome.

## Licence

Honeyguide is licensed under the [Apache License 2.0](LICENSE). You may use,
modify and redistribute it, commercially or not, provided the licence and the
[NOTICE](NOTICE) travel with it. Last.fm, ListenBrainz, MusicBrainz and
Spotify are separate services with their own terms.

---

<p align="center"><sub>Made by Griswold &amp; Hamilton</sub></p>
