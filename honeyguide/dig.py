"""The lateral dig: a restartable random walk away from familiar ground.

Purpose
    To rank artists the listener has never played by how strongly the
    similarity graph connects them to that history, tilted deliberately
    toward the obscure, and to explain every pick by the path that led
    to it.

Design
    Walk
        Personalized PageRank by power iteration.  At each step the walker
        either follows an edge (probability 1 - RESTART, choosing among
        outgoing edges in proportion to weight) or teleports back to a
        seed (probability RESTART, in proportion to seed weight).  RESTART
        is the depth dial: 0.5 keeps close to home; 0.1 digs far.
        Dangling mass (artists with no outgoing edges) is returned to the
        seeds, so probability is conserved.
    Obscurity
        score(v) = ppr(v) * (listeners(v) + 1) ** -BETA.  BETA = 0 is
        neutral; 0.35 (default) halves the advantage of an artist with
        ~7x the audience.  Unknown audiences take the median.
    Novelty
        Artists already in the history, already kept, or vetoed are
        excluded from output -- the dig never hands back what is known.
    Trail
        Dijkstra over cost -log(p(u->v)) from all seeds at once yields the
        single most probable route to each pick: "seed -> A -> B -> pick".
    Deep cuts
        For each chosen artist the track provider's list is read from rank
        DEEP_START, skipping its few most famous tracks and any work the
        listener has already heard.

Sources
    Page, Brin, Motwani & Winograd (1999), "The PageRank Citation
    Ranking", Stanford InfoLab 1999-66.
    Haveliwala (2002), "Topic-Sensitive PageRank", WWW '02.
    https://doi.org/10.1145/511446.511513
"""

import heapq
import json
import math
from collections import defaultdict

from . import db
from .graph import seeds as history_seeds
from .normalize import fold, parse_title


def load_graph(conn):
    """Return {src: [(dst, p)]} with each node's outgoing weights normalised."""
    adj = defaultdict(list)
    for src, dst, w in conn.execute("SELECT src, dst, weight FROM edges"):
        adj[src].append((dst, w))
    for src, out in adj.items():
        total = sum(w for _, w in out) or 1.0
        adj[src] = [(d, w / total) for d, w in out]
    return adj


def ppr(adj, seed_weights, restart=0.15, tol=1e-10, max_iter=200):
    """Personalized PageRank over ADJ teleporting to SEED_WEIGHTS.

    Returns {node: probability}; the probabilities sum to one.
    """
    total = sum(seed_weights.values()) or 1.0
    s = {k: v / total for k, v in seed_weights.items()}
    r = dict(s)
    for _ in range(max_iter):
        nxt = defaultdict(float)
        dangling = 0.0
        for u, mass in r.items():
            out = adj.get(u)
            if not out:
                dangling += mass
                continue
            for v, p in out:
                nxt[v] += (1 - restart) * mass * p
        # Teleport mass and dangling mass both return to the seeds,
        # apportioned by seed weight, so total probability stays at one.
        back = restart * sum(r.values()) + (1 - restart) * dangling
        for k, sv in s.items():
            nxt[k] += back * sv
        delta = sum(abs(nxt.get(k, 0) - r.get(k, 0))
                    for k in set(nxt) | set(r))
        r = dict(nxt)
        if delta < tol:
            break
    return r


def trails(adj, seed_keys):
    """Most probable path to every reachable node from any of SEED_KEYS.

    Returns {node: [seed, ..., node]}.
    """
    dist, prev = {}, {}
    heap = [(0.0, k) for k in seed_keys]
    for k in seed_keys:
        dist[k] = 0.0
    heapq.heapify(heap)
    while heap:
        d, u = heapq.heappop(heap)
        if d > dist.get(u, math.inf):
            continue
        for v, p in adj.get(u, ()):
            nd = d - math.log(p) if p > 0 else math.inf
            if nd < dist.get(v, math.inf):
                dist[v], prev[v] = nd, u
                heapq.heappush(heap, (nd, v))
    out = {}
    for node in dist:
        path, cur = [node], node
        while cur in prev:
            cur = prev[cur]
            path.append(cur)
        out[node] = path[::-1]
    return out


def dig(conn, restart=0.15, beta=0.35, limit=40, per_artist=2,
        deep_start=3, deep_end=25, listeners=None, tracks=None):
    """Run one lateral dig and store its picks; return (run_id, picks).

    LISTENERS(name) -> int|None and TRACKS(name) -> [(title, plays)] are
    optional providers (normally bound to Last.fm).  Without TRACKS the
    picks are artist-level, with an empty title.
    """
    seed_map = history_seeds(conn)
    weights = {k: w for k, (_, w) in seed_map.items()}
    adj = load_graph(conn)
    scores = ppr(adj, weights, restart=restart)

    vetoed = {s.split(":", 1)[1] for (s,) in conn.execute(
        "SELECT subject FROM verdicts WHERE subject LIKE 'artist:%'")}
    known = set(seed_map) | vetoed
    heard_works = {w for (w,) in conn.execute(
        "SELECT DISTINCT work_key FROM recordings")}
    names = dict(conn.execute("SELECT artist_key, name FROM artists"))
    aud = dict(conn.execute(
        "SELECT artist_key, listeners FROM artists WHERE listeners NOT NULL"))

    # Bound outside calls: fetch audiences only for the plausible head.
    head = [k for k in sorted(scores, key=lambda x: -scores[x])
            if k not in known][:limit * 4]
    if listeners:
        for k in head:
            if k not in aud:
                n = listeners(names.get(k, k))
                if n is not None:
                    aud[k] = n
                    conn.execute("UPDATE artists SET listeners = ?"
                                 " WHERE artist_key = ?", (n, k))
    median = sorted(aud.values())[len(aud) // 2] if aud else 1000

    ranked = sorted(
        head, key=lambda k: -scores[k] * (aud.get(k, median) + 1) ** -beta)
    paths = trails(adj, list(weights))

    run_id = db.utc_now_iso() + "/lateral"
    picks = []
    for k in ranked:
        if len(picks) >= limit * per_artist:
            break
        name = names.get(k, k)
        trail = [names.get(n, n) for n in paths.get(k, [k])]
        score = scores[k] * (aud.get(k, median) + 1) ** -beta
        chosen = []
        if tracks:
            for title, _ in tracks(name)[deep_start:deep_end]:
                if parse_title(title).work_key in heard_works:
                    continue
                chosen.append(title)
                if len(chosen) >= per_artist:
                    break
        for title in chosen or [""]:
            picks.append({"kind": "lateral", "artist": name, "title": title,
                          "score": score, "trail": trail})

    for i, p in enumerate(picks, start=1):
        conn.execute(
            "INSERT INTO picks (run_id, rank, kind, artist, title, score,"
            " trail) VALUES (?,?,?,?,?,?,?)",
            (run_id, i, p["kind"], p["artist"], p["title"], p["score"],
             json.dumps(p["trail"])))
    db.log_change(conn, "dig", "picks",
                  {"run_id": run_id, "restart": restart, "beta": beta,
                   "picks": len(picks)})
    conn.commit()
    return run_id, picks
