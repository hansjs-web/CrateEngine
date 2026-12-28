from datetime import datetime, timezone
import math
import random
import sqlite3
import urllib.parse
from collections import defaultdict

from .audio_dna import (
    analyze_and_cache_tracks,
    compute_user_sonic_profile,
    ensure_audio_schema,
    score_sonic_similarity,
)
from .clusters import build_anchor_map, get_sonic_lanes
from .db import connect
from .normalize import (
    clean_artist_display,
    is_talking_or_filler_track,
    normalize_artist_key,
    representative_studio_bonus,
)
from .providers import (
    deezer_fetch_top_tracks,
    ensure_yt_columns,
    expand_seed_artists,
    hydrate_candidate_tracks,
    itunes_fetch_artist_tracks,
    make_spotify_search_url,
    make_ytm_search_url,
)
from .recency import fresh_release_year, recent_cutoff

# Genre-Universal Negative & Positive Feedback Catalogs (works across Hip-Hop, Indie, Pop, Country, Electronic, Jazz, Rock & Metal)
DISLIKE_REASONS_CATALOG = {
    "general": "👎 Quick Pass (General)",
    "weak_clean_vocal": "🎤 Vocalist / Voice / Delivery",
    "harsh_vocals": "👹 Too Harsh / Abrasive Vocals",
    "no_melody": "🎵 Weak Hook / No Memorable Melody",
    "too_slow": "🐢 Too Slow / Low Energy",
    "too_chaotic": "⚡ Too Chaotic / Overly Busy",
    "too_bluesy": "🪕 Too Acoustic / Rootsy / Traditional",
    "too_pop": "🍬 Too Pop / Soft / Commercial",
    "bad_production": "📻 Bad Mix / Muddy Production",
    "wrong_genre": "🧭 Wrong Vibe for This Lane",
}

LIKE_REASONS_CATALOG = {
    "vocals": "🎤 Vocals / Flow",
    "melody_hooks": "🎵 Melody or hooks",
    "groove_rhythm": "🥁 Groove, beat or rhythm",
    "guitar_riffs": "🎸 Instrumentation / riffs",
    "guitar_solos": "⚡ Lead / solo work",
    "heaviness": "🔨 Punch, bass or heaviness",
    "atmosphere": "🌫️ Atmosphere & mood",
    "songwriting": "🎼 Songwriting / arrangement",
    "production": "🎛️ Production & mix",
    "overall_sound": "🔥 Overall sound",
}

EXPLICIT_DISLIKE_TRAIT_MAP = {
    "harsh_vocals": "harsh_vocals",
    "no_melody": "low_melody",
    "too_slow": "slow_tempo",
    "too_chaotic": "fast_chaotic",
    "too_bluesy": "bluesy",
    "too_pop": "soft_pop",
    "weak_clean_vocal": None,
    "bad_production": None,
    "wrong_genre": None,
}

EXPLICIT_REASON_WEIGHT = 1.80
GENERAL_VOTE_WEIGHT = 0.55


def ensure_feedback_columns(conn: sqlite3.Connection):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(feedback)").fetchall()}
    if not cols:
        return
    for col_name, col_def in (
        ("lane_id", "TEXT DEFAULT ''"),
        ("why_text", "TEXT DEFAULT ''"),
        ("fan_badge", "TEXT DEFAULT ''"),
        ("dislike_reason", "TEXT DEFAULT ''"),
        ("like_reasons", "TEXT DEFAULT ''"),
        ("is_familiar", "INTEGER DEFAULT 0"),
        ("listened_sec", "REAL DEFAULT 0"),
        ("track_duration_sec", "INTEGER DEFAULT 0"),
        ("listen_pct", "REAL DEFAULT 0"),
        ("playback_source", "TEXT DEFAULT ''"),
        ("playback_mode", "TEXT DEFAULT ''"),
        ("used_vocal_jump", "INTEGER DEFAULT 0"),
        ("match_pct", "INTEGER DEFAULT 0"),
        ("convergence_count", "INTEGER DEFAULT 0"),
        ("mode", "TEXT DEFAULT ''"),
    ):
        if col_name not in cols:
            conn.execute(f"ALTER TABLE feedback ADD COLUMN {col_name} {col_def}")
    conn.commit()


def compute_adaptive_trait_profile(conn: sqlite3.Connection, lane: str = "all") -> dict:
    """
    Adaptive Proportional Trait & 3-Tier Attribution Model:
    - Explicit reasons (like or dislike): strong 1.80x weight strictly on selected traits; 0.0 on incidental traits.
    - General votes (no specific reason, or 'overall_sound'): broader 0.55x weight across exhibited traits.
    - Proportional like-vs-dislike balance with recency & contradiction decay; preserves 100% of history.
    """
    ensure_feedback_columns(conn)
    ensure_audio_schema(conn)

    traits = (
        "harsh_vocals",
        "clean_vocals",
        "low_melody",
        "high_melody",
        "slow_tempo",
        "fast_chaotic",
        "bluesy",
        "soft_pop",
        "heavy_riffs",
        "high_groove",
        "dynamic_atmosphere",
    )

    try:
        rows = conn.execute(
            """
            SELECT f.vote, f.dislike_reason, f.like_reasons, f.lane_id,
                   ea.itunes_genre,
                   af.vocal_clean_score, af.melodic_score, af.tempo_bpm,
                   af.groove_score, af.riff_heaviness, af.dynamic_drama
            FROM feedback f
            LEFT JOIN external_artists ea ON ea.artist_key = f.artist_key
            LEFT JOIN audio_features af ON af.track_id = f.entity_key
            WHERE f.vote != 0
            ORDER BY f.created_at ASC, f.rowid ASC
            """
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []

    pos_ev = {t: 0.0 for t in traits}
    neg_ev = {t: 0.0 for t in traits}
    explicit_pos_hits = {t: 0 for t in traits}
    explicit_neg_hits = {t: 0 for t in traits}

    total_pos = 0.0
    total_neg = 0.0
    n_rows = len(rows)

    for idx, r in enumerate(rows):
        v = int(r["vote"])
        rlane = r["lane_id"] or ""
        lane_w = 1.0 if (lane == "all" or rlane == lane) else 0.22
        recency_w = math.pow(0.5, ((n_rows - 1) - idx) / 55.0)
        w = lane_w * recency_w

        if v > 0:
            total_pos += w
        else:
            total_neg += w

        d_reason = (r["dislike_reason"] or "").strip()
        l_reasons = {x.strip() for x in (r["like_reasons"] or "").split(",") if x.strip()}
        genre_l = (r["itunes_genre"] or "").lower()

        vc = r["vocal_clean_score"]
        mel = r["melodic_score"]
        bpm = r["tempo_bpm"]
        grv = r["groove_score"]
        heav = r["riff_heaviness"]
        dyn = r["dynamic_drama"]

        acoustically_exhibited = set()
        is_harsh_track = ("death metal" in genre_l or "black metal" in genre_l or "hardcore" in genre_l) or (
            vc is not None and mel is not None and vc < 16.0 and mel < 50.0
        )
        if is_harsh_track:
            acoustically_exhibited.add("harsh_vocals")
        elif vc is not None and vc >= 56.0:
            acoustically_exhibited.add("clean_vocals")

        if mel is not None and mel < 45.0:
            acoustically_exhibited.add("low_melody")
        elif mel is not None and mel >= 65.0:
            acoustically_exhibited.add("high_melody")

        if bpm is not None and 0 < bpm < 96:
            acoustically_exhibited.add("slow_tempo")
        elif bpm is not None and grv is not None and bpm > 166 and grv < 55.0:
            acoustically_exhibited.add("fast_chaotic")

        if any(k in genre_l for k in ("blues", "folk", "country", "acoustic", "bluegrass")):
            acoustically_exhibited.add("bluesy")
        if ("pop" in genre_l) or (heav is not None and heav < 45.0):
            acoustically_exhibited.add("soft_pop")
        if heav is not None and heav >= 62.0:
            acoustically_exhibited.add("heavy_riffs")
        if grv is not None and grv >= 75.0:
            acoustically_exhibited.add("high_groove")
        if dyn is not None and dyn >= 62.0:
            acoustically_exhibited.add("dynamic_atmosphere")

        if v < 0:
            if not d_reason or d_reason == "general":
                for tr_key in acoustically_exhibited:
                    if pos_ev[tr_key] > 0:
                        pos_ev[tr_key] *= (1.0 - 0.08 * lane_w)
                    neg_ev[tr_key] += w * GENERAL_VOTE_WEIGHT
            else:
                target_trait = EXPLICIT_DISLIKE_TRAIT_MAP.get(d_reason)
                if target_trait:
                    explicit_neg_hits[target_trait] += 1
                    if pos_ev[target_trait] > 0:
                        pos_ev[target_trait] *= (1.0 - 0.22 * lane_w)
                    neg_ev[target_trait] += w * EXPLICIT_REASON_WEIGHT
        else:
            star_boost = 1.18 if v >= 2 else 1.0
            is_general_like = (not l_reasons) or ("overall_sound" in l_reasons)
            specific_l_reasons = l_reasons - {"overall_sound"}

            if is_general_like:
                for tr_key in acoustically_exhibited:
                    if neg_ev[tr_key] > 0:
                        neg_ev[tr_key] *= (1.0 - 0.15 * lane_w)
                    pos_ev[tr_key] += w * GENERAL_VOTE_WEIGHT * star_boost

            if specific_l_reasons:
                explicit_targets: dict[str, float] = {}
                for lr in specific_l_reasons:
                    if lr == "vocals":
                        v_trait = "harsh_vocals" if is_harsh_track else "clean_vocals"
                        explicit_targets[v_trait] = max(explicit_targets.get(v_trait, 0.0), 1.0)
                    elif lr in ("guitar_riffs", "heaviness"):
                        explicit_targets["heavy_riffs"] = max(explicit_targets.get("heavy_riffs", 0.0), 1.0)
                    elif lr in ("guitar_solos", "melody_hooks"):
                        explicit_targets["high_melody"] = max(explicit_targets.get("high_melody", 0.0), 1.0)
                    elif lr == "groove_rhythm":
                        explicit_targets["high_groove"] = max(explicit_targets.get("high_groove", 0.0), 1.0)
                        if "slow_tempo" in acoustically_exhibited:
                            explicit_targets["slow_tempo"] = max(explicit_targets.get("slow_tempo", 0.0), 0.75)
                    elif lr == "atmosphere":
                        explicit_targets["dynamic_atmosphere"] = max(explicit_targets.get("dynamic_atmosphere", 0.0), 1.0)
                        if "slow_tempo" in acoustically_exhibited:
                            explicit_targets["slow_tempo"] = max(explicit_targets.get("slow_tempo", 0.0), 0.50)
                    elif lr == "songwriting":
                        explicit_targets["high_melody"] = max(explicit_targets.get("high_melody", 0.0), 0.85)
                        explicit_targets["dynamic_atmosphere"] = max(explicit_targets.get("dynamic_atmosphere", 0.0), 0.85)

                for tr_key, scale in explicit_targets.items():
                    explicit_pos_hits[tr_key] += 1
                    if neg_ev[tr_key] > 0:
                        neg_ev[tr_key] *= (1.0 - 0.28 * lane_w * scale)
                    added_w = (
                        (EXPLICIT_REASON_WEIGHT - GENERAL_VOTE_WEIGHT)
                        if (is_general_like and tr_key in acoustically_exhibited)
                        else EXPLICIT_REASON_WEIGHT
                    )
                    pos_ev[tr_key] += w * max(0.3, added_w) * scale * star_boost

    base_rate = (total_pos + 2.0) / (total_pos + total_neg + 3.0)
    prior_strength = 3.2

    multipliers = {}
    diagnostics = {}
    for tr_key in traits:
        p = pos_ev[tr_key]
        n = neg_ev[tr_key]
        trait_approval = (p + prior_strength * base_rate) / (p + n + prior_strength)
        rel_ratio = trait_approval / max(0.25, base_rate)
        mult = max(0.45, min(1.30, math.pow(rel_ratio, 0.90)))
        multipliers[tr_key] = round(mult, 4)
        diagnostics[tr_key] = {
            "pos_evidence": round(p, 2),
            "neg_evidence": round(n, 2),
            "explicit_likes": explicit_pos_hits[tr_key],
            "explicit_dislikes": explicit_neg_hits[tr_key],
            "approval_pct": round(100.0 * trait_approval, 1),
            "multiplier": round(mult, 3),
        }

    return {
        "base_approval_pct": round(100.0 * base_rate, 1),
        "multipliers": multipliers,
        "diagnostics": diagnostics,
    }


def apply_adaptive_trait_modifiers(
    feat: dict | None,
    genre: str,
    lane: str,
    trait_profile: dict,
) -> float:
    mults = trait_profile.get("multipliers") or {}
    if not mults:
        return 1.0

    m = 1.0
    g_low = (genre or "").strip().lower()
    vc = feat.get("vocal_clean_score", 50.0) if feat else 50.0
    mel = feat.get("melodic_score", 50.0) if feat else 50.0

    is_harsh_cand = ("death metal" in g_low or "black metal" in g_low or "hardcore" in g_low) or (
        feat is not None and vc < 16.0 and mel < 50.0
    )
    if is_harsh_cand:
        m *= mults.get("harsh_vocals", 1.0)
    elif feat is not None and vc >= 56.0:
        m *= max(0.92, mults.get("clean_vocals", 1.0))

    if any(k in g_low for k in ("blues", "folk", "country", "acoustic", "bluegrass")) and "country" not in lane and "blues" not in lane:
        m *= mults.get("bluesy", 1.0)
    if ("pop" in g_low and "pop" not in lane) or (feat and feat.get("riff_heaviness", 50.0) < 45.0):
        m *= mults.get("soft_pop", 1.0)

    if feat:
        bpm = feat.get("tempo_bpm", 120)
        grv = feat.get("groove_score", 50.0)
        heav = feat.get("riff_heaviness", 50.0)
        dyn = feat.get("dynamic_drama", 50.0)

        if mel < 45.0:
            m *= mults.get("low_melody", 1.0)
        elif mel >= 65.0:
            m *= max(0.92, mults.get("high_melody", 1.0))

        if 0 < bpm < 96:
            m *= mults.get("slow_tempo", 1.0)
        elif bpm > 166 and grv < 55.0:
            m *= mults.get("fast_chaotic", 1.0)

        if heav >= 62.0:
            m *= max(0.92, mults.get("heavy_riffs", 1.0))
        if grv >= 75.0:
            m *= max(0.92, mults.get("high_groove", 1.0))
        if dyn >= 62.0:
            m *= max(0.94, mults.get("dynamic_atmosphere", 1.0))

    return max(0.42, min(1.45, m))


def fan_tier_badge(nb_fan: int) -> str:
    if nb_fan <= 0:
        return "Indie / Unlisted"
    if nb_fan < 5000:
        return f"Deep Underground · {nb_fan:,} fans"
    if nb_fan < 30000:
        return f"Underground · {nb_fan / 1000:.1f}K fans"
    if nb_fan < 150000:
        return f"Cult Favorite · {int(nb_fan / 1000)}K fans"
    if nb_fan < 750000:
        return f"Established · {int(nb_fan / 1000)}K fans"
    return f"Major Act · {nb_fan / 1000000:.1f}M fans"


def obscurity_multiplier(nb_fan: int, obscurity_slider: int) -> float:
    if nb_fan <= 0:
        return 1.05 if obscurity_slider >= 65 else 0.85
    log_fans = math.log10(max(50, nb_fan))
    target_log = 5.8 - (obscurity_slider / 100.0) * 2.45
    sigma = 1.15
    diff = (log_fans - target_log) / sigma
    mult = math.exp(-0.5 * diff * diff)
    if obscurity_slider >= 45 and nb_fan > 1_500_000:
        mult *= 0.45
    return max(0.2, min(1.5, 0.45 + 0.95 * mult))


def format_seed_stat(row: dict) -> str:
    parts = []
    if row.get("sp_plays", 0) > 0:
        parts.append(f"{row['sp_plays']} Spotify")
    if row.get("am_plays", 0) > 0:
        parts.append(f"{row['am_plays']} Apple")
    elif row.get("am_library_tracks", 0) > 0:
        parts.append(f"{row['am_library_tracks']} saved Apple")
    if row.get("yt_plays", 0) > 0:
        parts.append(f"{row['yt_plays']} YTM")
    return " · ".join(parts[:2]) if parts else "★ Favorite Seed"


def select_active_seeds(
    conn: sqlite3.Connection,
    db_path: str,
    lane: str = "all",
    custom_seeds: list[str] | None = None,
    momentum_weight: int = 50,
    rng: random.Random | None = None,
    max_seeds: int = 24,
) -> list[dict]:
    rng = rng or random.Random()
    mom_alpha = max(0.0, min(1.0, momentum_weight / 100.0))
    ensure_feedback_columns(conn)
    anchor_map = build_anchor_map(conn=conn)
    lanes = get_sonic_lanes(db_path)

    if custom_seeds:
        out = []
        for raw in custom_seeds:
            disp = clean_artist_display(raw)
            ak = normalize_artist_key(disp)
            if not ak:
                continue
            row = conn.execute("SELECT * FROM artists WHERE artist_key = ?", (ak,)).fetchone()
            if row:
                d = dict(row)
                d["seed_weight"] = 100.0
                out.append(d)
            else:
                out.append({
                    "artist_key": ak,
                    "display_name": disp,
                    "seed_weight": 100.0,
                    "sp_plays": 0,
                    "am_plays": 0,
                    "am_library_tracks": 0,
                    "yt_plays": 0,
                    "cluster_id": lane if lane != "all" else "custom",
                })
        return out

    params = []
    where_lane = ""
    if lane and lane != "all":
        where_lane = "AND cluster_id = ?"
        params.append(lane)

    rows = conn.execute(
        f"""
        SELECT * FROM artists
        WHERE is_rejected = 0 AND affinity_score >= 8.0 {where_lane}
        ORDER BY affinity_score DESC
        LIMIT 180
        """,
        params,
    ).fetchall()

    if lane == "all":
        liked_fb = conn.execute(
            """
            SELECT artist_key, MAX(artist_name) AS artist_name, MAX(vote) AS max_vote
            FROM feedback
            WHERE vote >= 1
            GROUP BY artist_key
            ORDER BY MAX(created_at) DESC
            LIMIT 14
            """
        ).fetchall()
    else:
        liked_fb = conn.execute(
            """
            SELECT artist_key, MAX(artist_name) AS artist_name, MAX(vote) AS max_vote
            FROM feedback
            WHERE vote >= 1 AND lane_id = ?
            GROUP BY artist_key
            ORDER BY MAX(created_at) DESC
            LIMIT 8
            """,
            (lane,),
        ).fetchall()

    liked_vote_map = {r["artist_key"]: int(r["max_vote"]) for r in liked_fb}

    scored = []
    for r in rows:
        d = dict(r)
        ak = d["artist_key"]
        blended = (1.0 - mom_alpha) * d["affinity_score"] + mom_alpha * max(d["recent_momentum"], d["affinity_score"] * 0.35)
        if ak in liked_vote_map:
            explicit_target = 88.0 if liked_vote_map[ak] == 2 else 82.0
            blended = max(blended + 12.0, explicit_target)
        anchor_boost = 1.25 if (lane != "all" and anchor_map.get(ak) == lane) else 1.0
        jitter = rng.uniform(0.86, 1.14)
        d["seed_weight"] = blended * anchor_boost * jitter
        scored.append(d)

    if lane == "all" and lanes:
        by_lane = defaultdict(list)
        for d in scored:
            by_lane[d["cluster_id"]].append(d)
        selected = []
        per_lane = max(3, max_seeds // max(1, len(lanes)))
        for l_obj in lanes:
            lid = l_obj["id"]
            lane_list = sorted(by_lane.get(lid, []), key=lambda x: x["seed_weight"], reverse=True)
            selected.extend(lane_list[:per_lane])
        if len(selected) < min(len(scored), max_seeds):
            seen_s = {s["artist_key"] for s in selected}
            for d in sorted(scored, key=lambda x: x["seed_weight"], reverse=True):
                if d["artist_key"] not in seen_s:
                    selected.append(d)
                    if len(selected) >= max_seeds:
                        break
    else:
        scored.sort(key=lambda x: x["seed_weight"], reverse=True)
        selected = scored[:max_seeds]

    if liked_fb:
        existing_keys = {s["artist_key"] for s in selected}
        cap = 5 if lane == "all" else 4
        added_fb = 0
        for fb in liked_fb:
            ak = fb["artist_key"]
            if lane != "all" and ak in anchor_map and anchor_map[ak] != lane:
                continue
            if ak not in existing_keys:
                selected.insert(0, {
                    "artist_key": ak,
                    "display_name": fb["artist_name"] or ak.title(),
                    "seed_weight": (88.0 if fb["max_vote"] == 2 else 82.0) * rng.uniform(0.90, 1.10),
                    "sp_plays": 0,
                    "am_plays": 0,
                    "am_library_tracks": 0,
                    "yt_plays": 0,
                    "cluster_id": lane,
                })
                added_fb += 1
                if added_fb >= cap:
                    break

    return selected[:max_seeds]


def _compute_candidate_lane_purity(
    conn: sqlite3.Connection,
    candidate_keys: list[str],
    target_lane: str,
    known_artists: dict[str, dict],
    anchor_map: dict[str, str],
    total_lanes_count: int = 1,
) -> dict[str, tuple[bool, float]]:
    if not candidate_keys or target_lane == "all" or total_lanes_count <= 1:
        return {k: (True, 1.0) for k in candidate_keys}

    lane_lookup = {}
    for ak, info in known_artists.items():
        cid = info.get("cluster_id") or ""
        if cid and cid != "other":
            w = 0.55 + 0.55 * ((info.get("affinity_score") or 20.0) / 100.0)
            lane_lookup[ak] = (cid, w)
    for ak, lid in anchor_map.items():
        lane_lookup[ak] = (lid, 2.2)
    for r in conn.execute("SELECT artist_key, lane_id FROM feedback WHERE vote >= 1 AND lane_id NOT IN ('', 'all')"):
        if r[0] not in anchor_map:
            lane_lookup[r[0]] = (r[1], 1.25)

    lane_votes = defaultdict(lambda: defaultdict(float))
    chunk_size = 200
    for i in range(0, len(candidate_keys), chunk_size):
        chunk = candidate_keys[i: i + chunk_size]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT related_artist_key AS cand, seed_artist_key AS nbr, similarity
            FROM external_relations WHERE related_artist_key IN ({ph})
            UNION ALL
            SELECT seed_artist_key AS cand, related_artist_key AS nbr, similarity
            FROM external_relations WHERE seed_artist_key IN ({ph})
            """,
            chunk + chunk,
        ).fetchall()
        for cand, nbr, sim in rows:
            hit = lane_lookup.get(nbr)
            if hit:
                lane_votes[cand][hit[0]] += float(sim) * hit[1]

    result = {}
    for cak in candidate_keys:
        if cak in anchor_map and anchor_map[cak] != target_lane:
            result[cak] = (False, 0.0)
            continue
        votes = lane_votes.get(cak)
        if not votes:
            result[cak] = (True, 1.0)
            continue
        tot = sum(votes.values()) or 1.0
        target_v = votes.get(target_lane, 0.0)
        purity = target_v / tot
        other_max = max((v for l_id, v in votes.items() if l_id != target_lane), default=0.0)
        if other_max > target_v * 1.08 or purity < 0.32:
            result[cak] = (False, 0.0)
        else:
            result[cak] = (True, 0.65 + 0.60 * purity)
    return result


def generate_recommendations(
    db_path: str,
    mode: str = "taste_and_discovery",
    lane: str = "all",
    custom_seeds: list[str] | None = None,
    obscurity: int = 55,
    momentum_weight: int = 55,
    era: str = "any",
    vocal_pref: str = "any",
    limit: int = 24,
    refresh_token: int | None = None,
) -> dict:
    rng = random.Random(refresh_token) if refresh_token is not None else random.Random()

    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_feedback_columns(conn)
    ensure_audio_schema(conn)
    ensure_yt_columns(conn)

    total_known = conn.execute("SELECT COUNT(*) FROM artists WHERE is_rejected = 0").fetchone()[0]
    if total_known == 0 and not custom_seeds:
        conn.close()
        return {"items": [], "active_seeds": [], "needs_onboarding": True, "mode": mode, "lane": lane}

    if mode == "vault_rediscovery":
        conn.close()
        return _generate_vault_rediscovery(db_path, lane=lane, vocal_pref=vocal_pref, limit=limit, rng=rng)

    lanes_list = get_sonic_lanes(db_path)
    seeds = select_active_seeds(
        conn,
        db_path=db_path,
        lane=lane,
        custom_seeds=custom_seeds,
        momentum_weight=momentum_weight,
        rng=rng,
        max_seeds=36 if (lane != "all" and not custom_seeds) else 24,
    )
    conn.close()

    if not seeds:
        return {"items": [], "active_seeds": [], "mode": mode, "lane": lane}

    seed_pairs = [(s["artist_key"], s["display_name"]) for s in seeds]
    expand_seed_artists(db_path, seed_pairs, max_workers=8)

    if (obscurity >= 70) or (lane != "all") or (len(seed_pairs) <= 12):
        conn = connect(db_path)
        conn.row_factory = sqlite3.Row
        placeholders = ",".join("?" for _ in seed_pairs)
        hop1 = conn.execute(
            f"""
            SELECT ea.artist_key, ea.display_name, ea.nb_fan, SUM(er.similarity) AS s
            FROM external_relations er
            JOIN external_artists ea ON ea.artist_key = er.related_artist_key
            WHERE er.seed_artist_key IN ({placeholders})
              AND ea.fetched_related = 0
              AND (ea.nb_fan BETWEEN 500 AND 160000 OR ea.nb_fan = 0)
            GROUP BY ea.artist_key
            ORDER BY s DESC
            LIMIT 8
            """,
            [ak for ak, _ in seed_pairs],
        ).fetchall()
        conn.close()
        if hop1:
            expand_seed_artists(db_path, [(r["artist_key"], r["display_name"]) for r in hop1], max_workers=8)

    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    anchor_map = build_anchor_map(conn=conn)

    known_artists = {
        r["artist_key"]: dict(r)
        for r in conn.execute(
            "SELECT artist_key, cluster_id, affinity_score, total_effective_plays, sp_plays, am_plays, yt_plays, am_library_tracks, is_rejected FROM artists"
        )
    }
    library_tracks = {r["track_id"] for r in conn.execute("SELECT track_id FROM tracks")}

    blocked_artists = {r["artist_key"] for r in conn.execute("SELECT artist_key FROM artists WHERE is_rejected = 1")}
    reviewed_tracks = set()
    liked_artists_set = set()
    artist_pos_counts = defaultdict(float)
    artist_neg_counts = defaultdict(float)
    negatively_rated_artists = {}

    fb_all = conn.execute(
        "SELECT entity_type, entity_key, artist_key, vote, dislike_reason, lane_id FROM feedback ORDER BY created_at ASC, rowid ASC"
    ).fetchall()
    n_fb = len(fb_all)

    for idx, fb in enumerate(fb_all):
        v = int(fb["vote"])
        ak = fb["artist_key"]
        reason = (fb["dislike_reason"] or "").strip()
        if fb["entity_type"] == "track":
            reviewed_tracks.add(fb["entity_key"])
        if v == 0:
            continue

        rec_w = math.pow(0.5, ((n_fb - 1) - idx) / 55.0)

        if v <= -2 or (fb["entity_type"] == "artist" and v < 0):
            blocked_artists.add(ak)
            negatively_rated_artists[ak] = max(negatively_rated_artists.get(ak, 0.0), rec_w)
        elif v == -1:
            if reason == "bad_production":
                artist_neg_counts[ak] += 0.15 * rec_w
            elif reason == "wrong_genre":
                if lane != "all" and fb["lane_id"] == lane:
                    artist_neg_counts[ak] += 0.65 * rec_w
            elif reason in ("", "general"):
                artist_neg_counts[ak] += 0.40 * rec_w
                negatively_rated_artists[ak] = max(negatively_rated_artists.get(ak, 0.0), rec_w)
            else:
                artist_neg_counts[ak] += 0.42 * rec_w
        elif v >= 1:
            liked_artists_set.add(ak)
            artist_pos_counts[ak] += 0.35
            negatively_rated_artists.pop(ak, None)

    trait_profile = compute_adaptive_trait_profile(conn, lane=lane)

    negative_neighbor_penalty = defaultdict(float)
    if negatively_rated_artists:
        neg_list = list(negatively_rated_artists.keys())[:40]
        ph_neg = ",".join("?" for _ in neg_list)
        for nr in conn.execute(
            f"SELECT seed_artist_key, related_artist_key, similarity FROM external_relations WHERE seed_artist_key IN ({ph_neg}) AND rank_order <= 12",
            neg_list,
        ):
            rw = negatively_rated_artists.get(nr["seed_artist_key"], 0.5)
            negative_neighbor_penalty[nr["related_artist_key"]] += 0.18 * nr["similarity"] * rw

    seed_map = {s["artist_key"]: s for s in seeds}
    seed_keys = list(seed_map.keys())

    placeholders = ",".join("?" for _ in seed_keys)
    rel_rows = conn.execute(
        f"""
        SELECT er.seed_artist_key, er.related_artist_key, er.similarity, er.rank_order,
               ea.display_name, ea.deezer_id, ea.nb_fan, ea.picture_url, ea.itunes_genre, ea.apple_artist_url
        FROM external_relations er
        JOIN external_artists ea ON ea.artist_key = er.related_artist_key
        WHERE er.seed_artist_key IN ({placeholders})
        """,
        seed_keys,
    ).fetchall()

    hop2_rows = []
    if (obscurity >= 72) or (lane != "all") or (len(seed_keys) <= 14):
        hop2_rows = conn.execute(
            f"""
            SELECT er1.seed_artist_key, er2.related_artist_key,
                   (er1.similarity * er2.similarity * 0.52) AS similarity,
                   (er1.rank_order + er2.rank_order) AS rank_order,
                   ea.display_name, ea.deezer_id, ea.nb_fan, ea.picture_url, ea.itunes_genre, ea.apple_artist_url
            FROM external_relations er1
            JOIN external_relations er2 ON er2.seed_artist_key = er1.related_artist_key
            JOIN external_artists ea ON ea.artist_key = er2.related_artist_key
            WHERE er1.seed_artist_key IN ({placeholders})
              AND er1.rank_order <= 8 AND er2.rank_order <= 12
            """,
            seed_keys,
        ).fetchall()

    # Also allow seed artists themselves as familiar calibration candidates in taste_and_discovery if user onboarded manually!
    seed_self_rows = []
    if mode in ("taste_and_discovery", "familiar_deep_cuts", "new_releases") and not custom_seeds:
        ea_seeds = {
            r["artist_key"]: r
            for r in conn.execute(
                f"SELECT * FROM external_artists WHERE artist_key IN ({placeholders})",
                seed_keys,
            ).fetchall()
        }
        for sak in seed_keys:
            ea_s = ea_seeds.get(sak)
            if ea_s:
                seed_self_rows.append({
                    "seed_artist_key": sak,
                    "related_artist_key": sak,
                    "similarity": 0.92,
                    "rank_order": 1,
                    "display_name": ea_s["display_name"],
                    "deezer_id": ea_s["deezer_id"],
                    "nb_fan": ea_s["nb_fan"],
                    "picture_url": ea_s["picture_url"],
                    "itunes_genre": ea_s["itunes_genre"],
                    "apple_artist_url": ea_s["apple_artist_url"],
                    "_self_seed": True,
                })

    cand_meta = {}
    cand_seed_links = defaultdict(dict)

    for r in list(rel_rows) + list(hop2_rows) + seed_self_rows:
        cak = r["related_artist_key"]
        sak = r["seed_artist_key"]
        is_self = bool(r["_self_seed"]) if isinstance(r, dict) and "_self_seed" in r else False
        if cak in blocked_artists or (cak == sak and not is_self):
            continue
        if custom_seeds and cak in seed_map:
            continue

        ka = known_artists.get(cak)
        total_listens = (ka["sp_plays"] + ka["am_plays"] + ka["yt_plays"]) if ka else 0
        in_any_lib = bool(ka)

        if mode == "unheard_artists":
            if in_any_lib or (cak in liked_artists_set and not custom_seeds):
                continue
            base_alias = ""
            for suf in (" band", " project", " trio", " group", " experience"):
                if cak.endswith(suf):
                    base_alias = cak[: -len(suf)].strip()
                    break
            if base_alias and (base_alias in known_artists or base_alias in liked_artists_set):
                continue
        elif mode == "taste_and_discovery":
            if not in_any_lib and cak in liked_artists_set and not custom_seeds:
                continue
            if ka and lane != "all" and not custom_seeds and ka.get("cluster_id") != lane:
                continue
        elif mode == "familiar_deep_cuts":
            if total_listens > 250:
                continue
            if not in_any_lib and cak in liked_artists_set and not custom_seeds:
                continue
            if ka and lane != "all" and not custom_seeds and ka.get("cluster_id") != lane:
                continue
        elif mode == "new_releases":
            if not in_any_lib and cak in liked_artists_set and not custom_seeds:
                continue
            if ka and lane != "all" and not custom_seeds and ka.get("cluster_id") != lane:
                continue

        cand_meta[cak] = {
            "artist_key": cak,
            "display_name": r["display_name"],
            "deezer_id": r["deezer_id"],
            "nb_fan": r["nb_fan"] or 0,
            "picture_url": r["picture_url"] or "",
            "itunes_genre": r["itunes_genre"] or "",
            "apple_artist_url": r["apple_artist_url"] or "",
            "known_listens": total_listens,
            "is_familiar_artist": 1 if in_any_lib else 0,
        }
        prev_sim = cand_seed_links[cak].get(sak, 0.0)
        if r["similarity"] > prev_sim:
            cand_seed_links[cak][sak] = r["similarity"]

    if lane != "all" and not custom_seeds:
        purity_map = _compute_candidate_lane_purity(
            conn, list(cand_meta.keys()), lane, known_artists, anchor_map, total_lanes_count=len(lanes_list)
        )
    else:
        purity_map = {k: (True, 1.0) for k in cand_meta.keys()}

    scored_candidates = []
    for cak, meta in cand_meta.items():
        keep, purity_mult = purity_map.get(cak, (True, 1.0))
        if not keep:
            continue

        links = cand_seed_links[cak]
        base_sum = 0.0
        seed_reasons = []
        for sak, sim in links.items():
            s_info = seed_map[sak]
            sw = s_info["seed_weight"] / 100.0
            contrib = sw * sim
            base_sum += contrib
            seed_reasons.append((contrib, s_info))

        seed_reasons.sort(key=lambda x: x[0], reverse=True)
        convergence_mult = 1.0 + 0.45 * math.log(1.0 + len(links))
        eff_obs = obscurity if not (mode == "taste_and_discovery" and meta["is_familiar_artist"] and obscurity <= 60) else 35
        obs_mult = obscurity_multiplier(meta["nb_fan"], eff_obs)
        net_artist_vote = artist_pos_counts.get(cak, 0.0) - artist_neg_counts.get(cak, 0.0)
        fb_mult = max(0.30, 1.0 + net_artist_vote - negative_neighbor_penalty.get(cak, 0.0))
        jitter = rng.uniform(0.92, 1.08)

        final_score = base_sum * convergence_mult * purity_mult * obs_mult * fb_mult * jitter
        meta["score"] = final_score
        meta["convergence_count"] = len(links)
        meta["top_seeds"] = [sr[1] for sr in seed_reasons[:3]]
        scored_candidates.append(meta)

    scored_candidates.sort(key=lambda x: x["score"], reverse=True)

    diversified_candidates = []
    single_seed_counts = defaultdict(int)
    max_single_per_seed = 3 if not custom_seeds else 15
    for cand in scored_candidates:
        if cand["convergence_count"] == 1 and cand["top_seeds"]:
            only_seed = cand["top_seeds"][0]["artist_key"]
            if single_seed_counts[only_seed] >= max_single_per_seed:
                continue
            single_seed_counts[only_seed] += 1
        diversified_candidates.append(cand)

    hydrate_pool_size = 48 if (era != "any" or mode == "new_releases" or vocal_pref != "any" or lane != "all") else 42
    if mode in ("taste_and_discovery", "familiar_deep_cuts", "new_releases"):
        unfam_cands = [c for c in diversified_candidates if not c["is_familiar_artist"]]
        fam_cands = [c for c in diversified_candidates if c["is_familiar_artist"]]
        unfam_quota = int(round(hydrate_pool_size * 0.65))
        fam_quota = hydrate_pool_size - unfam_quota
        picked_unfam = unfam_cands[:unfam_quota]
        picked_fam = fam_cands[:fam_quota]
        if len(picked_unfam) < unfam_quota:
            picked_fam = fam_cands[: hydrate_pool_size - len(picked_unfam)]
        elif len(picked_fam) < fam_quota:
            picked_unfam = unfam_cands[: hydrate_pool_size - len(picked_fam)]

        top_pool = []
        iu_p, if_p = 0, 0
        while iu_p < len(picked_unfam) or if_p < len(picked_fam):
            for _ in range(2):
                if iu_p < len(picked_unfam):
                    top_pool.append(picked_unfam[iu_p])
                    iu_p += 1
            if if_p < len(picked_fam):
                top_pool.append(picked_fam[if_p])
                if_p += 1
    else:
        top_pool = diversified_candidates[:hydrate_pool_size]
    conn.close()

    hydrate_candidate_tracks(
        db_path,
        [(c["artist_key"], c["display_name"], c["deezer_id"]) for c in top_pool],
        max_workers=4,
    )

    conn = connect(db_path)
    conn.row_factory = sqlite3.Row

    prelim_items = []
    per_artist_cap = 2 if (custom_seeds and len(custom_seeds) <= 2) else 1
    allow_familiar_tracks = mode in ("taste_and_discovery",)

    for cand in top_pool:
        cak = cand["artist_key"]
        ext_tracks = conn.execute(
            """
            SELECT * FROM external_tracks
            WHERE artist_key = ?
            ORDER BY (preview_url != '') DESC, rank_score DESC
            """,
            (cak,),
        ).fetchall()
        if not ext_tracks:
            continue

        ea_row = conn.execute(
            "SELECT itunes_genre, apple_artist_url, picture_url, nb_fan FROM external_artists WHERE artist_key = ?",
            (cak,),
        ).fetchone()
        genre = (ea_row["itunes_genre"] if ea_row and ea_row["itunes_genre"] else cand["itunes_genre"]) or ""
        artist_pic = (ea_row["picture_url"] if ea_row and ea_row["picture_url"] else cand["picture_url"]) or ""
        nb_fan = (ea_row["nb_fan"] if ea_row and ea_row["nb_fan"] else cand["nb_fan"]) or 0

        track_candidates = [dict(t) for t in ext_tracks]
        if mode == "new_releases" or era == "fresh":
            track_candidates.sort(
                key=lambda t: (
                    t["preview_url"] != "",
                    t["release_year"],
                    t["rank_score"] + representative_studio_bonus(t["track_name"], t["album_name"]),
                ),
                reverse=True,
            )
        else:
            track_candidates.sort(
                key=lambda t: (
                    t["preview_url"] != "",
                    t["rank_score"] + representative_studio_bonus(t["track_name"], t["album_name"]),
                ),
                reverse=True,
            )

        picked_for_artist = 0
        for tr in track_candidates:
            tid = tr["ext_track_id"]
            if tid in reviewed_tracks:
                continue
            if not allow_familiar_tracks and tid in library_tracks:
                continue
            if not tr["preview_url"]:
                continue
            if is_talking_or_filler_track(tr["track_name"], tr["album_name"], tr.get("yt_duration_sec") or tr["duration_sec"]):
                continue

            ry = tr["release_year"] or 0
            if mode == "new_releases" and ry < fresh_release_year():
                continue
            if era == "fresh" and ry < fresh_release_year():
                continue
            if era == "since_2015" and (ry > 0 and ry < 2015):
                continue
            if era == "classic_pre2000" and (ry == 0 or ry >= 2000):
                continue
            if era == "2000_2014" and (ry < 2000 or ry > 2014):
                continue

            prelim_items.append((cand, tr, genre, artist_pic, nb_fan, ea_row))
            picked_for_artist += 1
            if picked_for_artist >= per_artist_cap:
                break

        if len(prelim_items) >= limit + 14:
            break

    conn.close()

    sonic_profile = compute_user_sonic_profile(db_path, lane=lane)
    audio_map = analyze_and_cache_tracks(
        db_path,
        [(tr["ext_track_id"], tr["preview_url"], tr["artist_name"] or cand["display_name"], tr["track_name"]) for cand, tr, *_ in prelim_items],
        max_workers=6,
    )

    rescored = []
    for cand, tr, genre, artist_pic, nb_fan, ea_row in prelim_items:
        tid = tr["ext_track_id"]
        feat = audio_map.get(tid)
        sonic_mult, sonic_pct = score_sonic_similarity(feat, sonic_profile, vocal_pref=vocal_pref)
        adaptive_mult = apply_adaptive_trait_modifiers(feat, tr["genre"] or genre, lane, trait_profile)
        combined_score = cand["score"] * sonic_mult * adaptive_mult
        rescored.append((combined_score, sonic_pct, feat, cand, tr, genre, artist_pic, nb_fan, ea_row))

    rescored.sort(key=lambda x: x[0], reverse=True)
    max_comb = rescored[0][0] if rescored else 1.0

    if mode in ("taste_and_discovery", "familiar_deep_cuts", "new_releases"):
        unfam_rescored = [x for x in rescored if not x[3].get("is_familiar_artist")]
        fam_rescored = [x for x in rescored if x[3].get("is_familiar_artist")]
        max_u = unfam_rescored[0][0] if unfam_rescored else 1.0
        max_f = fam_rescored[0][0] if fam_rescored else 1.0
        selected_rescored = []
        iu, ifam = 0, 0
        while len(selected_rescored) < limit and (iu < len(unfam_rescored) or ifam < len(fam_rescored)):
            for _ in range(2):
                if iu < len(unfam_rescored) and len(selected_rescored) < limit:
                    selected_rescored.append((unfam_rescored[iu], max_u))
                    iu += 1
            if ifam < len(fam_rescored) and len(selected_rescored) < limit:
                selected_rescored.append((fam_rescored[ifam], max_f))
                ifam += 1
    else:
        selected_rescored = [(x, max_comb) for x in rescored[:limit]]

    recommendations = []
    for (combined_score, sonic_pct, feat, cand, tr, genre, artist_pic, nb_fan, ea_row), norm_denom in selected_rescored:
        tid = tr["ext_track_id"]
        cak = cand["artist_key"]
        ry = tr["release_year"] or 0
        disp_artist = tr["artist_name"] or cand["display_name"]

        is_fam_track = tid in library_tracks
        is_fam_artist = bool(cand.get("is_familiar_artist")) or is_fam_track
        if is_fam_track:
            fam_label = "Familiar Song"
        elif is_fam_artist:
            fam_label = f"Familiar Artist · {cand['known_listens']} plays" if cand["known_listens"] > 0 else "Familiar Seed"
        else:
            fam_label = "New Discovery"

        seed_pills = [{"name": s["display_name"], "stat": format_seed_stat(s)} for s in cand["top_seeds"]]
        why_names = ", ".join(s["display_name"] for s in cand["top_seeds"])
        if cak == (cand["top_seeds"][0]["artist_key"] if cand["top_seeds"] else ""):
            why_text = f"Preference calibration cut from your favorite ({disp_artist})"
        elif cand["convergence_count"] >= 3:
            why_text = f"Converges across {cand['convergence_count']} of your favorites ({why_names})"
        elif cand["convergence_count"] == 2:
            why_text = f"Bridges {why_names}"
        else:
            why_text = f"Sonic neighbor of {why_names}"

        match_pct = min(99, max(68, int(round(70 + 29 * (combined_score / max(1e-6, norm_denom))))))
        apple_url = tr["apple_track_url"] or (ea_row["apple_artist_url"] if ea_row else "") or (
            f"music://music.apple.com/us/search?term={urllib.parse.quote(disp_artist + ' ' + tr['track_name'])}"
        )

        sonic_traits = None
        if feat:
            sonic_traits = {
                "sonic_match_pct": sonic_pct,
                "vocal_label": feat["vocal_label"],
                "vocal_clean_score": feat["vocal_clean_score"],
                "vocal_brightness": feat["vocal_brightness"],
                "melody_label": feat["melody_label"],
                "melodic_score": feat["melodic_score"],
                "tempo_bpm": feat["tempo_bpm"],
                "groove_score": feat["groove_score"],
                "riff_heaviness": feat["riff_heaviness"],
            }

        recommendations.append({
            "track_id": tid,
            "artist_key": cak,
            "artist_name": disp_artist,
            "track_name": tr["track_name"],
            "album_name": tr["album_name"],
            "release_year": ry,
            "duration_sec": tr.get("yt_duration_sec") or tr["duration_sec"],
            "yt_video_id": tr.get("yt_video_id") or "",
            "yt_fallbacks": [x for x in (tr.get("yt_fallbacks") or "").split(",") if x],
            "genre": tr["genre"] or genre,
            "nb_fan": nb_fan,
            "fan_badge": fan_tier_badge(nb_fan),
            "is_familiar": 1 if is_fam_artist else 0,
            "familiarity_label": fam_label,
            "match_pct": match_pct,
            "convergence_count": cand["convergence_count"],
            "why_text": why_text,
            "seed_breakdown": seed_pills,
            "sonic_traits": sonic_traits,
            "preview_url": tr["preview_url"],
            "artwork_url": tr["artwork_url"] or artist_pic,
            "apple_url": apple_url,
            "spotify_url": make_spotify_search_url(disp_artist, tr["track_name"]),
            "ytm_url": tr["ytm_url"] or make_ytm_search_url(disp_artist, tr["track_name"]),
            "known_listens": cand["known_listens"],
            "mode": mode,
            "lane": lane,
        })

    return {
        "items": recommendations,
        "active_seeds": [
            {"artist_key": s["artist_key"], "name": s["display_name"], "stat": format_seed_stat(s)}
            for s in seeds[:10]
        ],
        "sonic_profile": sonic_profile.get("averages", {}),
        "adaptive_traits": trait_profile.get("diagnostics", {}),
        "mode": mode,
        "lane": lane,
    }


def _generate_vault_rediscovery(db_path: str, lane: str, vocal_pref: str, limit: int, rng: random.Random) -> dict:
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row

    reviewed_tracks = {
        r["entity_key"]
        for r in conn.execute("SELECT entity_key FROM feedback WHERE entity_type = 'track'")
    }

    params = [recent_cutoff()]
    lane_sql = ""
    if lane and lane != "all":
        lane_sql = "AND a.cluster_id = ?"
        params.append(lane)

    rows = conn.execute(
        f"""
        SELECT t.*, a.display_name AS canonical_artist, a.cluster_id
        FROM tracks t
        JOIN artists a ON a.artist_key = t.artist_key
        WHERE a.is_rejected = 0
          AND (t.sp_plays + t.am_plays + t.yt_plays) >= 2
          AND (t.last_played = '' OR t.last_played < ?)
          {lane_sql}
        ORDER BY t.affinity_score DESC
        LIMIT 160
        """,
        params,
    ).fetchall()
    conn.close()

    pool = [dict(r) for r in rows if r["track_id"] not in reviewed_tracks]
    rng.shuffle(pool)
    chosen_artists = []
    chosen_tracks = []
    seen_a = set()
    for r in pool:
        ak = r["artist_key"]
        if ak in seen_a:
            continue
        seen_a.add(ak)
        chosen_tracks.append(r)
        chosen_artists.append((ak, r["artist_name"], 0))
        if len(chosen_tracks) >= limit + 6:
            break

    hydrate_candidate_tracks(db_path, chosen_artists, max_workers=4)

    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    prelim = []
    for r in chosen_tracks:
        ext = conn.execute(
            "SELECT * FROM external_tracks WHERE ext_track_id = ? OR (artist_key = ? AND preview_url != '') ORDER BY (ext_track_id = ?) DESC, rank_score DESC LIMIT 1",
            (r["track_id"], r["artist_key"], r["track_id"]),
        ).fetchone()
        preview_url = ext["preview_url"] if ext else ""
        prelim.append((r, ext, preview_url))
    conn.close()

    audio_map = analyze_and_cache_tracks(
        db_path,
        [(r["track_id"], purl, r["artist_name"], r["track_name"]) for r, _, purl in prelim if purl],
        max_workers=6,
    )
    sonic_profile = compute_user_sonic_profile(db_path, lane=lane)

    items = []
    for r, ext, preview_url in prelim:
        feat = audio_map.get(r["track_id"])
        _, sonic_pct = score_sonic_similarity(feat, sonic_profile, vocal_pref=vocal_pref)
        artwork_url = ext["artwork_url"] if ext else ""
        apple_url = (ext["apple_track_url"] if ext and ext["apple_track_url"] else "") or (
            f"music://music.apple.com/us/search?term={urllib.parse.quote(r['artist_name'] + ' ' + r['track_name'])}"
        )
        ytm_url = (
            f"https://music.youtube.com/watch?v={r['yt_video_id']}"
            if r["yt_video_id"]
            else make_ytm_search_url(r["artist_name"], r["track_name"])
        )
        total_p = r["sp_plays"] + r["am_plays"] + r["yt_plays"]
        last_p = r["last_played"] or "older archive"
        sonic_traits = None
        if feat:
            sonic_traits = {
                "sonic_match_pct": sonic_pct,
                "vocal_label": feat["vocal_label"],
                "vocal_clean_score": feat["vocal_clean_score"],
                "vocal_brightness": feat["vocal_brightness"],
                "melody_label": feat["melody_label"],
                "melodic_score": feat["melodic_score"],
                "tempo_bpm": feat["tempo_bpm"],
                "groove_score": feat["groove_score"],
                "riff_heaviness": feat["riff_heaviness"],
            }
        items.append({
            "track_id": r["track_id"],
            "artist_key": r["artist_key"],
            "artist_name": r["artist_name"],
            "track_name": r["track_name"],
            "album_name": r["album_name"] or (ext["album_name"] if ext else ""),
            "release_year": r["year"] or (ext["release_year"] if ext else 0),
            "duration_sec": ext["duration_sec"] if ext else 0,
            "genre": r["genre"] or (ext["genre"] if ext else ""),
            "nb_fan": 0,
            "fan_badge": f"Vault Gem · {total_p} plays",
            "is_familiar": 1,
            "familiarity_label": "Familiar Vault Song",
            "match_pct": 96,
            "convergence_count": 1,
            "why_text": f"Played {total_p}x in your imported history · last heard {last_p}",
            "seed_breakdown": [{"name": "Your Vault", "stat": f"Last played {last_p}"}],
            "sonic_traits": sonic_traits,
            "preview_url": preview_url,
            "artwork_url": artwork_url,
            "apple_url": apple_url,
            "spotify_url": make_spotify_search_url(r["artist_name"], r["track_name"]),
            "ytm_url": ytm_url,
            "known_listens": total_p,
            "mode": "vault_rediscovery",
            "lane": lane,
        })
        if len(items) >= limit:
            break

    return {"items": items, "active_seeds": [], "mode": "vault_rediscovery", "lane": lane}


def swap_artist_track(db_path: str, current_item: dict) -> dict | None:
    tid_old = current_item.get("track_id") or ""
    artist_name = clean_artist_display(current_item.get("artist_name") or "")
    akey = current_item.get("artist_key") or normalize_artist_key(artist_name)
    if not akey or not artist_name:
        return None

    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_feedback_columns(conn)
    ensure_audio_schema(conn)
    ensure_yt_columns(conn)

    if tid_old:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """
            INSERT OR REPLACE INTO feedback (
                entity_type, entity_key, artist_key, artist_name, track_name,
                album_name, preview_url, artwork_url, apple_url, ytm_url,
                vote, created_at, lane_id, why_text, fan_badge,
                is_familiar, listened_sec, track_duration_sec, listen_pct,
                playback_source, playback_mode, used_vocal_jump
            ) VALUES ('track', ?, ?, ?, ?, ?, '', '', '', '', 0, ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid_old,
                akey,
                artist_name,
                current_item.get("track_name", ""),
                current_item.get("album_name", ""),
                ts,
                current_item.get("lane", ""),
                int(current_item.get("is_familiar") or 0),
                round(float(current_item.get("listened_sec") or 0.0), 2),
                int(current_item.get("track_duration_sec") or 0),
                round(float(current_item.get("listen_pct") or 0.0), 1),
                current_item.get("playback_source", ""),
                current_item.get("playback_mode", ""),
                int(current_item.get("used_vocal_jump") or 0),
            ),
        )
        conn.commit()

    reviewed_tracks = {
        r["entity_key"]
        for r in conn.execute("SELECT entity_key FROM feedback WHERE entity_type = 'track'")
    }
    if tid_old:
        reviewed_tracks.add(tid_old)
    library_tracks = {r["track_id"] for r in conn.execute("SELECT track_id FROM tracks")}
    allow_fam = current_item.get("mode") in ("taste_and_discovery",)

    ea_row = conn.execute("SELECT * FROM external_artists WHERE artist_key = ?", (akey,)).fetchone()
    dz_id = ea_row["deezer_id"] if ea_row else 0

    def _find_eligible(rows):
        cands = [dict(t) for t in rows]
        cands.sort(
            key=lambda t: (
                t["preview_url"] != "",
                t["rank_score"] + representative_studio_bonus(t["track_name"], t["album_name"]),
            ),
            reverse=True,
        )
        for tr in cands:
            tid = tr["ext_track_id"]
            if tid in reviewed_tracks or (not allow_fam and tid in library_tracks):
                continue
            if not tr["preview_url"]:
                continue
            if is_talking_or_filler_track(tr["track_name"], tr["album_name"], tr.get("yt_duration_sec") or tr["duration_sec"]):
                continue
            return tr
        return None

    ext_rows = conn.execute("SELECT * FROM external_tracks WHERE artist_key = ?", (akey,)).fetchall()
    chosen = _find_eligible(ext_rows)

    if not chosen:
        _, deep_it, _ = itunes_fetch_artist_tracks(artist_name, limit=24)
        deep_dz = deezer_fetch_top_tracks(dz_id, artist_name, limit=20) if dz_id else []
        merged = {t["ext_track_id"]: t for t in deep_it}
        for t in deep_dz:
            if t["ext_track_id"] not in merged:
                merged[t["ext_track_id"]] = t
            elif not merged[t["ext_track_id"]]["preview_url"] and t["preview_url"]:
                merged[t["ext_track_id"]]["preview_url"] = t["preview_url"]

        for tr in merged.values():
            conn.execute(
                """
                INSERT INTO external_tracks (
                    ext_track_id, artist_key, artist_name, track_key, track_name,
                    album_name, release_date, release_year, duration_sec, rank_score,
                    preview_url, artwork_url, apple_track_url, ytm_url, genre
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(ext_track_id) DO UPDATE SET
                    preview_url = CASE WHEN excluded.preview_url != '' THEN excluded.preview_url ELSE external_tracks.preview_url END,
                    artwork_url = CASE WHEN excluded.artwork_url != '' THEN excluded.artwork_url ELSE external_tracks.artwork_url END
                """,
                (
                    tr["ext_track_id"], tr["artist_key"], tr["artist_name"], tr["track_key"], tr["track_name"],
                    tr["album_name"], tr["release_date"], tr["release_year"], tr["duration_sec"], tr["rank_score"],
                    tr["preview_url"], tr["artwork_url"], tr["apple_track_url"], tr["ytm_url"], tr["genre"],
                ),
            )
        conn.commit()
        ext_rows = conn.execute("SELECT * FROM external_tracks WHERE artist_key = ?", (akey,)).fetchall()
        chosen = _find_eligible(ext_rows)

    conn.close()
    if not chosen:
        return None

    sonic_profile = compute_user_sonic_profile(db_path, lane=current_item.get("lane", "all"))
    audio_map = analyze_and_cache_tracks(
        db_path,
        [(chosen["ext_track_id"], chosen["preview_url"], chosen["artist_name"] or artist_name, chosen["track_name"])],
        max_workers=1,
    )
    feat = audio_map.get(chosen["ext_track_id"])
    _, sonic_pct = score_sonic_similarity(feat, sonic_profile)

    sonic_traits = None
    if feat:
        sonic_traits = {
            "sonic_match_pct": sonic_pct,
            "vocal_label": feat["vocal_label"],
            "vocal_clean_score": feat["vocal_clean_score"],
            "vocal_brightness": feat["vocal_brightness"],
            "melody_label": feat["melody_label"],
            "melodic_score": feat["melodic_score"],
            "tempo_bpm": feat["tempo_bpm"],
            "groove_score": feat["groove_score"],
            "riff_heaviness": feat["riff_heaviness"],
        }

    disp_a = chosen["artist_name"] or artist_name
    apple_url = chosen["apple_track_url"] or (ea_row["apple_artist_url"] if ea_row else "") or (
        f"music://music.apple.com/us/search?term={urllib.parse.quote(disp_a + ' ' + chosen['track_name'])}"
    )

    return {
        "track_id": chosen["ext_track_id"],
        "artist_key": akey,
        "artist_name": disp_a,
        "track_name": chosen["track_name"],
        "album_name": chosen["album_name"],
        "release_year": chosen["release_year"] or 0,
        "duration_sec": chosen.get("yt_duration_sec") or chosen["duration_sec"],
        "yt_video_id": chosen.get("yt_video_id") or "",
        "yt_fallbacks": [x for x in (chosen.get("yt_fallbacks") or "").split(",") if x],
        "genre": chosen["genre"] or current_item.get("genre", ""),
        "nb_fan": current_item.get("nb_fan", 0),
        "fan_badge": current_item.get("fan_badge", ""),
        "is_familiar": int(current_item.get("is_familiar") or 0),
        "familiarity_label": current_item.get("familiarity_label", ""),
        "match_pct": current_item.get("match_pct", 85),
        "convergence_count": current_item.get("convergence_count", 1),
        "why_text": current_item.get("why_text", ""),
        "seed_breakdown": current_item.get("seed_breakdown", []),
        "sonic_traits": sonic_traits,
        "preview_url": chosen["preview_url"],
        "artwork_url": chosen["artwork_url"] or current_item.get("artwork_url", ""),
        "apple_url": apple_url,
        "spotify_url": make_spotify_search_url(disp_a, chosen["track_name"]),
        "ytm_url": chosen["ytm_url"] or make_ytm_search_url(disp_a, chosen["track_name"]),
        "known_listens": current_item.get("known_listens", 0),
        "mode": current_item.get("mode", "taste_and_discovery"),
        "lane": current_item.get("lane", "all"),
    }
