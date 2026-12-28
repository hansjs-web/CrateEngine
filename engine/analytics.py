import glob
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

from .audio_dna import ensure_audio_schema
from .clusters import get_sonic_lanes
from .recommender import (
    DISLIKE_REASONS_CATALOG,
    LIKE_REASONS_CATALOG,
    compute_adaptive_trait_profile,
    ensure_feedback_columns,
)

ANALYTICS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS recommendation_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    mode TEXT NOT NULL,
    lane TEXT NOT NULL,
    obscurity INTEGER DEFAULT 55,
    vocal_pref TEXT DEFAULT 'any',
    returned_count INTEGER DEFAULT 0,
    avg_match_pct REAL DEFAULT 0,
    avg_convergence REAL DEFAULT 0,
    latency_ms INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS analytics_history_cache (
    cache_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    computed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ui_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    source TEXT DEFAULT 'ui',
    detail TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_ui_events_action ON ui_events(action);
"""


def ensure_analytics_schema(conn: sqlite3.Connection):
    conn.executescript(ANALYTICS_SCHEMA_SQL)
    ensure_feedback_columns(conn)
    conn.commit()


def invalidate_temporal_cache(db_path: str):
    if not os.path.exists(db_path):
        return
    conn = sqlite3.connect(db_path)
    ensure_analytics_schema(conn)
    conn.execute("DELETE FROM analytics_history_cache")
    conn.commit()
    conn.close()


def log_ui_event(db_path: str, category: str, action: str, source: str = "ui", detail: str = ""):
    if not action:
        return
    conn = sqlite3.connect(db_path)
    ensure_analytics_schema(conn)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO ui_events (created_at, category, action, source, detail) VALUES (?,?,?,?,?)",
        (ts, category or "general", action, source or "ui", (detail or "")[:120]),
    )
    conn.commit()
    conn.close()


def log_recommendation_run(
    db_path: str,
    mode: str,
    lane: str,
    obscurity: int,
    vocal_pref: str,
    items: list[dict],
    latency_ms: int,
):
    conn = sqlite3.connect(db_path)
    ensure_analytics_schema(conn)
    cnt = len(items)
    avg_match = round(sum(it.get("match_pct", 0) for it in items) / cnt, 1) if cnt else 0.0
    avg_conv = round(sum(it.get("convergence_count", 1) for it in items) / cnt, 2) if cnt else 0.0
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        """
        INSERT INTO recommendation_runs (
            created_at, mode, lane, obscurity, vocal_pref,
            returned_count, avg_match_pct, avg_convergence, latency_ms
        ) VALUES (?,?,?,?,?,?,?,?,?)
        """,
        (ts, mode, lane, obscurity, vocal_pref, cnt, avg_match, avg_conv, latency_ms),
    )
    conn.commit()
    conn.close()


def _compute_raw_temporal_history(data_dir: str) -> dict:
    years_sp = Counter()
    years_sp_hrs = defaultdict(float)
    years_am_added = Counter()
    years_am_played = Counter()
    years_yt = Counter()

    hours_clock = [0] * 24
    weekdays = [0] * 7

    sp_files = sorted(glob.glob(os.path.join(data_dir, "spotify", "Streaming_History_Audio_*.json")))
    for fpath in sp_files:
        try:
            with open(fpath, "r", encoding="utf-8") as fh:
                rows = json.load(fh)
        except Exception:
            continue
        for r in rows:
            if not r.get("master_metadata_track_name"):
                continue
            ms = int(r.get("ms_played") or 0)
            ts = r.get("ts") or ""
            if len(ts) >= 4 and ts[:4].isdigit():
                yr = ts[:4]
                if ms >= 30000:
                    years_sp[yr] += 1
                years_sp_hrs[yr] += ms / 3_600_000.0
            if ms >= 45000 and len(ts) >= 16:
                try:
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
                    hours_clock[dt.hour] += 1
                    weekdays[dt.weekday()] += 1
                except ValueError:
                    pass

    am_path = os.path.join(data_dir, "apple_music", "tracks.json")
    if os.path.exists(am_path):
        try:
            with open(am_path, "r", encoding="utf-8") as fh:
                am_rows = json.load(fh)
            for item in am_rows:
                ad = (item.get("added_date") or "")[:4]
                lp = (item.get("last_played_date") or "")[:4]
                if ad.isdigit() and int(ad) >= 2010:
                    years_am_added[ad] += 1
                if lp.isdigit() and int(lp) >= 2010:
                    years_am_played[lp] += 1
        except Exception:
            pass

    yt_path = os.path.join(data_dir, "youtube", "history", "watch-history.html")
    if os.path.exists(yt_path):
        try:
            with open(yt_path, "r", encoding="utf-8", errors="replace") as fh:
                raw_html = fh.read()
            cards = raw_html.split('<div class="outer-cell ')
            yr_re = re.compile(r"<br>[A-Z][a-z]{2}\s+\d{1,2},\s+(\d{4}),")
            for card in cards[1:]:
                is_music = ("YouTube Music<br>" in card) or ("music.youtube.com" in card) or (" - Topic</a>" in card)
                if not is_music:
                    continue
                m = yr_re.search(card)
                if m:
                    years_yt[m.group(1)] += 1
        except Exception:
            pass

    yt_jpath = os.path.join(data_dir, "youtube", "history", "watch-history.json")
    if os.path.exists(yt_jpath):
        try:
            with open(yt_jpath, "r", encoding="utf-8", errors="replace") as fh:
                for entry in json.load(fh):
                    if isinstance(entry, dict):
                        tm = (entry.get("time") or "")[:4]
                        if tm.isdigit():
                            years_yt[tm] += 1
        except Exception:
            pass

    all_years = sorted(
        set(years_sp.keys()) | set(years_am_played.keys()) | set(years_am_added.keys()) | set(years_yt.keys())
    )
    all_years = [y for y in all_years if "2010" <= y <= "2027"]

    timeline = []
    for y in all_years:
        timeline.append({
            "year": y,
            "spotify_plays": years_sp[y],
            "spotify_hours": round(years_sp_hrs[y], 1),
            "apple_activity": years_am_played[y] or years_am_added[y],
            "apple_added": years_am_added[y],
            "youtube_plays": years_yt[y],
        })

    return {
        "timeline": timeline,
        "hours_clock": hours_clock,
        "weekdays": weekdays,
    }


def get_cached_temporal_history(conn: sqlite3.Connection, data_dir: str) -> dict:
    row = conn.execute(
        "SELECT payload_json FROM analytics_history_cache WHERE cache_key = 'temporal_v2'"
    ).fetchone()
    if row:
        return json.loads(row[0])
    payload = _compute_raw_temporal_history(data_dir)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT OR REPLACE INTO analytics_history_cache VALUES ('temporal_v2', ?, ?)",
        (json.dumps(payload), ts),
    )
    conn.commit()
    return payload


def _compute_chronological_swap_diagnostics(conn: sqlite3.Connection) -> dict:
    rows = conn.execute(
        """
        SELECT rowid, artist_key, artist_name, vote, created_at
        FROM feedback
        WHERE artist_key != ''
          AND artist_key IN (SELECT DISTINCT artist_key FROM feedback WHERE vote = 0 AND artist_key != '')
        ORDER BY artist_key, created_at ASC, rowid ASC
        """
    ).fetchall()

    by_artist = defaultdict(list)
    for r in rows:
        by_artist[r["artist_key"]].append(r)

    tested = len(by_artist)
    rescued = 0
    subsequently_disliked = 0
    awaiting_eval = 0
    swaps_before_like_counts = []

    for _, evs in by_artist.items():
        first_swap_idx = next((i for i, e in enumerate(evs) if int(e["vote"]) == 0), None)
        if first_swap_idx is None:
            continue
        after_events = evs[first_swap_idx + 1:]
        first_post_like_offset = next((j for j, e in enumerate(after_events) if int(e["vote"]) >= 1), None)

        if first_post_like_offset is not None:
            rescued += 1
            upto_like = evs[: first_swap_idx + 1 + first_post_like_offset]
            swaps_cnt = sum(1 for e in upto_like if int(e["vote"]) == 0)
            swaps_before_like_counts.append(swaps_cnt)
        elif any(int(e["vote"]) < 0 for e in after_events):
            subsequently_disliked += 1
        else:
            awaiting_eval += 1

    avg_swaps = (
        round(sum(swaps_before_like_counts) / len(swaps_before_like_counts), 2)
        if swaps_before_like_counts
        else 0.0
    )

    return {
        "tested_bands": tested,
        "rescued_bands": rescued,
        "subsequently_disliked_bands": subsequently_disliked,
        "awaiting_eval_bands": awaiting_eval,
        "rescue_rate_pct": round(100.0 * rescued / tested, 1) if tested else 0.0,
        "avg_swaps_before_like": avg_swaps,
    }


def build_analytics_payload(data_dir: str, db_path: str) -> dict:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_analytics_schema(conn)
    ensure_feedback_columns(conn)
    ensure_audio_schema(conn)

    lanes = get_sonic_lanes(db_path)
    lane_meta = {l["id"]: l for l in lanes}

    known_history_artists = {
        r[0] for r in conn.execute("SELECT artist_key FROM artists WHERE is_rejected = 0").fetchall()
    }
    known_history_tracks = {
        r[0] for r in conn.execute("SELECT track_id FROM tracks").fetchall()
    }
    seed_pool_artists = {
        r[0] for r in conn.execute("SELECT artist_key FROM artists WHERE is_rejected = 0 AND affinity_score >= 8").fetchall()
    }

    fb_rows = conn.execute(
        """
        SELECT f.rowid AS seq_id, f.entity_type, f.entity_key, f.artist_key, f.artist_name,
               f.track_name, f.vote, f.created_at, f.lane_id, f.match_pct, f.convergence_count,
               f.mode, f.dislike_reason, f.like_reasons, f.is_familiar,
               f.listened_sec, f.track_duration_sec, f.listen_pct,
               f.playback_source, f.playback_mode, f.used_vocal_jump,
               ea.nb_fan,
               af.melodic_score, af.vocal_clean_score, af.vocal_brightness,
               af.tempo_bpm, af.groove_score, af.riff_heaviness, af.dynamic_drama
        FROM feedback f
        LEFT JOIN external_artists ea ON ea.artist_key = f.artist_key
        LEFT JOIN audio_features af ON af.track_id = f.entity_key
        WHERE f.vote != 0
        ORDER BY f.created_at ASC, f.rowid ASC
        """
    ).fetchall()

    artist_conv_cache = {}
    for r in fb_rows:
        ak = r["artist_key"]
        if ak not in artist_conv_cache:
            c_cnt = r["convergence_count"] or 0
            if c_cnt <= 0:
                nbrs = conn.execute(
                    "SELECT seed_artist_key FROM external_relations WHERE related_artist_key = ?",
                    (ak,),
                ).fetchall()
                c_cnt = sum(1 for n in nbrs if n[0] in seed_pool_artists)
            artist_conv_cache[ak] = max(1, c_cnt)

    learning_curve = []
    window_size = 15
    votes_binary = []
    likes_total = 0
    passes_total = 0

    fam_likes, fam_passes = 0, 0
    unfam_likes, unfam_passes = 0, 0

    by_lane_votes = defaultdict(lambda: {"likes": 0, "passes": 0})
    by_conv_tier = defaultdict(lambda: {"likes": 0, "passes": 0})
    by_fan_tier = defaultdict(lambda: {"likes": 0, "passes": 0})

    liked_traits = defaultdict(list)
    passed_traits = defaultdict(list)
    trait_keys = (
        "vocal_clean_score",
        "melodic_score",
        "vocal_brightness",
        "groove_score",
        "riff_heaviness",
        "dynamic_drama",
    )

    for idx, r in enumerate(fb_rows, 1):
        is_pos = 1 if int(r["vote"]) >= 1 else 0
        votes_binary.append(is_pos)
        if is_pos:
            likes_total += 1
        else:
            passes_total += 1

        prob_familiar = bool(r["is_familiar"]) or (r["artist_key"] in known_history_artists) or (r["entity_key"] in known_history_tracks)
        if prob_familiar:
            if is_pos:
                fam_likes += 1
            else:
                fam_passes += 1
        else:
            if is_pos:
                unfam_likes += 1
            else:
                unfam_passes += 1

        win_slice = votes_binary[max(0, len(votes_binary) - window_size):]
        rolling_pct = round(100.0 * sum(win_slice) / len(win_slice), 1)
        cum_pct = round(100.0 * likes_total / idx, 1)

        learning_curve.append({
            "index": idx,
            "artist": r["artist_name"],
            "track": r["track_name"],
            "vote": is_pos,
            "is_familiar": 1 if prob_familiar else 0,
            "rolling_hit_pct": rolling_pct,
            "cumulative_hit_pct": cum_pct,
            "lane_id": r["lane_id"] or "all",
            "timestamp": r["created_at"],
        })

        lid = r["lane_id"] if r["lane_id"] in lane_meta else "other"
        if is_pos:
            by_lane_votes[lid]["likes"] += 1
        else:
            by_lane_votes[lid]["passes"] += 1

        conv = artist_conv_cache.get(r["artist_key"], 1)
        conv_bucket = "1 Seed Link" if conv == 1 else ("2 Seed Bridge" if conv == 2 else "3+ Seeds Converging")
        if is_pos:
            by_conv_tier[conv_bucket]["likes"] += 1
        else:
            by_conv_tier[conv_bucket]["passes"] += 1

        fans = r["nb_fan"] or 0
        if fans <= 0 or fans < 5000:
            ftier = "Deep Underground (<5K)"
        elif fans < 35000:
            ftier = "Underground (5K–35K)"
        elif fans < 180000:
            ftier = "Cult Favorite (35K–180K)"
        else:
            ftier = "Established (180K+)"
        if is_pos:
            by_fan_tier[ftier]["likes"] += 1
        else:
            by_fan_tier[ftier]["passes"] += 1

        if r["melodic_score"] is not None:
            target_dict = liked_traits if is_pos else passed_traits
            for tk in trait_keys:
                if r[tk] is not None:
                    target_dict[tk].append(float(r[tk]))
            if r["tempo_bpm"]:
                target_dict["tempo_bpm"].append(float(r["tempo_bpm"]))

    total_rated = likes_total + passes_total
    overall_hit_rate = round(100.0 * likes_total / total_rated, 1) if total_rated else 0.0
    fam_total = fam_likes + fam_passes
    unfam_total = unfam_likes + unfam_passes

    approval_metrics = {
        "overall": {
            "likes": likes_total,
            "passes": passes_total,
            "total": total_rated,
            "approval_pct": overall_hit_rate,
            "subtitle": "How accurately the engine understands your taste",
        },
        "familiar": {
            "likes": fam_likes,
            "passes": fam_passes,
            "total": fam_total,
            "approval_pct": round(100.0 * fam_likes / fam_total, 1) if fam_total else None,
            "subtitle": "Preference prediction accuracy within your imported history & seeds",
        },
        "unfamiliar": {
            "likes": unfam_likes,
            "passes": unfam_passes,
            "total": unfam_total,
            "approval_pct": round(100.0 * unfam_likes / unfam_total, 1) if unfam_total else None,
            "subtitle": "Discovery success rate on artists absent from your imported sources",
        },
        "methodology_note": (
            "Familiarity is estimated automatically from your imported streaming history and onboarding seeds. "
            "Because offline listening (vinyl, CDs, radio, concerts) is not in streaming exports, this split is an approximation. "
            "Familiar hits are never penalized—they actively validate and sharpen the preference model."
        ),
    }

    early_slice = votes_binary[: min(25, len(votes_binary))]
    recent_slice = votes_binary[max(0, len(votes_binary) - 25):]
    early_hit_rate = round(100.0 * sum(early_slice) / len(early_slice), 1) if early_slice else 0.0
    recent_hit_rate = round(100.0 * sum(recent_slice) / len(recent_slice), 1) if recent_slice else 0.0
    trend_delta = round(recent_hit_rate - early_hit_rate, 1)

    all_fb_with_swaps = conn.execute(
        """
        SELECT vote, listened_sec, track_duration_sec, listen_pct,
               playback_source, playback_mode, used_vocal_jump
        FROM feedback
        WHERE playback_source != '' OR listened_sec > 0
        """
    ).fetchall()

    like_secs, like_pcts = [], []
    pass_secs, pass_pcts = [], []
    swap_secs, swap_pcts = [], []
    src_counter = Counter()
    mode_counter = Counter()
    jump_used_cnt = 0

    for tr in all_fb_with_swaps:
        v = int(tr["vote"])
        lsec = float(tr["listened_sec"] or 0.0)
        lpct = float(tr["listen_pct"] or 0.0)
        psrc = (tr["playback_source"] or "unplayed").strip()
        pmode = (tr["playback_mode"] or "unknown").strip()
        src_counter[psrc] += 1
        mode_counter[pmode] += 1
        if int(tr["used_vocal_jump"] or 0) > 0:
            jump_used_cnt += 1

        if psrc != "unplayed" and lsec > 0:
            if v >= 1:
                like_secs.append(lsec)
                like_pcts.append(lpct)
            elif v < 0:
                pass_secs.append(lsec)
                pass_pcts.append(lpct)
            else:
                swap_secs.append(lsec)
                swap_pcts.append(lpct)

    def _mean(lst):
        return round(sum(lst) / len(lst), 1) if lst else 0.0

    tracked_n = len(all_fb_with_swaps)
    listening_telemetry = {
        "tracked_ratings": tracked_n,
        "avg_like_sec": _mean(like_secs),
        "avg_like_pct": _mean(like_pcts),
        "avg_pass_sec": _mean(pass_secs),
        "avg_pass_pct": _mean(pass_pcts),
        "avg_swap_sec": _mean(swap_secs),
        "avg_swap_pct": _mean(swap_pcts),
        "vocal_jump_count": jump_used_cnt,
        "vocal_jump_pct": round(100.0 * jump_used_cnt / tracked_n, 1) if tracked_n else 0.0,
        "sources": [
            {"label": "YouTube Full Stream", "key": "youtube", "count": src_counter.get("youtube", 0)},
            {"label": "Apple / Deezer 30s Preview", "key": "apple_preview", "count": src_counter.get("apple_preview", 0)},
            {"label": "Rated Without Playing (Familiar / Instant)", "key": "unplayed", "count": src_counter.get("unplayed", 0)},
        ],
        "modes": [
            {"label": "Full Song Mode", "key": "full_song", "count": mode_counter.get("full_song", 0)},
            {"label": "Intro Skipped Clip", "key": "intro_skipped", "count": mode_counter.get("intro_skipped", 0)},
            {"label": "Timed Clip (From 0:00 / 30s)", "key": "timed_clip", "count": mode_counter.get("timed_clip", 0)},
        ],
    }

    lane_performance = []
    for l in lanes:
        lid = l["id"]
        lv = by_lane_votes[lid]
        tot = lv["likes"] + lv["passes"]
        lane_performance.append({
            "id": lid,
            "name": l["name"],
            "color": l["color"],
            "likes": lv["likes"],
            "passes": lv["passes"],
            "total": tot,
            "hit_rate": round(100.0 * lv["likes"] / tot, 1) if tot else None,
        })

    conv_order = ["1 Seed Link", "2 Seed Bridge", "3+ Seeds Converging"]
    convergence_calibration = []
    for label in conv_order:
        cv = by_conv_tier[label]
        tot = cv["likes"] + cv["passes"]
        convergence_calibration.append({
            "tier": label,
            "likes": cv["likes"],
            "passes": cv["passes"],
            "total": tot,
            "hit_rate": round(100.0 * cv["likes"] / tot, 1) if tot else 0.0,
        })

    fan_order = [
        "Deep Underground (<5K)",
        "Underground (5K–35K)",
        "Cult Favorite (35K–180K)",
        "Established (180K+)",
    ]
    obscurity_calibration = []
    for label in fan_order:
        fv = by_fan_tier[label]
        tot = fv["likes"] + fv["passes"]
        obscurity_calibration.append({
            "tier": label,
            "likes": fv["likes"],
            "passes": fv["passes"],
            "total": tot,
            "hit_rate": round(100.0 * fv["likes"] / tot, 1) if tot else 0.0,
        })

    base_audio = conn.execute(
        """
        SELECT af.*
        FROM tracks t
        JOIN audio_features af ON af.track_id = t.track_id
        JOIN artists a ON a.artist_key = t.artist_key
        WHERE a.is_rejected = 0
        LIMIT 120
        """
    ).fetchall()
    lib_traits = defaultdict(list)
    for r in base_audio:
        for tk in trait_keys:
            lib_traits[tk].append(float(r[tk]))
        if r["tempo_bpm"]:
            lib_traits["tempo_bpm"].append(float(r["tempo_bpm"]))

    def _avg(lst, fallback=50.0):
        return round(sum(lst) / len(lst), 1) if lst else fallback

    trait_labels = [
        ("vocal_clean_score", "Vocal Smoothness"),
        ("melodic_score", "Melodic Richness"),
        ("vocal_brightness", "Register Brightness"),
        ("groove_score", "Groove Pocket"),
        ("riff_heaviness", "Sonic Punch / Heaviness"),
        ("dynamic_drama", "Dynamic Contrast"),
    ]
    acoustic_comparison = []
    for tk, friendly in trait_labels:
        l_val = _avg(liked_traits[tk])
        p_val = _avg(passed_traits[tk])
        b_val = _avg(lib_traits[tk])
        acoustic_comparison.append({
            "key": tk,
            "label": friendly,
            "liked_avg": l_val,
            "passed_avg": p_val,
            "library_avg": b_val,
            "delta": round(l_val - p_val, 1),
        })

    recent_runs = [
        dict(r)
        for r in conn.execute("SELECT * FROM recommendation_runs ORDER BY run_id DESC LIMIT 15").fetchall()
    ]

    UI_BUTTON_CATALOG = [
        ("like_track", "👍 Like Artist", "triage", "#10b981"),
        ("pass_track", "👎 Pass Track", "triage", "#ef4444"),
        ("swap_song", "🔄 Swap Song (0-Penalty)", "triage", "#3b82f6"),
        ("star_crate", "★ Star to Crate", "triage", "#f59e0b"),
        ("play_preview", "▶ Play / Pause", "playback", "#8b5cf6"),
        ("jump_25s", "+25s 🎤 Intro Jump", "playback", "#f59e0b"),
        ("next_prev_track", "⏭ / ⏮ Next & Prev", "playback", "#64748b"),
        ("auto_radio", "▶ Auto-Dig Radio", "playback", "#10b981"),
        ("clip_mode_change", "⏱ Clip Length Change", "playback", "#3b82f6"),
        ("open_apple_music", " Open in Apple Music", "handoff", "#fa2d48"),
        ("open_spotify", "🟢 Open in Spotify", "handoff", "#1db954"),
        ("open_ytm", "▶ Open in YouTube Music", "handoff", "#ff0033"),
        ("export_playlist", "⬇ Playlist Export / Sync", "handoff", "#10b981"),
        ("spin_crate", "🎲 Spin Fresh Crate", "steering", "#f59e0b"),
        ("switch_lane", "🧭 Sonic Lane Switch", "steering", "#ec4899"),
        ("switch_mode", "✨ Discovery Mode Switch", "steering", "#8b5cf6"),
        ("adjust_dial", "🎛 Underground / Era / Vocal Filter", "steering", "#3b82f6"),
        ("custom_seed", "🎯 Custom Artist Seed", "steering", "#10b981"),
    ]

    raw_action_counts = {
        r[0]: r[1]
        for r in conn.execute("SELECT action, COUNT(*) FROM ui_events GROUP BY action").fetchall()
    }
    source_counts = {
        r[0]: r[1]
        for r in conn.execute("SELECT source, COUNT(*) FROM ui_events GROUP BY source").fetchall()
    }
    total_ui_clicks = sum(raw_action_counts.values())

    button_stats = []
    for act_key, label, cat, color in UI_BUTTON_CATALOG:
        cnt = raw_action_counts.get(act_key, 0)
        button_stats.append({
            "action": act_key,
            "label": label,
            "category": cat,
            "color": color,
            "clicks": cnt,
            "share_pct": round(100.0 * cnt / total_ui_clicks, 1) if total_ui_clicks else 0.0,
        })

    swap_diag = _compute_chronological_swap_diagnostics(conn)

    ui_telemetry = {
        "total_clicks": total_ui_clicks,
        "buttons": button_stats,
        "sources": [
            {"source": "Card Clicks", "key": "card", "clicks": source_counts.get("card", 0)},
            {"source": "Control Deck / Filters", "key": "control", "clicks": source_counts.get("control", 0)},
            {"source": "Bottom Player Bar", "key": "deck", "clicks": source_counts.get("deck", 0)},
            {"source": "Keyboard Shortcuts", "key": "keyboard", "clicks": source_counts.get("keyboard", 0)},
        ],
        "swap_diagnostics": swap_diag,
        "swap_artists_tested": swap_diag["tested_bands"],
        "swap_artists_rescued": swap_diag["rescued_bands"],
        "swap_rescue_pct": swap_diag["rescue_rate_pct"],
    }

    like_reason_counts = Counter()
    tagged_likes_total = 0
    for r in conn.execute("SELECT like_reasons FROM feedback WHERE vote >= 1 AND like_reasons != ''"):
        tags = [x.strip() for x in (r[0] or "").split(",") if x.strip()]
        if tags:
            tagged_likes_total += 1
            for t in tags:
                like_reason_counts[t] += 1

    like_reasons_out = []
    for lkey, label in LIKE_REASONS_CATALOG.items():
        cnt = like_reason_counts.get(lkey, 0)
        like_reasons_out.append({
            "key": lkey,
            "label": label,
            "count": cnt,
            "share_pct": round(100.0 * cnt / max(1, tagged_likes_total), 1) if tagged_likes_total else 0.0,
        })
    like_reasons_out.sort(key=lambda x: -x["count"])

    reason_counts = Counter()
    for r in conn.execute("SELECT dislike_reason FROM feedback WHERE vote < 0"):
        rk = (r[0] or "").strip() or "general"
        reason_counts[rk] += 1

    adaptive_global = compute_adaptive_trait_profile(conn, lane="all")
    diag_map = adaptive_global.get("diagnostics", {})

    REASON_TO_TRAIT = {
        "harsh_vocals": "harsh_vocals",
        "no_melody": "low_melody",
        "too_slow": "slow_tempo",
        "too_chaotic": "fast_chaotic",
        "too_bluesy": "bluesy",
        "too_pop": "soft_pop",
    }

    REASON_EFFECT_NOTES = {
        "harsh_vocals": "Explicit (1.80x) on harsh/abrasive vocals ONLY · 0.0 penalty on instrumentation, melody, groove, or neighbors",
        "weak_clean_vocal": "Artist-only vocalist objection · 0.0 impact on ANY sonic trait, 24-D audio dimension, or neighbor",
        "no_melody": "Explicit (1.80x) on low-melody ONLY · 0.0 penalty on incidental vocals, tempo, or punch",
        "too_slow": "Explicit (1.80x) on <96 BPM ONLY · 0.0 penalty on incidental tone, vocals, or melody",
        "too_chaotic": "Explicit (1.80x) on >166 BPM low-groove ONLY · 0.0 penalty on unrelated sonics",
        "too_bluesy": "Explicit (1.80x) on acoustic/rootsy trait outside roots lanes ONLY · 0.0 penalty on unrelated sonics",
        "too_pop": "Explicit (1.80x) on soft/commercial trait ONLY · 0.0 penalty on high melody or clean vocals",
        "bad_production": "Recording-only (-15% artist nudge) · 0.0 impact on ANY sonic trait, 24-D vector, or neighbor",
        "wrong_genre": "Lane-routing only (-65% in mismatched lane) · 0.0 impact on ANY sonic trait or other lanes",
        "general": "General Pass (0.55x broad evidence across exhibited traits + 0.75x 24-D repulsion + neighbor dampening)",
    }

    tot_dislikes = sum(reason_counts.values())
    dislike_reasons_out = []
    for rkey, label in DISLIKE_REASONS_CATALOG.items():
        cnt = reason_counts.get(rkey, 0)
        t_key = REASON_TO_TRAIT.get(rkey)
        tdiag = diag_map.get(t_key) if t_key else None
        dislike_reasons_out.append({
            "key": rkey,
            "label": label,
            "count": cnt,
            "share_pct": round(100.0 * cnt / tot_dislikes, 1) if tot_dislikes else 0.0,
            "effect": REASON_EFFECT_NOTES.get(rkey, ""),
            "active_multiplier": tdiag["multiplier"] if tdiag else None,
            "trait_approval_pct": tdiag["approval_pct"] if tdiag else None,
        })
    dislike_reasons_out.sort(key=lambda x: (-x["count"], x["key"] == "general"))

    temporal = get_cached_temporal_history(conn, data_dir)

    lane_share_rows = conn.execute(
        """
        SELECT cluster_id,
               COUNT(*) AS artist_count,
               ROUND(SUM(total_effective_plays), 0) AS effective_plays,
               SUM(sp_plays) AS sp_plays,
               SUM(am_plays) AS am_plays,
               SUM(yt_plays) AS yt_plays
        FROM artists
        WHERE is_rejected = 0
        GROUP BY cluster_id
        """
    ).fetchall()
    total_eff = sum(r["effective_plays"] or 0 for r in lane_share_rows) or 1.0
    taste_lanes = []
    for r in lane_share_rows:
        lid = r["cluster_id"]
        meta = lane_meta.get(lid, {"name": lid, "color": "#64748b"})
        eff = r["effective_plays"] or 0
        taste_lanes.append({
            "id": lid,
            "name": meta["name"],
            "color": meta["color"],
            "artist_count": r["artist_count"],
            "effective_plays": int(eff),
            "share_pct": round(100.0 * eff / total_eff, 1),
            "sp_plays": r["sp_plays"] or 0,
            "am_plays": r["am_plays"] or 0,
            "yt_plays": r["yt_plays"] or 0,
        })
    taste_lanes.sort(key=lambda x: x["effective_plays"], reverse=True)

    overlap_counts = Counter()
    for r in conn.execute("SELECT sp_plays, am_plays, am_library_tracks, yt_plays, yt_playlist_hits FROM artists WHERE is_rejected = 0"):
        sp = r["sp_plays"] > 0
        am = (r["am_plays"] > 0) or (r["am_library_tracks"] > 0)
        yt = (r["yt_plays"] > 0) or (r["yt_playlist_hits"] > 0)
        if sp and am and yt:
            overlap_counts["All 3 Platforms"] += 1
        elif sp and am:
            overlap_counts["Spotify + Apple Music"] += 1
        elif am and yt:
            overlap_counts["Apple Music + YouTube"] += 1
        elif sp and yt:
            overlap_counts["Spotify + YouTube"] += 1
        elif am:
            overlap_counts["Apple Music Only"] += 1
        elif sp:
            overlap_counts["Spotify Only"] += 1
        elif yt:
            overlap_counts["YouTube / YTM Only"] += 1
        else:
            overlap_counts["Manual Onboarding Seeds"] += 1

    loyal_artists = [
        dict(r)
        for r in conn.execute(
            """
            SELECT display_name, cluster_id, sp_plays, sp_skips, am_plays, yt_plays,
                   ROUND(100.0 * sp_plays / (sp_plays + sp_skips), 1) AS completion_pct
            FROM artists
            WHERE sp_plays >= 20 AND is_rejected = 0
            ORDER BY completion_pct DESC, sp_plays DESC
            LIMIT 10
            """
        ).fetchall()
    ]

    high_skip_artists = [
        dict(r)
        for r in conn.execute(
            """
            SELECT display_name, sp_plays, sp_skips, am_skips,
                   ROUND(100.0 * (sp_skips + am_skips) / (sp_plays + am_plays + sp_skips + am_skips), 1) AS skip_pct
            FROM artists
            WHERE (sp_skips + am_skips) >= 8 AND (sp_plays + am_plays + sp_skips + am_skips) >= 12
            ORDER BY skip_pct DESC, (sp_skips + am_skips) DESC
            LIMIT 10
            """
        ).fetchall()
    ]

    conn.close()

    return {
        "engine_health": {
            "total_rated": total_rated,
            "likes_total": likes_total,
            "passes_total": passes_total,
            "overall_hit_rate": overall_hit_rate,
            "approval_metrics": approval_metrics,
            "listening_telemetry": listening_telemetry,
            "early_hit_rate": early_hit_rate,
            "recent_hit_rate": recent_hit_rate,
            "trend_delta": trend_delta,
            "liked_bpm_avg": _avg(liked_traits["tempo_bpm"], 120.0),
            "passed_bpm_avg": _avg(passed_traits["tempo_bpm"], 120.0),
            "learning_curve": learning_curve,
            "lane_performance": lane_performance,
            "convergence_calibration": convergence_calibration,
            "obscurity_calibration": obscurity_calibration,
            "acoustic_comparison": acoustic_comparison,
            "recent_runs": recent_runs,
            "ui_telemetry": ui_telemetry,
            "like_reasons": like_reasons_out,
            "tagged_likes_total": tagged_likes_total,
            "dislike_reasons": dislike_reasons_out,
            "adaptive_traits": diag_map,
        },
        "taste_insights": {
            "timeline": temporal["timeline"],
            "hours_clock": temporal["hours_clock"],
            "weekdays": temporal["weekdays"],
            "taste_lanes": taste_lanes,
            "platform_overlap": [{"label": k, "count": v} for k, v in overlap_counts.most_common()],
            "loyal_artists": loyal_artists,
            "high_skip_artists": high_skip_artists,
        },
    }


def build_beta_feedback_markdown(data_dir: str, db_path: str) -> str:
    """
    Generate a compact, privacy-respecting Markdown diagnostics report (no personal file paths
    or raw song history) that a beta tester can share back to help guide future iOS/macOS app design.
    """
    payload = build_analytics_payload(data_dir, db_path)
    eh = payload["engine_health"]
    ti = payload["taste_insights"]
    am = eh["approval_metrics"]
    lt = eh["listening_telemetry"]
    ut = eh["ui_telemetry"]
    sd = ut["swap_diagnostics"]

    lines = [
        "# CrateEngine — Beta Tester Diagnostics Snapshot",
        f"- **Generated (UTC):** {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}Z",
        f"- **Platform:** `{sys.platform}`",
        f"- **Total Explicit Ratings:** `{eh['total_rated']}` (`{eh['likes_total']}` 👍 / `{eh['passes_total']}` 👎)",
        "",
        "## 1. Approval & Discovery Accuracy",
        f"- **Overall Approval Rate (Taste Model):** `{am['overall']['approval_pct']}%` (`{am['overall']['likes']}` / `{am['overall']['total']}`)",
        f"- **Familiar Music Approval Rate:** `{am['familiar']['approval_pct'] if am['familiar']['approval_pct'] is not None else 'N/A'}%` (`{am['familiar']['total']}` rated)",
        f"- **Unfamiliar Music Approval Rate (Discovery):** `{am['unfamiliar']['approval_pct'] if am['unfamiliar']['approval_pct'] is not None else 'N/A'}%` (`{am['unfamiliar']['total']}` rated)",
        f"- **Trajectory (Latest 25 vs. First 25):** `{eh['recent_hit_rate']}%` vs `{eh['early_hit_rate']}%` (`{eh['trend_delta']:+.1f}%`)",
        "",
        "## 2. Chronological Swap-Song Diagnostics",
        f"- **Swapped Artists Tested:** `{sd['tested_bands']}`",
        f"- **Chronological Rescue Rate:** `{sd['rescue_rate_pct']}%` (`{sd['rescued_bands']}` rescued, `{sd['subsequently_disliked_bands']}` disliked after swap, `{sd['awaiting_eval_bands']}` awaiting)",
        f"- **Avg Swaps Before Positive Rating:** `{sd['avg_swaps_before_like']}`",
        "",
        "## 3. Listening Telemetry (Analytics-Only)",
        f"- **Tracked Actions:** `{lt['tracked_ratings']}`",
        f"- **Avg Heard Before 👍 Like:** `{lt['avg_like_sec']}s` (`{lt['avg_like_pct']}%` of track)",
        f"- **Avg Heard Before 👎 Pass:** `{lt['avg_pass_sec']}s` (`{lt['avg_pass_pct']}%` of track)",
        f"- **+25s Intro Jump Usage:** `{lt['vocal_jump_count']}` (`{lt['vocal_jump_pct']}%`)",
        "",
        "## 4. Auto-Generated Sonic Lanes & Hit Rates",
    ]
    for lp in eh["lane_performance"]:
        hr = f"{lp['hit_rate']}%" if lp["hit_rate"] is not None else "No votes yet"
        lines.append(f"- **{lp['name']}**: `{hr}` (`{lp['likes']}` 👍 / `{lp['passes']}` 👎)")

    lines.append("")
    lines.append("## 5. Top UI Controls Used vs. Untouched (0-Click)")
    used_btns = [b for b in ut["buttons"] if b["clicks"] > 0]
    unused_btns = [b["label"] for b in ut["buttons"] if b["clicks"] == 0]
    for b in sorted(used_btns, key=lambda x: -x["clicks"])[:10]:
        lines.append(f"- {b['label']}: `{b['clicks']}` clicks (`{b['share_pct']}%`)")
    lines.append(f"- **Untouched Controls ({len(unused_btns)}):** {', '.join(unused_btns) if unused_btns else 'None'}")

    lines.append("")
    lines.append("## 6. Top Positive & Negative Contextual Reasons")
    top_pos = [r for r in eh["like_reasons"] if r["count"] > 0][:5]
    top_neg = [r for r in eh["dislike_reasons"] if r["count"] > 0][:5]
    lines.append("- **Positive Reasons:** " + (", ".join(f"{r['label']} ({r['count']})" for r in top_pos) or "None tagged yet"))
    lines.append("- **Negative Reasons:** " + (", ".join(f"{r['label']} ({r['count']})" for r in top_neg) or "None tagged yet"))
    lines.append("")
    return "\n".join(lines)
