import json
import sqlite3
from collections import Counter, defaultdict

from .providers import expand_seed_artists, hydrate_candidate_tracks

LANES_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sonic_lanes (
    lane_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    subtitle TEXT DEFAULT '',
    color TEXT DEFAULT '#f59e0b',
    sort_order INTEGER DEFAULT 0,
    anchors_json TEXT DEFAULT '[]',
    keywords_json TEXT DEFAULT '[]',
    user_renamed INTEGER DEFAULT 0
);
"""

# Universal Genre Worlds spanning all styles of music (used to bootstrap dynamic personal Sonic Lanes)
GENRE_WORLDS = [
    {
        "id": "hiphop_rap",
        "name": "Hip-Hop, Rap & Beats",
        "subtitle": "Lyrical flow, boom-bap, trap & beatcraft",
        "color": "#f59e0b",
        "keywords": ("hip-hop", "hip hop", "rap", "trap", "drill", "boom bap", "grime"),
    },
    {
        "id": "rnb_soul_funk",
        "name": "R&B, Neo-Soul & Funk",
        "subtitle": "Velvet vocals, pocket grooves & modern soul",
        "color": "#ec4899",
        "keywords": ("r&b", "soul", "neo-soul", "funk", "motown", "quiet storm", "gospel"),
    },
    {
        "id": "electronic_dance",
        "name": "Electronic, House & Synth",
        "subtitle": "Club pulse, synthwave, techno & atmospheric electronica",
        "color": "#06b6d4",
        "keywords": ("electronic", "dance", "house", "techno", "edm", "trance", "synth", "drum & bass", "dubstep", "idm", "downtempo"),
    },
    {
        "id": "indie_alternative",
        "name": "Indie, Alt-Rock & Post-Punk",
        "subtitle": "Left-of-center hooks, dream-pop, grunge & indie craft",
        "color": "#8b5cf6",
        "keywords": ("alternative", "indie", "shoegaze", "dream pop", "post-punk", "new wave", "grunge", "britpop", "emo"),
    },
    {
        "id": "pop_modern",
        "name": "Pop, Synth-Pop & Hooks",
        "subtitle": "Melodic songwriting, bright production & infectious choruses",
        "color": "#f43f5e",
        "keywords": ("pop", "k-pop", "electropop", "dance-pop", "adult contemporary", "teen pop"),
    },
    {
        "id": "country_folk_americana",
        "name": "Country, Folk & Americana",
        "subtitle": "Acoustic storytelling, outlaw grit & roots harmony",
        "color": "#eab308",
        "keywords": ("country", "americana", "folk", "singer/songwriter", "singer-songwriter", "bluegrass", "roots", "acoustic"),
    },
    {
        "id": "rock_classic_hard",
        "name": "Classic, Hard & Roots Rock",
        "subtitle": "Guitar-driven anthems, arena swagger & timeless rock",
        "color": "#ef4444",
        "keywords": ("hard rock", "classic rock", "arena rock", "southern rock", "psychedelic", "garage rock", "glam", "rock"),
    },
    {
        "id": "metal_punk_heavy",
        "name": "Metal, Punk & Heavy",
        "subtitle": "High-gain riffing, speed, hardcore & heavy underground",
        "color": "#10b981",
        "keywords": ("metal", "heavy metal", "thrash", "doom", "stoner", "death", "black metal", "metalcore", "hardcore", "punk"),
    },
    {
        "id": "jazz_blues_inst",
        "name": "Jazz, Blues & Instrumental",
        "subtitle": "Improvisation, virtuoso leads & expressive dynamics",
        "color": "#3b82f6",
        "keywords": ("jazz", "blues", "fusion", "bossa", "bebop", "swing", "instrumental"),
    },
    {
        "id": "latin_afro_global",
        "name": "Latin, Afrobeats & Global",
        "subtitle": " Urbano, salsa, afrobeats & borderless rhythm",
        "color": "#f97316",
        "keywords": ("latin", "urbano", "reggaeton", "salsa", "bachata", "regional mexicano", "afrobeats", "afropop", "world", "brazilian", "mpb"),
    },
    {
        "id": "classical_ambient_score",
        "name": "Classical, Ambient & Cinematic",
        "subtitle": "Orchestral depth, neoclassical piano & film scores",
        "color": "#6366f1",
        "keywords": ("classical", "ambient", "soundtrack", "score", "orchestral", "piano", "new age", "minimalism", "opera"),
    },
    {
        "id": "reggae_dub_ska",
        "name": "Reggae, Dub & Ska",
        "subtitle": "Island basslines, dub echo & offbeat skank",
        "color": "#22c55e",
        "keywords": ("reggae", "dub", "dancehall", "ska", "rocksteady"),
    },
]

SUBSPLIT_PALETTE = ("#f59e0b", "#ef4444", "#10b981", "#3b82f6", "#8b5cf6", "#ec4899", "#06b6d4")


def ensure_lanes_schema(conn: sqlite3.Connection):
    conn.executescript(LANES_SCHEMA_SQL)


def _match_world_id(genre_str: str) -> str:
    g = (genre_str or "").strip().lower()
    if not g:
        return ""
    # Check specific genres before generic 'rock' or 'pop'
    priority_order = [
        "hiphop_rap", "rnb_soul_funk", "electronic_dance", "country_folk_americana",
        "metal_punk_heavy", "jazz_blues_inst", "latin_afro_global",
        "classical_ambient_score", "reggae_dub_ska", "indie_alternative",
        "rock_classic_hard", "pop_modern",
    ]
    world_by_id = {w["id"]: w for w in GENRE_WORLDS}
    for wid in priority_order:
        w = world_by_id[wid]
        if any(kw in g for kw in w["keywords"]):
            return wid
    return ""


def get_sonic_lanes(db_path: str) -> list[dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_lanes_schema(conn)
    rows = conn.execute("SELECT * FROM sonic_lanes ORDER BY sort_order ASC, lane_id ASC").fetchall()
    conn.close()

    if not rows:
        return []

    out = []
    for r in rows:
        out.append({
            "id": r["lane_id"],
            "name": r["name"],
            "subtitle": r["subtitle"],
            "color": r["color"],
            "anchors": set(json.loads(r["anchors_json"] or "[]")),
            "genre_keywords": tuple(json.loads(r["keywords_json"] or "[]")),
            "user_renamed": int(r["user_renamed"] or 0),
        })
    return out


def rename_sonic_lane(db_path: str, lane_id: str, new_name: str) -> bool:
    clean = (new_name or "").strip()[:64]
    if not lane_id or not clean:
        return False
    conn = sqlite3.connect(db_path)
    ensure_lanes_schema(conn)
    conn.execute(
        "UPDATE sonic_lanes SET name = ?, user_renamed = 1 WHERE lane_id = ?",
        (clean, lane_id),
    )
    conn.commit()
    conn.close()
    return True


def build_anchor_map(db_path: str | None = None, conn: sqlite3.Connection | None = None) -> dict[str, str]:
    close_after = False
    if conn is None and db_path:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        close_after = True
    if conn is None:
        return {}
    ensure_lanes_schema(conn)
    rows = conn.execute("SELECT lane_id, anchors_json FROM sonic_lanes").fetchall()
    amap = {}
    for r in rows:
        lid = r[0]
        for ak in json.loads(r[1] or "[]"):
            amap[ak] = lid
    if close_after:
        conn.close()
    return amap


def _subsplit_dominant_world(
    world_meta: dict,
    member_artists: list[dict],
    adj: dict[str, list[tuple[str, float]]],
    n_splits: int = 2,
) -> list[dict]:
    """
    When a listener has a deep library concentrated in one broad world (e.g. 75% Rock/Metal or 75% Hip-Hop),
    automatically split it along its artist co-occurrence & related-artist graph into distinct Sonic Lanes!
    """
    sorted_members = sorted(member_artists, key=lambda x: x["affinity_score"], reverse=True)
    member_set = {m["artist_key"] for m in sorted_members}
    if len(sorted_members) < 6 or n_splits <= 1:
        return [world_meta]

    # Pick maximally separated high-affinity medoid seeds inside this world
    medoids = [sorted_members[0]]
    for cand in sorted_members[1:40]:
        if len(medoids) >= n_splits:
            break
        cak = cand["artist_key"]
        nbr_weights = dict(adj.get(cak, []))
        # Prefer a strong artist that isn't tightly co-occurring with already chosen medoids
        max_link = max((nbr_weights.get(m["artist_key"], 0.0) for m in medoids), default=0.0)
        if max_link < 1.2:
            medoids.append(cand)

    while len(medoids) < n_splits and len(medoids) < len(sorted_members):
        for cand in sorted_members:
            if all(cand["artist_key"] != m["artist_key"] for m in medoids):
                medoids.append(cand)
                break

    if len(medoids) <= 1:
        return [world_meta]

    clusters = {i: [medoids[i]["artist_key"]] for i in range(len(medoids))}
    assigned = {medoids[i]["artist_key"]: i for i in range(len(medoids))}

    # 3-pass balanced graph affinity assignment
    for _ in range(3):
        for m in sorted_members:
            ak = m["artist_key"]
            if ak in {md["artist_key"] for md in medoids}:
                continue
            scores = [0.0] * len(medoids)
            for nbr, w in adj.get(ak, []):
                if nbr in member_set and nbr in assigned:
                    c_idx = assigned[nbr]
                    # Mild size-balancing denominator so one giant cluster doesn't swallow all sub-styles
                    size_pen = 1.0 + 0.04 * len(clusters[c_idx])
                    scores[c_idx] += w / size_pen
            if max(scores) > 0:
                best_i = max(range(len(medoids)), key=lambda idx: scores[idx])
            else:
                best_i = min(range(len(medoids)), key=lambda idx: len(clusters[idx]))
            prev = assigned.get(ak)
            if prev is not None and prev != best_i and ak in clusters[prev]:
                clusters[prev].remove(ak)
            if ak not in clusters[best_i]:
                clusters[best_i].append(ak)
            assigned[ak] = best_i

    meta_by_ak = {m["artist_key"]: m for m in sorted_members}
    sub_lanes = []
    for idx, c_keys in clusters.items():
        if len(c_keys) < 2:
            continue
        c_members = sorted([meta_by_ak[k] for k in c_keys if k in meta_by_ak], key=lambda x: x["affinity_score"], reverse=True)
        top_names = [m["display_name"] for m in c_members[:2]]
        # Check most distinctive specific genre tag inside this sub-cluster
        g_counts = Counter(m["genre"].strip() for m in c_members if m["genre"].strip())
        sub_genre = g_counts.most_common(1)[0][0] if g_counts else world_meta["name"].split(",")[0]
        lead_str = " & ".join(top_names)
        sub_lanes.append({
            "id": f"{world_meta['id']}_{idx + 1}",
            "name": f"{sub_genre} · {lead_str}" if lead_str else sub_genre,
            "subtitle": f"Anchored by {', '.join(m['display_name'] for m in c_members[:4])}",
            "color": SUBSPLIT_PALETTE[idx % len(SUBSPLIT_PALETTE)],
            "keywords": world_meta["keywords"],
            "members": c_members,
        })

    return sub_lanes if len(sub_lanes) >= 2 else [world_meta]


def assign_sonic_lanes(db_path: str) -> dict:
    """
    Dynamically discover and assign 3-7 custom Sonic Lanes tailored to THIS user's musical taste,
    across any genres on Earth (Hip-Hop, Country, Indie, Electronic, Pop, Jazz, Latin, Rock, Metal, etc.).
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_lanes_schema(conn)

    artists = [
        dict(r)
        for r in conn.execute(
            "SELECT artist_key, display_name, primary_genre, affinity_score, total_effective_plays, is_rejected FROM artists"
        ).fetchall()
    ]
    if not artists:
        conn.close()
        return {}

    # Preserve custom lane names if user manually renamed any lane
    existing_renames = {
        r["lane_id"]: r["name"]
        for r in conn.execute("SELECT lane_id, name FROM sonic_lanes WHERE user_renamed = 1").fetchall()
    }

    # Hydrate external related-artist graph & iTunes genres for top un-genred artists (essential for manual onboarding & Spotify-only imports!)
    active_top = [a for a in sorted(artists, key=lambda x: x["affinity_score"], reverse=True) if not a["is_rejected"]][:36]
    missing_genre_top = [a for a in active_top if not (a["primary_genre"] or "").strip()][:28]
    conn.close()

    if active_top:
        try:
            expand_seed_artists(db_path, [(a["artist_key"], a["display_name"]) for a in active_top[:24]], max_workers=8)
        except Exception:
            pass
    if missing_genre_top:
        try:
            hydrate_candidate_tracks(db_path, [(a["artist_key"], a["display_name"], 0) for a in missing_genre_top], max_workers=6)
        except Exception:
            pass

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    ext_genres = {
        r["artist_key"]: (r["itunes_genre"] or "")
        for r in conn.execute("SELECT artist_key, itunes_genre FROM external_artists WHERE itunes_genre != ''").fetchall()
    }

    # Build combined adjacency graph from playlist/session cooccurrence + Deezer related-artist links!
    adj = defaultdict(list)
    for e in conn.execute("SELECT artist_a, artist_b, weight FROM cooccurrence"):
        adj[e["artist_a"]].append((e["artist_b"], float(e["weight"])))
        adj[e["artist_b"]].append((e["artist_a"], float(e["weight"])))

    known_set = {a["artist_key"] for a in artists}
    for er in conn.execute("SELECT seed_artist_key, related_artist_key, similarity FROM external_relations"):
        sa, ra, sim = er["seed_artist_key"], er["related_artist_key"], float(er["similarity"])
        if sa in known_set and ra in known_set:
            adj[sa].append((ra, sim * 1.35))
            adj[ra].append((sa, sim * 1.35))

    # Pass 1: Assign known genres to Universal Genre Worlds
    world_by_artist = {}
    for a in artists:
        ak = a["artist_key"]
        g = (a["primary_genre"] or ext_genres.get(ak) or "").strip()
        a["genre"] = g
        if g and not a["primary_genre"]:
            conn.execute("UPDATE artists SET primary_genre = ? WHERE artist_key = ?", (g, ak))
        wid = _match_world_id(g)
        if wid:
            world_by_artist[ak] = wid

    # Pass 2: Graph propagation for artists with blank/ambiguous genre tags
    for _ in range(3):
        updates = {}
        for a in artists:
            ak = a["artist_key"]
            if ak in world_by_artist:
                continue
            votes = defaultdict(float)
            for nbr, w in adj.get(ak, []):
                if nbr in world_by_artist:
                    votes[world_by_artist[nbr]] += w
            if votes:
                updates[ak] = max(votes.items(), key=lambda kv: kv[1])[0]
        world_by_artist.update(updates)

    # Fallback for isolated un-tagged artists -> assign to user's largest world (or indie_alternative)
    if world_by_artist:
        top_default_world = Counter(world_by_artist.values()).most_common(1)[0][0]
    else:
        top_default_world = "indie_alternative"
    for a in artists:
        if a["artist_key"] not in world_by_artist:
            world_by_artist[a["artist_key"]] = top_default_world

    # Group non-rejected artists by world and measure listening weight share
    world_meta_map = {w["id"]: w for w in GENRE_WORLDS}
    by_world = defaultdict(list)
    world_weight = defaultdict(float)
    for a in artists:
        wid = world_by_artist[a["artist_key"]]
        by_world[wid].append(a)
        if not a["is_rejected"]:
            world_weight[wid] += max(1.0, float(a["total_effective_plays"] or 1.0))

    total_w = sum(world_weight.values()) or 1.0
    ranked_worlds = sorted(world_weight.items(), key=lambda kv: kv[1], reverse=True)

    # Build final 3-7 personalized Sonic Lanes (sub-splitting any single dominant world >= 40% share!)
    final_lanes = []
    assigned_final = {}

    for wid, w_val in ranked_worlds:
        share = w_val / total_w
        members = [m for m in by_world[wid] if not m["is_rejected"]]
        if not members:
            continue
        w_meta = world_meta_map[wid]

        if share >= 0.65 and len(members) >= 9:
            n_sp = 3 if len(members) >= 15 else 2
            splits = _subsplit_dominant_world(w_meta, members, adj, n_splits=n_sp)
        elif share >= 0.38 and len(members) >= 8 and len(ranked_worlds) <= 3:
            splits = _subsplit_dominant_world(w_meta, members, adj, n_splits=2)
        else:
            splits = [{**w_meta, "members": sorted(members, key=lambda x: x["affinity_score"], reverse=True)}]

        for sp in splits:
            if "members" not in sp:
                sp["members"] = sorted(members, key=lambda x: x["affinity_score"], reverse=True)
            final_lanes.append(sp)

    # Cap at 6 primary lanes; roll tiny tail worlds into a 7th 'Eclectic & Crossover' lane if > 6
    if len(final_lanes) > 6:
        kept = final_lanes[:5]
        tail_members = []
        tail_kws = []
        for tl in final_lanes[5:]:
            tail_members.extend(tl["members"])
            tail_kws.extend(tl["keywords"])
        tail_members.sort(key=lambda x: x["affinity_score"], reverse=True)
        kept.append({
            "id": "eclectic_crossover",
            "name": "Eclectic & Genre Outliers",
            "subtitle": f"Anchored by {', '.join(m['display_name'] for m in tail_members[:4])}",
            "color": "#8b5cf6",
            "keywords": tuple(dict.fromkeys(tail_kws)),
            "members": tail_members,
        })
        final_lanes = kept

    # Persist sonic_lanes and update every artist's cluster_id
    conn.execute("DELETE FROM sonic_lanes")
    palette = ("#f59e0b", "#ef4444", "#10b981", "#3b82f6", "#ec4899", "#8b5cf6", "#06b6d4")

    for idx, fl in enumerate(final_lanes):
        lid = fl["id"]
        c_members = fl["members"]
        anchors = [m["artist_key"] for m in c_members[:28]]
        top_sub = ", ".join(m["display_name"] for m in c_members[:4])
        subtitle = fl.get("subtitle") or (f"Anchored by {top_sub}" if top_sub else "")
        lane_name = existing_renames.get(lid) or fl["name"]
        was_renamed = 1 if lid in existing_renames else 0
        color = palette[idx % len(palette)]

        conn.execute(
            """
            INSERT INTO sonic_lanes (lane_id, name, subtitle, color, sort_order, anchors_json, keywords_json, user_renamed)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                lid,
                lane_name,
                subtitle,
                color,
                idx,
                json.dumps(anchors),
                json.dumps(list(fl.get("keywords") or ())),
                was_renamed,
            ),
        )
        for m in c_members:
            assigned_final[m["artist_key"]] = lid

    # Assign any rejected or straggler artists to closest lane
    fallback_lid = final_lanes[0]["id"] if final_lanes else "other"
    for a in artists:
        ak = a["artist_key"]
        if ak not in assigned_final:
            wid = world_by_artist.get(ak, "")
            match = next((fl["id"] for fl in final_lanes if fl["id"].startswith(wid)), fallback_lid)
            assigned_final[ak] = match

    conn.executemany(
        "UPDATE artists SET cluster_id = ? WHERE artist_key = ?",
        [(lid, ak) for ak, lid in assigned_final.items()],
    )
    conn.commit()

    counts = Counter(assigned_final.values())
    conn.close()
    return dict(counts)


def infer_external_artist_lane(conn: sqlite3.Connection, artist_key: str, fallback_lane: str = "all") -> str:
    """Determine a discovered artist's true Sonic Lane using the user's dynamic lanes."""
    ensure_lanes_schema(conn)
    anchor_map = build_anchor_map(conn=conn)
    if artist_key in anchor_map:
        return anchor_map[artist_key]

    known = conn.execute("SELECT cluster_id FROM artists WHERE artist_key = ?", (artist_key,)).fetchone()
    if known and known[0] and known[0] != "other":
        return known[0]

    votes = defaultdict(float)
    rows = conn.execute(
        """
        SELECT er.seed_artist_key AS nbr, er.similarity AS sim
        FROM external_relations er WHERE er.related_artist_key = ?
        UNION ALL
        SELECT er.related_artist_key AS nbr, er.similarity AS sim
        FROM external_relations er WHERE er.seed_artist_key = ?
        """,
        (artist_key, artist_key),
    ).fetchall()

    for nbr, sim in rows:
        if nbr in anchor_map:
            votes[anchor_map[nbr]] += sim * 2.2
        else:
            ar = conn.execute("SELECT cluster_id, affinity_score FROM artists WHERE artist_key = ?", (nbr,)).fetchone()
            if ar and ar[0]:
                votes[ar[0]] += sim * (0.6 + (ar[1] or 0) / 100.0)

    if votes:
        return max(votes.items(), key=lambda kv: kv[1])[0]

    ea = conn.execute("SELECT itunes_genre FROM external_artists WHERE artist_key = ?", (artist_key,)).fetchone()
    g = ((ea[0] if ea else "") or "").lower()
    for r in conn.execute("SELECT lane_id, keywords_json FROM sonic_lanes ORDER BY sort_order ASC"):
        kws = json.loads(r[1] or "[]")
        if any(kw in g for kw in kws):
            return r[0]

    if fallback_lane != "all":
        return fallback_lane
    first_lane = conn.execute("SELECT lane_id FROM sonic_lanes ORDER BY sort_order ASC LIMIT 1").fetchone()
    return first_lane[0] if first_lane else "other"
