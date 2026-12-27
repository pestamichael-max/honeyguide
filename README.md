# Honeyguide

Finds music you have not heard, starting from your own YouTube and YouTube Music history. It looks for unfamiliar artists near the ones you play, and for new remixes and covers of songs you already like.

It needs Python 3.11 or later and no other packages.

## Try it

1. Export your history from [Google Takeout](https://takeout.google.com). Choose **JSON**; the default is HTML.
2. Run:

```sh
export LASTFM_API_KEY=...      # optional, but gives track names
python3 -m honeyguide ingest watch-history.json
python3 -m honeyguide review
python3 -m honeyguide expand --hops 1 --fanout 5
python3 -m honeyguide dig
python3 -m honeyguide versions
```

Run the tests with `python3 -m unittest discover -s tests`.

## Privacy

`honeyguide.db` holds your listening history and `spotify-token.json` holds a login. Git ignores both; do not share them. Artist names, and for `versions` song titles, are sent to the services you use.

## State

Version 0.1.0 has not been run on a full history. Last.fm and Spotify are untested. See [DESIGN-SPEC.md](DESIGN-SPEC.md) for the design and known limitations.
