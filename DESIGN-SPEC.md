# Honeyguide (GH-HONEYGUIDE-001) — Minimum Design Specification

*Revision 0.1.0 · 2026-12-08 · Griswold & Hamilton*

## 1. Purpose

Honeyguide is a private engine for crate digging. It is built on the listener's own record, not on the commercial assumptions of a streaming service. Two years of YouTube and YouTube Music history, taken from Google Takeout, serve as the point of departure. From there the engine digs in two directions:

* **Laterally:** toward artists the listener has never played, whom the open similarity data connects to their established taste. It deliberately leans toward the obscure.
* **Vertically:** toward new versions of works they already cherish. A remix, VIP, bootleg or cover that is "the same flavour but not the same" qualifies, as in the founding example: a 2026 Machaki remix of "All the Things She Said".

Spotify (from about March 2027) is only the turntable. It plays the result and has no say in what is picked.

## 2. Requirements (as stated by the listener)

| # | Requirement | Where it is met |
|---|---|---|
| R1 | Read the Google Takeout history covering the past two years. | `ingest.py` (`--months 24`) |
| R2 | A hybrid design leaning heavily toward open discovery: build on the history, do not recreate it. | `dig.py` novelty filter; `graph.py` |
| R3 | Find new realisations of familiar works. | `versions.py` |
| R4 | Reuploads of one recording count as one recording, regardless of channel or fractional differences in audio quality. | `normalize.py` key policy; `uploads` → `recordings` table |
| R5 | Avoid Pandora's failure mode, where the same few songs repeat forever. | Novelty filter; picks never repeat what is known |
| R6 | Output to Spotify playlists. | `spotify.py` |
| R7 | Components that can be taken apart and rebuilt independently. | One module per stratum, joined only through the database |

## 3. Decisions taken in the listener's absence (open to reversal)

1. **Similarity sources: both, merged.** Last.fm and ListenBrainz are combined by reciprocal-rank fusion, which uses only each source's ranking, never its raw scores. The two score on scales that cannot be compared. Fusion also rewards an artist that both sources vouch for. *To reverse:* run `expand --no-lastfm` or `expand --no-listenbrainz`.
2. **Identity from metadata, not from audio.** Takeout contains no audio, so audio fingerprinting is not possible at ingest. Because the keys come from parsed titles, differences in encoding cannot create a spurious new recording. *Possible later stage:* Chromaprint/AcoustID fingerprints over separately obtained audio, to merge recordings whose titles disagree.
3. **Remixers count as artists.** The named agent of a version (Machaki) becomes a starting point for the lateral dig. This connects the two digs.
4. **Pitch-shift versions are excluded by default.** Nightcore, sped-up and slowed versions are alterations, not new readings. *To reverse:* change `EXCLUDE_KINDS`.
5. **The standard library only.** No third-party packages are used, so the whole apparatus is auditable and can be installed on any host that has Python 3.11 or later.

## 4. Architecture

```
Takeout JSON ─► ingest ─► normalize ─► [recordings ◄─ uploads ◄─ plays]
                                              │
                    ┌─────────────────────────┴───────────────┐
                    ▼                                         ▼
     graph.expand (Last.fm ⊕ ListenBrainz, RRF)    versions_dig (MusicBrainz, Last.fm)
                    ▼                                         │
     dig (PPR walk · obscurity · novelty · trails)           │
                    └──────────────► picks ◄──────────────────┘
                                       ▼
                         spotify.export_run (March 2027)
                                       ▲
                        verdicts (keep/skip) feed seeds back
```

## 5. Key algorithms

* **Recording identity.** If every version in a title names an agent, the key is the base title plus the version signature, and the artist is left out, because promotional reuploads routinely omit the original artist. Otherwise the key includes the artist, so songs with a generic title such as "Intro" never collapse together.
* **Walk.** Personalized PageRank over the fused graph. The restart probability is the depth control: 0.15 by default, and lower values dig deeper.
* **Obscurity.** Scores are multiplied by (listeners + 1)^−β, with β = 0.35 by default.
* **Trails.** Dijkstra's algorithm over the cost −log p yields the most probable route to each pick. Every pick therefore carries its own explanation.
* **Version scoring.** Score = work weight × kind affinity × recency × obscurity × collision guard.

## 6. Interfaces

* **Command line:** `ingest`, `review`, `expand`, `dig`, `versions`, `picks`, `verdict`, `spotify-auth`, `spotify-export`. The program honours `--help` and `--version`, writes diagnostics in the form `honeyguide: message`, and exits with status 0, 1 or 2.
* **Environment:** `LASTFM_API_KEY` and `SPOTIFY_CLIENT_ID`. Secrets are never passed as arguments.

## 7. Constraints and preconditions

* **Takeout format.** The YouTube history must be exported as **JSON**. Takeout defaults to HTML.
* **MusicBrainz.** At most one request per second, with a descriptive User-Agent. Both are enforced in `http.py`.
* **Spotify (policy of February 2026).** The owner of the developer app must hold Premium, and Development Mode is limited to five users. Use `POST /me/playlists` and `POST /playlists/{id}/items`. Search returns at most 10 results.
* **Privacy.** Each outside service sees an artist name at most once per 30-day cache period. The cache stores no API keys.

## 8. Verification

* **Done:** twenty-four offline tests pass, covering parsing, deduplication of the founding example, ingest filters, fusion, conservation of probability in the walk, novelty, obscurity, trails, failed Last.fm lookups (with a stand-in service), version admission and version-safe Spotify matching. The command line was also tried by hand: ingest, review, `--version`, and an error message from `picks`.
* **Tried live on 2026-12-27, one artist each:** ListenBrainz Labs accepted `sources.LB_DEFAULT_ALGORITHM` and returned 100 artists. MusicBrainz artist and recording searches returned the expected shape, but only after several HTTP 503 (busy) replies.
* **Not yet verified:** Last.fm and Spotify, which need keys, and any full run on a real history.

  Run `expand --hops 1 --fanout 5` once before any full expansion.

## 9. Known limitations

* Busy services are not retried. When a Last.fm lookup fails, `dig` carries on without that artist's track titles or audience size and says so once at the end; after five failures in a row it stops asking.
* A missing or malformed Takeout file also gives an error trace, not a `honeyguide: message` diagnostic.
* A remix whose title carries no version note will be keyed as the original.
* A cover is admitted only when its title says "cover" or its credit names a known artist.
* Under a cold cache, Last.fm deep cuts cost one call per picked artist.
* The review queue has no user interface beyond the command line.

## 10. Sources

* Google Takeout: https://takeout.google.com
* Last.fm API: https://www.last.fm/api
* MusicBrainz API: https://musicbrainz.org/doc/MusicBrainz_API
* ListenBrainz Labs: https://labs.api.listenbrainz.org
* Spotify, February 2026 migration guide: https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide
* RFC 7636 (PKCE): https://www.rfc-editor.org/rfc/rfc7636
* Cormack et al. (2009), reciprocal rank fusion: https://doi.org/10.1145/1571941.1572114
* Haveliwala (2002), topic-sensitive PageRank: https://doi.org/10.1145/511446.511513
