"""Spotify output stratum: PKCE authorization, matching, playlist writing.

Purpose
    Spotify is the turntable, not the oracle: this module only finds each
    pick in Spotify's catalogue and writes the result to a private
    playlist.  Nothing here influences what is picked.

Design
    Authorization
        OAuth 2.0 Authorization Code with PKCE (RFC 7636): no client secret
        is stored.  The redirect is caught by a one-shot HTTP listener on
        the loopback address 127.0.0.1, which Spotify accepts for local
        development.  Tokens are written to a file with mode 0600.
    Matching
        Each candidate returned by /v1/search (limit 10, the 2026 maximum
        for Development Mode) is parsed by ``normalize.parse_title``.  A
        candidate whose version signature differs from the pick's is
        rejected outright -- the Machaki remix must never be "matched" to
        the original.  Survivors are scored
            0.6 * title_similarity + 0.4 * artist_similarity
        (difflib ratio on folded strings).  Below ACCEPT the pick is left
        unmatched for review rather than guessed.
    Writing
        POST /v1/me/playlists, then POST /v1/playlists/{id}/items in
        batches of 100.  HTTP 429 is honoured via Retry-After.

    PRECONDITION (Feb 2026 policy): the owner of the Spotify developer app
    must hold an active Premium subscription, and Development Mode apps
    are limited to five users.

Sources
    RFC 7636, Proof Key for Code Exchange: https://www.rfc-editor.org/rfc/rfc7636
    Spotify Authorization Code with PKCE:
        https://developer.spotify.com/documentation/web-api/tutorials/code-pkce-flow
    Spotify February 2026 migration guide (endpoint and limit changes):
        https://developer.spotify.com/documentation/web-api/tutorials/february-2026-migration-guide
"""

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.error
import urllib.request
import webbrowser
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

from .normalize import fold, parse_title

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
REDIRECT = "http://127.0.0.1:8888/callback"
SCOPES = "playlist-modify-private playlist-modify-public"
ACCEPT = 0.85
SEARCH_LIMIT = 10


# ---------------------------------------------------------------- matching

def similarity(a, b):
    """Return difflib's ratio between the folded forms of A and B."""
    return SequenceMatcher(None, fold(a), fold(b)).ratio()


def match_score(pick_title, pick_artist, cand_name, cand_artists):
    """Score a Spotify candidate against a pick; 0.0 means rejected.

    PICK_TITLE and CAND_NAME are full titles (version notes included);
    CAND_ARTISTS is the list of credited artist names.
    """
    want = parse_title(pick_title)
    got = parse_title(cand_name)
    if want.version_sig != got.version_sig:
        # Spotify often credits the remixer as an artist rather than in
        # the title; accept if the missing agent is among the artists.
        agents = {fold(v.agent) for v in want.versions if v.agent}
        credited = {fold(a) for a in cand_artists}
        if not (want.versions and not got.versions and agents <= credited
                and agents):
            return 0.0
    title = similarity(want.base_title, got.base_title)
    if pick_artist:
        artist = max((similarity(pick_artist, a) for a in cand_artists),
                     default=0.0)
    else:
        artist = 1.0                      # unknown artist: title must carry it
    return 0.6 * title + 0.4 * artist


# ----------------------------------------------------------- authorization

def _pkce_pair():
    """Return (verifier, S256 challenge) per RFC 7636 section 4."""
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _catch_code(port=8888):
    """Serve one request on 127.0.0.1:PORT and return its 'code' parameter."""
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):                  # noqa: N802 (stdlib signature)
            q = parse_qs(urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"Honeyguide: authorized. You may close this tab.")

        def log_message(self, *args):      # silence stdlib logging
            pass

    HTTPServer(("127.0.0.1", port), Handler).handle_request()
    if "error" in result:
        raise RuntimeError(f"authorization refused: {result['error']}")
    return result["code"]


def _post_form(url, fields):
    """POST FIELDS as x-www-form-urlencoded; return decoded JSON."""
    req = urllib.request.Request(
        url, data=urlencode(fields).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def authorize(client_id, token_path):
    """Run the PKCE flow interactively and save tokens to TOKEN_PATH."""
    verifier, challenge = _pkce_pair()
    url = AUTH_URL + "?" + urlencode({
        "client_id": client_id, "response_type": "code",
        "redirect_uri": REDIRECT, "code_challenge_method": "S256",
        "code_challenge": challenge, "scope": SCOPES})
    print(f"honeyguide: open this URL to authorize:\n{url}")
    webbrowser.open(url)
    code = _catch_code()
    tok = _post_form(TOKEN_URL, {
        "grant_type": "authorization_code", "code": code,
        "redirect_uri": REDIRECT, "client_id": client_id,
        "code_verifier": verifier})
    _save_token(tok, token_path)
    return tok


def _save_token(tok, path):
    """Persist TOK with an absolute expiry, readable by the owner only."""
    tok["expires_at"] = time.time() + tok.get("expires_in", 3600) - 60
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(tok, fh)


def access_token(client_id, token_path):
    """Return a valid access token, refreshing it when expired."""
    with open(token_path) as fh:
        tok = json.load(fh)
    if time.time() < tok.get("expires_at", 0):
        return tok["access_token"]
    new = _post_form(TOKEN_URL, {"grant_type": "refresh_token",
                                 "refresh_token": tok["refresh_token"],
                                 "client_id": client_id})
    new.setdefault("refresh_token", tok["refresh_token"])
    _save_token(new, token_path)
    return new["access_token"]


# ------------------------------------------------------------------ client

class Client:
    """Minimal Web API client covering search and playlist writing."""

    def __init__(self, token):
        self.token = token

    def _req(self, method, path, body=None):
        """Issue one API request, honouring 429 Retry-After."""
        data = json.dumps(body).encode() if body is not None else None
        while True:
            req = urllib.request.Request(
                API + path, data=data, method=method,
                headers={"Authorization": f"Bearer {self.token}",
                         "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                if exc.code == 429:
                    time.sleep(int(exc.headers.get("Retry-After", "5")) + 1)
                    continue
                raise

    def find(self, title, artist):
        """Return (uri, score) of the best match for a pick, or (None, best)."""
        p = parse_title(title)
        agents = " ".join(v.agent for v in p.versions if v.agent)
        q = f'track:"{p.base_title}"' + (f' artist:"{artist}"' if artist else "")
        best_uri, best = None, 0.0
        for query in (q, f"{p.base_title} {agents}".strip()):
            res = self._req("GET", "/search?" + urlencode(
                {"q": query, "type": "track", "limit": SEARCH_LIMIT}))
            for t in res.get("tracks", {}).get("items", []):
                s = match_score(title, artist, t["name"],
                                [a["name"] for a in t.get("artists", [])])
                if s > best:
                    best_uri, best = t["uri"], s
            if best >= ACCEPT:
                break
        return (best_uri if best >= ACCEPT else None), best

    def write_playlist(self, name, uris, description=""):
        """Create a private playlist NAME holding URIS; return its id."""
        pl = self._req("POST", "/me/playlists",
                       {"name": name, "public": False,
                        "description": description})
        for i in range(0, len(uris), 100):
            self._req("POST", f"/playlists/{pl['id']}/items",
                      {"uris": uris[i:i + 100]})
        return pl["id"]


def export_run(conn, client, run_id, name):
    """Match every pick of RUN_ID and write the matched ones to playlist NAME.

    Returns (playlist_id, matched, unmatched).  Unmatched picks keep a
    NULL spotify_uri for later review.
    """
    uris, unmatched = [], 0
    rows = conn.execute("SELECT rank, artist, title FROM picks"
                        " WHERE run_id = ? AND title != '' ORDER BY rank",
                        (run_id,)).fetchall()
    for rank, artist, title in rows:
        uri, _ = client.find(title, artist)
        if uri:
            uris.append(uri)
            conn.execute("UPDATE picks SET spotify_uri = ? WHERE run_id = ?"
                         " AND rank = ?", (uri, run_id, rank))
        else:
            unmatched += 1
    uris = list(dict.fromkeys(uris))          # one copy of each track
    pid = client.write_playlist(name, uris, f"Honeyguide run {run_id}")
    conn.commit()
    return pid, len(uris), unmatched
