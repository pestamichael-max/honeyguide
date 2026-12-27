"""Title anatomy: parsing, version extraction and canonical identity keys.

Purpose
    A single recording reaches YouTube many times over -- reposted by
    promotional channels, re-encoded at differing bitrates, retitled with
    "[HD]" or "(Official Audio)".  None of those accidents alters what the
    recording *is*.  This module dissects a raw title into its essential
    parts and mints two keys:

    work_key       the composition itself ("all the things she said"),
                   shared by the original, every remix and every cover;
    recording_key  one particular realisation of that work (the Machaki
                   remix), shared by every reupload of it, whatever the
                   channel or the audio quality.

    Because identity is derived from metadata alone, fractional
    differences in encoding can never mint a spurious new recording.

Design
    1. Strip the Takeout verb prefix ("Watched ").
    2. Harvest bracketed segments -- (), [], {} -- and a trailing
       " - X Remix" clause.  Each segment is classified as *noise*
       (discarded), *version* (kind + agent, e.g. remix by Machaki),
       *featuring* (credited guest) or *retained* (e.g. "(Part 2)").
    3. Split "Artist - Title" on the first dash-like separator; otherwise
       fall back on the channel (" - Topic" channels name the artist
       truthfully) or declare the artist unknown.
    4. Fold every string: Unicode NFKD, diacritics removed, casefolded,
       '&' rendered 'and', punctuation dropped, whitespace collapsed.

    Key policy (the crux of deduplication):
    * A version with a named agent (Machaki remix) is keyed WITHOUT the
      performing artist, because promotional reuploads routinely omit the
      original artist; the remixer plus the work suffices to identify it.
    * An unversioned recording, or a version lacking an agent ("(Remix)"),
      is keyed WITH the artist, lest every song called "Intro" collapse
      into one.  An unknown artist is written '?', which keeps such
      uploads apart until a resolver names the artist.

Sources
    Unicode Standard Annex #15, Normalization Forms:
        https://unicode.org/reports/tr15/
    MusicBrainz style guideline for titles and version notes, consulted
    for the taxonomy of version kinds:
        https://musicbrainz.org/doc/Style/Titles
"""

import re
import unicodedata
from dataclasses import dataclass, field

# Ordered: the first matching pattern names the kind.  Multi-word forms
# precede their single-word fragments ("radio edit" before "edit").
VERSION_KINDS = [
    ("original", r"original mix"),          # canonical; not a true version
    ("extended", r"extended (?:mix|version|edit)"),
    ("radio", r"radio (?:edit|mix|version)"),
    ("vip", r"\bvip\b"),
    ("bootleg", r"\bbootleg\b"),
    ("flip", r"\bflip\b"),
    ("mashup", r"\bmash[- ]?up\b"),
    ("rework", r"\bre-?work\b"),
    ("cover", r"\bcover\b"),
    ("nightcore", r"\bnightcore\b"),
    ("sped_up", r"\bsped[- ]?up\b|\bspeed[- ]?up\b"),
    ("slowed", r"\bslowed\b"),
    ("instrumental", r"\binstrumental\b"),
    ("acoustic", r"\bacoustic\b"),
    ("live", r"\blive\b"),
    ("remaster", r"\bremaster(?:ed)?\b"),
    ("remix", r"\bre-?mix\b|\brmx\b|\bmix\b"),
    ("edit", r"\bedit\b"),
]
_VERSION_RES = [(kind, re.compile(pat, re.I)) for kind, pat in VERSION_KINDS]

# Words describing the vessel, never the music.  A segment composed wholly
# of these (after removal) is discarded.
NOISE = re.compile(
    r"\b(?:official|music|video|audio|lyrics?|lyric|visuali[sz]er|hd|hq|4k|"
    r"1080p|720p|free|download|dl|out|now|premiere|explicit|clean|mv|m/v|"
    r"full|version|song|clip|high|quality|new|exclusive)\b",
    re.I)

FEAT = re.compile(r"\s*\b(?:feat\.?|ft\.?|featuring)\s+(.+)$", re.I)
SEGMENT = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
DASH = re.compile(r"\s+[-–—|~]\s+")
WATCHED = re.compile(r"^(?:Watched|Listened to)\s+", re.I)


def fold(text):
    """Reduce TEXT to a comparison form: NFKD, no marks, casefolded, terse.

    'Tatu'/'t.A.T.u.' and 'Beyoncé'/'Beyonce' fold alike; the result is
    meant for keys and similarity, never for display.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold().replace("&", " and ")
    # Dots inside initialisms (t.A.T.u.) are elided rather than spaced,
    # so the folded form keeps the name as one token.
    text = re.sub(r"(?<=\w)\.(?=\w)", "", text)
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


@dataclass
class Version:
    """One version annotation: KIND (e.g. 'remix') and AGENT (e.g. 'Machaki')."""
    kind: str
    agent: str = ""

    def signature(self):
        """Return 'kind:foldedagent', the unit from which version_sig is built."""
        return f"{self.kind}:{fold(self.agent)}"


@dataclass
class Parsed:
    """The dissected anatomy of one title."""
    raw: str
    artist: str = ""
    artist_source: str = "unknown"     # 'title' | 'topic' | 'subtitle' | 'unknown'
    base_title: str = ""
    featured: list = field(default_factory=list)
    versions: list = field(default_factory=list)
    noise: list = field(default_factory=list)

    @property
    def version_sig(self):
        """Sorted, ';'-joined version signatures; '' for an original."""
        return ";".join(sorted(v.signature() for v in self.versions))

    @property
    def work_key(self):
        """Key of the composition: the folded base title alone."""
        return "w:" + fold(self.base_title)

    @property
    def recording_key(self):
        """Key of this realisation of the work (see module policy)."""
        agented = self.versions and all(v.agent for v in self.versions)
        artist = "" if agented else (fold(self.artist) or "?")
        return f"r:{artist}|{fold(self.base_title)}|{self.version_sig}"


def classify_segment(segment):
    """Classify one bracketed SEGMENT.

    Returns a tuple (category, payload): ('version', Version),
    ('feat', name), ('noise', text) or ('keep', text).
    """
    text = segment.strip()
    if not text:
        return ("noise", text)
    m = re.match(r"^(?:feat\.?|ft\.?|featuring)\s+(.+)$", text, re.I)
    if m:
        return ("feat", m.group(1).strip())
    for kind, rx in _VERSION_RES:
        hit = rx.search(text)
        if hit:
            # The agent is what remains once the kind words are excised,
            # e.g. 'Machaki Remix' -> 'Machaki'; "Mike's VIP" -> "Mike's".
            agent = (text[:hit.start()] + text[hit.end():]).strip(" -:")
            agent = re.sub(r"['’]s$", "", agent)      # possessive only
            agent = NOISE.sub("", agent).strip(" -:")
            return ("version", Version(kind, agent))
    if not NOISE.sub("", text).strip(" -:/,.&+"):
        return ("noise", text)
    return ("keep", text)


def parse_title(raw, channel=""):
    """Dissect RAW (a Takeout title) uploaded by CHANNEL into a Parsed record."""
    p = Parsed(raw=raw)
    title = WATCHED.sub("", raw).strip()

    # Step 2a: bracketed segments, classified and excised.
    kept = []
    for seg in SEGMENT.findall(title):
        cat, payload = classify_segment(seg)
        if cat == "version":
            if payload.kind != "original":     # 'Original Mix' is the original
                p.versions.append(payload)
        elif cat == "feat":
            p.featured.append(payload)
        elif cat == "noise":
            p.noise.append(payload)
        else:
            kept.append(payload)
    title = SEGMENT.sub(" ", title)
    title = re.sub(r"\s+", " ", title).strip()

    # Step 2b: Spotify-style trailing clause, 'Song - Machaki Remix'.
    parts = DASH.split(title)
    if len(parts) >= 2:
        cat, payload = classify_segment(parts[-1])
        if cat == "version":
            if payload.kind != "original":
                p.versions.append(payload)
            parts = parts[:-1]

    # Step 3: artist attribution.
    if channel.endswith(" - Topic"):
        p.artist, p.artist_source = channel[:-len(" - Topic")], "topic"
        song = " - ".join(parts)
    elif len(parts) >= 2:
        p.artist, p.artist_source = parts[0], "title"
        song = " - ".join(parts[1:])
    else:
        song = parts[0] if parts else ""

    # Featured credits may also trail the artist or the song unbracketed.
    for attr in ("artist",):
        m = FEAT.search(p.artist)
        if m:
            p.featured.append(m.group(1).strip())
            p.artist = p.artist[:m.start()].strip()
    m = FEAT.search(song)
    if m:
        p.featured.append(m.group(1).strip())
        song = song[:m.start()].strip()

    if kept:                                   # e.g. '(Part 2)' is identity
        song = f"{song} ({', '.join(kept)})"
    p.base_title = song.strip(" -\"'")
    return p
