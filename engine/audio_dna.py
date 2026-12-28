import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.request
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import numpy as np
from scipy import ndimage, signal

from .providers import _ssl_ctx, deezer_fetch_mp3_preview

AUDIO_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS audio_features (
    track_id TEXT PRIMARY KEY,
    melodic_score REAL DEFAULT 50,
    vocal_clean_score REAL DEFAULT 50,
    vocal_brightness REAL DEFAULT 50,
    tempo_bpm INTEGER DEFAULT 120,
    groove_score REAL DEFAULT 50,
    riff_heaviness REAL DEFAULT 50,
    dynamic_drama REAL DEFAULT 50,
    vocal_label TEXT DEFAULT '',
    melody_label TEXT DEFAULT '',
    embedding_json TEXT DEFAULT '[]',
    analyzed_at TEXT DEFAULT ''
);
"""

USER_AGENT = "CrateEngine/2.0 (Cross-Platform STFT/HPSS Audio Analyzer)"


def ensure_audio_schema(conn: sqlite3.Connection):
    conn.executescript(AUDIO_SCHEMA_SQL)


def _clamp100(val: float) -> float:
    return round(float(max(0.0, min(100.0, val))), 1)


def _download_bytes(url: str, timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
        return resp.read()


def decode_preview_to_pcm(
    preview_url: str,
    sr: int = 22050,
    timeout: float = 8.0,
    artist_name: str = "",
    track_name: str = "",
) -> np.ndarray | None:
    """
    Cross-platform 30s preview decoder (macOS + Windows + Linux):
    1. macOS: native built-in /usr/bin/afconvert (decodes AAC .m4a & .mp3 in ~8ms)
    2. Windows/Linux with ffmpeg: ffmpeg subprocess to mono PCM
    3. Windows/Linux zero-dependency fallback: miniaudio C wheel (automatically switches AAC .m4a
       to Deezer 30s .mp3 preview if needed so Windows users never have to install ffmpeg!)
    """
    if not preview_url:
        return None

    has_afconvert = sys.platform == "darwin" and os.path.exists("/usr/bin/afconvert")
    ffmpeg_bin = shutil.which("ffmpeg")

    effective_url = preview_url
    is_m4a = ".m4a" in effective_url.lower() or "aac" in effective_url.lower()

    # On Windows/Linux without ffmpeg, miniaudio decodes MP3/WAV/FLAC/OGG natively -> grab Deezer MP3 preview
    if not has_afconvert and not ffmpeg_bin and is_m4a and artist_name and track_name:
        mp3_alt = deezer_fetch_mp3_preview(artist_name, track_name)
        if mp3_alt:
            effective_url = mp3_alt
            is_m4a = False

    try:
        raw = _download_bytes(effective_url, timeout=timeout)
        if len(raw) < 4096:
            return None
    except Exception:
        return None

    # Path A: Pure in-memory miniaudio decode (Windows/Linux MP3/WAV/FLAC/OGG)
    if not has_afconvert and not ffmpeg_bin:
        try:
            import miniaudio
            decoded = miniaudio.decode(raw, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=sr)
            samples = np.frombuffer(decoded.samples, dtype=np.int16).astype(np.float32) / 32768.0
            return samples if len(samples) >= sr * 3 else None
        except Exception:
            return None

    # Path B: macOS CoreAudio afconvert or cross-platform ffmpeg
    suffix = ".m4a" if is_m4a else ".mp3"
    fd_in, tmp_in = tempfile.mkstemp(prefix="crate_in_", suffix=suffix)
    fd_out, tmp_out = tempfile.mkstemp(prefix="crate_out_", suffix=".wav")
    os.close(fd_in)
    os.close(fd_out)
    try:
        with open(tmp_in, "wb") as fh:
            fh.write(raw)

        if has_afconvert:
            cmd = ["/usr/bin/afconvert", "-f", "WAVE", "-d", f"LEI16@{sr}", "-c", "1", tmp_in, tmp_out]
        else:
            cmd = [ffmpeg_bin, "-y", "-loglevel", "error", "-i", tmp_in, "-ac", "1", "-ar", str(sr), "-f", "wav", tmp_out]

        res = subprocess.run(cmd, capture_output=True, timeout=8)
        if res.returncode != 0 or not os.path.exists(tmp_out):
            return None

        with wave.open(tmp_out, "rb") as wf:
            n_frames = wf.getnframes()
            if n_frames < sr * 3:
                return None
            pcm_bytes = wf.readframes(n_frames)
            return np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        return None
    finally:
        for p in (tmp_in, tmp_out):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass


def extract_dsp_features(y: np.ndarray, sr: int = 22050) -> dict:
    eps = 1e-8
    rms_global = float(np.sqrt(np.mean(y * y)) + eps)
    y_norm = y / rms_global

    freqs, _, Zxx = signal.stft(y_norm, fs=sr, nperseg=2048, noverlap=1536, padded=False)
    mag = np.abs(Zxx) + eps
    power = mag * mag

    # 1. Harmonic-Percussive Source Separation
    H_med = ndimage.median_filter(mag, size=(1, 17))
    P_med = ndimage.median_filter(mag, size=(17, 1))
    H2 = H_med * H_med
    P2 = P_med * P_med
    denom = H2 + P2 + eps
    H_mag = mag * (H2 / denom)
    P_mag = mag * (P2 / denom)

    H_pow = H_mag * H_mag
    P_pow = P_mag * P_mag
    total_pow = float(np.sum(power)) + eps
    harm_ratio = float(np.sum(H_pow) / (np.sum(H_pow) + np.sum(P_pow) + eps))

    # 2. Melodic & Harmonic Richness (12-semitone chroma pitch salience)
    mel_mask = (freqs >= 110.0) & (freqs <= 2800.0)
    mel_freqs = freqs[mel_mask]
    H_mel = H_mag[mel_mask, :]
    midi_notes = 69.0 + 12.0 * np.log2(mel_freqs / 440.0)
    pitch_classes = np.round(midi_notes).astype(int) % 12
    chroma = np.zeros((12, H_mel.shape[1]), dtype=np.float32)
    for pc in range(12):
        pc_bins = pitch_classes == pc
        if np.any(pc_bins):
            chroma[pc, :] = np.sum(H_mel[pc_bins, :], axis=0)
    chroma_smooth = ndimage.uniform_filter1d(chroma, size=15, axis=1) + eps
    frame_max = np.max(chroma_smooth, axis=0)
    frame_med = np.median(chroma_smooth, axis=0) + eps
    pitch_salience = float(np.median(np.log1p(frame_max / frame_med)))
    melodic_raw = ((harm_ratio - 0.28) / 0.50) * 58.0 + ((pitch_salience - 1.05) / 1.15) * 42.0
    melodic_score = _clamp100(melodic_raw)

    # 3. Vocal Cleanliness / Smoothness vs Abrasive / Harsh Texture
    voc_mask = (freqs >= 280.0) & (freqs <= 3600.0)
    mag_voc = mag[voc_mask, :]
    H_voc = H_mag[voc_mask, :]
    voc_harm_ratio = float(np.sum(H_voc * H_voc) / (np.sum(mag_voc * mag_voc) + eps))

    geo_mean = np.exp(np.mean(np.log(mag_voc), axis=0))
    arith_mean = np.mean(mag_voc, axis=0) + eps
    voc_flatness = float(np.median(geo_mean / arith_mean))

    sorted_voc = np.sort(mag_voc, axis=0)
    n_vbins = sorted_voc.shape[0]
    top_q = np.mean(sorted_voc[int(n_vbins * 0.85):, :], axis=0)
    bot_q = np.mean(sorted_voc[: max(1, int(n_vbins * 0.25)), :], axis=0) + eps
    voc_contrast = float(np.median(np.log10(top_q / bot_q + 1.0)))

    vocal_clean_raw = (
        ((voc_harm_ratio - 0.18) / 0.50) * 46.0
        + ((0.54 - voc_flatness) / 0.36) * 32.0
        + ((voc_contrast - 0.55) / 0.90) * 22.0
    )
    vocal_clean_score = _clamp100(vocal_clean_raw)

    # 4. Vocal / Lead Register Brightness
    reg_mask = (freqs >= 240.0) & (freqs <= 4600.0)
    reg_freqs = freqs[reg_mask][:, None]
    H_reg = H_mag[reg_mask, :]
    centroid_hz = float(np.sum(reg_freqs * H_reg) / (np.sum(H_reg) + eps))
    vocal_brightness = _clamp100(((centroid_hz - 780.0) / 1320.0) * 100.0)

    # 5. Tempo (BPM) & Groove Pocket Clarity
    log_mag = np.log1p(10.0 * mag)
    flux = np.maximum(0.0, np.diff(log_mag, axis=1))
    onset_env = np.mean(flux, axis=0)
    onset_env = onset_env - np.mean(onset_env)
    fps = sr / 512.0
    ac = signal.correlate(onset_env, onset_env, mode="full")[len(onset_env) - 1:]
    ac = ac / (ac[0] + eps)

    min_lag = int(round(fps * 60.0 / 192.0))
    max_lag = min(len(ac) - 1, int(round(fps * 60.0 / 66.0)))
    if max_lag > min_lag:
        lags = np.arange(min_lag, max_lag + 1)
        bpms = 60.0 * fps / lags
        prior = np.exp(-0.5 * ((np.log2(bpms / 118.0)) / 0.58) ** 2)
        weighted_ac = ac[min_lag: max_lag + 1] * prior
        best_idx = int(np.argmax(weighted_ac))
        best_lag = min_lag + best_idx
        tempo_bpm = int(round(60.0 * fps / best_lag))
        groove_peak = float(ac[best_lag])
        groove_score = _clamp100(((groove_peak - 0.06) / 0.36) * 100.0)
    else:
        tempo_bpm = 120
        groove_score = 50.0

    # 6. Sonic Punch / Heaviness & Dynamic Drama
    low_mid = float(np.sum(power[(freqs >= 60.0) & (freqs <= 260.0), :]) / total_pow)
    crunch_band = float(np.sum(power[(freqs >= 1250.0) & (freqs <= 4200.0), :]) / total_pow)
    perc_ratio = 1.0 - harm_ratio
    riff_heaviness = _clamp100((crunch_band * 150.0) + (perc_ratio * 60.0) + (low_mid * 38.0))

    frame_rms = np.sqrt(np.mean(power, axis=0)) + eps
    frame_db = 20.0 * np.log10(frame_rms)
    db_spread = float(np.percentile(frame_db, 92) - np.percentile(frame_db, 12))
    dynamic_drama = _clamp100(((db_spread - 4.0) / 16.0) * 100.0)

    if vocal_clean_score >= 52:
        vocal_label = "Bright / Clean Vocal" if vocal_brightness >= 55 else "Warm / Smooth Vocal"
    elif vocal_clean_score >= 22:
        vocal_label = "Textured / Driven" if vocal_brightness >= 55 else "Gritty / Raw"
    else:
        vocal_label = "Harsh / Intense"

    if melodic_score >= 72:
        melody_label = "Lush Melody & Hooks"
    elif melodic_score >= 50:
        melody_label = "Balanced Groove & Hook"
    else:
        melody_label = "Rhythm / Beat-Driven"

    band_edges = np.geomspace(55.0, 8800.0, 13)
    band_means = []
    band_stds = []
    for i in range(12):
        bmask = (freqs >= band_edges[i]) & (freqs < band_edges[i + 1])
        if np.any(bmask):
            b_seq = np.log1p(np.mean(mag[bmask, :], axis=0))
            band_means.append(float(np.mean(b_seq)))
            if i % 2 == 0:
                band_stds.append(float(np.std(b_seq)))
        else:
            band_means.append(0.0)
            if i % 2 == 0:
                band_stds.append(0.0)

    bm = np.array(band_means, dtype=np.float32)
    bm = (bm - np.mean(bm)) / (np.std(bm) + eps)
    bs = np.array(band_stds, dtype=np.float32)
    bs = (bs - np.mean(bs)) / (np.std(bs) + eps)
    macro = np.array([
        (melodic_score - 50.0) / 25.0,
        (vocal_clean_score - 50.0) / 25.0,
        (vocal_brightness - 50.0) / 25.0,
        (groove_score - 50.0) / 25.0,
        (riff_heaviness - 50.0) / 25.0,
        (dynamic_drama - 50.0) / 25.0,
    ], dtype=np.float32)

    vec = np.concatenate([bm * 0.7, bs * 0.5, macro * 1.1])
    norm = float(np.linalg.norm(vec)) + eps
    vec_unit = [round(float(x / norm), 4) for x in vec]

    return {
        "melodic_score": melodic_score,
        "vocal_clean_score": vocal_clean_score,
        "vocal_brightness": vocal_brightness,
        "tempo_bpm": tempo_bpm,
        "groove_score": groove_score,
        "riff_heaviness": riff_heaviness,
        "dynamic_drama": dynamic_drama,
        "vocal_label": vocal_label,
        "melody_label": melody_label,
        "embedding": vec_unit,
    }


def analyze_and_cache_tracks(
    db_path: str,
    track_items: list[tuple],
    max_workers: int = 6,
) -> dict[str, dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_audio_schema(conn)

    out = {}
    to_analyze = []
    for item in track_items:
        tid = item[0]
        purl = item[1]
        a_name = item[2] if len(item) > 2 else ""
        t_name = item[3] if len(item) > 3 else ""
        if not tid:
            continue
        row = conn.execute("SELECT * FROM audio_features WHERE track_id = ?", (tid,)).fetchone()
        if row:
            d = dict(row)
            d["embedding"] = json.loads(d.pop("embedding_json") or "[]")
            out[tid] = d
        elif purl:
            to_analyze.append((tid, purl, a_name, t_name))

    if not to_analyze:
        conn.close()
        return out

    def _worker(entry):
        tid, purl, a_name, t_name = entry
        pcm = decode_preview_to_pcm(purl, artist_name=a_name, track_name=t_name)
        if pcm is None:
            return tid, None
        return tid, extract_dsp_features(pcm)

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_worker, item) for item in to_analyze]
        for fut in as_completed(futures):
            try:
                tid, feat = fut.result()
            except Exception:
                continue
            if not feat:
                continue
            out[tid] = feat
            conn.execute(
                """
                INSERT OR REPLACE INTO audio_features (
                    track_id, melodic_score, vocal_clean_score, vocal_brightness,
                    tempo_bpm, groove_score, riff_heaviness, dynamic_drama,
                    vocal_label, melody_label, embedding_json, analyzed_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    tid,
                    feat["melodic_score"],
                    feat["vocal_clean_score"],
                    feat["vocal_brightness"],
                    feat["tempo_bpm"],
                    feat["groove_score"],
                    feat["riff_heaviness"],
                    feat["dynamic_drama"],
                    feat["vocal_label"],
                    feat["melody_label"],
                    json.dumps(feat["embedding"]),
                    ts,
                ),
            )

    conn.commit()
    conn.close()
    return out


LIKE_REASON_24D_MAP = {
    "vocals": ([4, 5, 6, 7, 8, 19, 20], ["vocal_clean_score", "vocal_brightness"]),
    "guitar_riffs": ([2, 3, 4, 5, 21, 22], ["riff_heaviness", "groove_score"]),
    "guitar_solos": ([5, 6, 7, 8, 9, 18, 20, 23], ["melodic_score", "vocal_brightness", "dynamic_drama"]),
    "melody_hooks": ([4, 5, 6, 7, 8, 18], ["melodic_score"]),
    "groove_rhythm": ([0, 1, 2, 12, 13, 21], ["groove_score", "tempo_bpm"]),
    "heaviness": ([1, 2, 3, 4, 22], ["riff_heaviness"]),
    "atmosphere": ([12, 13, 14, 15, 16, 17, 18, 23], ["dynamic_drama", "melodic_score"]),
    "songwriting": ([18, 21, 23], ["melodic_score", "groove_score", "dynamic_drama"]),
    "production": (list(range(18)) + [23], ["dynamic_drama"]),
}

DISLIKE_REASON_24D_DIMS = {
    "harsh_vocals": [19],
    "no_melody": [18],
    "too_chaotic": [21],
    "too_pop": [22],
}


def compute_user_sonic_profile(db_path: str, lane: str = "all") -> dict:
    """
    Build user's 24-D Sonic Preference Profile with 3-Tier Attribution:
    1. Explicit reasons (positive or negative): strong weight (1.50x-1.60x) ONLY on selected acoustic dimensions;
       ZERO (0.0) weight on incidental unselected dimensions.
    2. General likes / general dislikes (no specific reason, or 'overall_sound'): broader weight across all 24 dimensions.
    3. Familiar library tracks + equal-weight explicit ratings (zero duration bias).
    """
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_audio_schema(conn)

    lane_filter = "AND a.cluster_id = ?" if (lane and lane != "all") else ""
    base_params = [lane] if (lane and lane != "all") else []

    try:
        base_rows = conn.execute(
            f"""
            SELECT t.affinity_score, af.*
            FROM tracks t
            JOIN audio_features af ON af.track_id = t.track_id
            JOIN artists a ON a.artist_key = t.artist_key
            WHERE a.is_rejected = 0 AND t.affinity_score >= 3.0 {lane_filter}
            ORDER BY t.affinity_score DESC
            LIMIT 140
            """,
            base_params,
        ).fetchall()
    except sqlite3.OperationalError:
        base_rows = []

    cols = {r[1] for r in conn.execute("PRAGMA table_info(feedback)").fetchall()}
    if not cols:
        conn.close()
        return {
            "target_embedding": [],
            "averages": {},
            "baseline_analyzed": 0,
            "liked_analyzed": 0,
            "disliked_analyzed": 0,
        }

    reason_col = "f.dislike_reason" if "dislike_reason" in cols else "'' AS dislike_reason"
    like_reason_col = "f.like_reasons" if "like_reasons" in cols else "'' AS like_reasons"
    lane_col = "f.lane_id" if "lane_id" in cols else "'' AS lane_id"
    fb_rows = conn.execute(
        f"""
        SELECT f.vote, {reason_col}, {like_reason_col}, {lane_col}, af.*
        FROM feedback f
        JOIN audio_features af ON af.track_id = f.entity_key
        WHERE f.entity_type = 'track' AND f.vote != 0
        ORDER BY f.created_at ASC, f.rowid ASC
        """
    ).fetchall()
    conn.close()

    pos_dim_sum = np.zeros(24, dtype=np.float64)
    pos_dim_w = np.zeros(24, dtype=np.float64)
    neg_dim_sum = np.zeros(24, dtype=np.float64)
    neg_dim_w = np.zeros(24, dtype=np.float64)

    trait_keys = (
        "melodic_score",
        "vocal_clean_score",
        "vocal_brightness",
        "tempo_bpm",
        "groove_score",
        "riff_heaviness",
        "dynamic_drama",
    )
    trait_sums = {k: 0.0 for k in trait_keys}
    trait_weights = {k: 0.0 for k in trait_keys}

    for r in base_rows:
        w = max(1.0, float(r["affinity_score"]) / 9.0)
        emb = json.loads(r["embedding_json"] or "[]")
        if len(emb) == 24:
            vec = np.array(emb, dtype=np.float64)
            pos_dim_sum += vec * w
            pos_dim_w += w
        for k in trait_keys:
            trait_sums[k] += float(r[k]) * w
            trait_weights[k] += w

    liked_count = 0
    disliked_count = 0
    n_fb = len(fb_rows)

    for idx, r in enumerate(fb_rows):
        vote = int(r["vote"])
        rlane = r["lane_id"] or ""
        lane_match_mult = 1.0 if (lane == "all" or rlane == lane) else 0.35
        emb = json.loads(r["embedding_json"] or "[]")
        has_emb = len(emb) == 24
        vec = np.array(emb, dtype=np.float64) if has_emb else None

        if vote >= 1:
            liked_count += 1
            base_w = (3.5 if vote == 2 else 2.8) * lane_match_mult
            l_reasons = {x.strip() for x in (r["like_reasons"] or "").split(",") if x.strip()}
            is_general_like = (not l_reasons) or ("overall_sound" in l_reasons)
            specific_l = l_reasons - {"overall_sound"}

            dim_mask = np.ones(24, dtype=np.float64) * 0.85 if is_general_like else np.zeros(24, dtype=np.float64)
            tr_mask = {k: (0.85 if is_general_like else 0.0) for k in trait_keys}

            for lr in specific_l:
                dims, tkeys = LIKE_REASON_24D_MAP.get(lr, ([], []))
                for d_i in dims:
                    dim_mask[d_i] = max(dim_mask[d_i], 1.50)
                for tk in tkeys:
                    if tk in tr_mask:
                        tr_mask[tk] = max(tr_mask[tk], 1.50)

            if has_emb and np.any(dim_mask > 0):
                eff_w = base_w * dim_mask
                pos_dim_sum += vec * eff_w
                pos_dim_w += eff_w

            for k in trait_keys:
                if tr_mask[k] > 0:
                    tw = base_w * tr_mask[k]
                    trait_sums[k] += float(r[k]) * tw
                    trait_weights[k] += tw

        elif vote < 0:
            disliked_count += 1
            d_reason = (r["dislike_reason"] or "").strip() or "general"
            age_steps = (n_fb - 1) - idx
            recency_w = math.pow(0.5, age_steps / 45.0) * lane_match_mult

            if not has_emb:
                continue

            if d_reason == "general":
                dim_mask = np.full(24, 0.75, dtype=np.float64)
            else:
                dim_mask = np.zeros(24, dtype=np.float64)
                for d_i in DISLIKE_REASON_24D_DIMS.get(d_reason, []):
                    dim_mask[d_i] = 1.60

            if np.any(dim_mask > 0):
                eff_nw = recency_w * dim_mask
                neg_dim_sum += vec * eff_nw
                neg_dim_w += eff_nw

    if np.any(pos_dim_w > 0):
        centroid = pos_dim_sum / np.maximum(pos_dim_w, 1e-8)
        active_neg = neg_dim_w > 1e-8
        if np.any(active_neg):
            neg_centroid = np.zeros(24, dtype=np.float64)
            neg_centroid[active_neg] = neg_dim_sum[active_neg] / neg_dim_w[active_neg]
            neg_share = np.minimum(
                0.26,
                0.26 * (neg_dim_w / np.maximum(pos_dim_w + neg_dim_w, 1e-8)),
            )
            centroid = centroid - (neg_share * neg_centroid)
        norm = float(np.linalg.norm(centroid)) + 1e-8
        target_vec = (centroid / norm).astype(np.float32).tolist()
    else:
        target_vec = []

    averages = {
        k: round(trait_sums[k] / max(1.0, trait_weights[k]), 1) if trait_weights[k] > 0 else 50.0
        for k in trait_keys
    }
    return {
        "target_embedding": target_vec,
        "averages": averages,
        "baseline_analyzed": len(base_rows),
        "liked_analyzed": liked_count,
        "disliked_analyzed": disliked_count,
    }


def score_sonic_similarity(feat: dict | None, sonic_profile: dict, vocal_pref: str = "any") -> tuple[float, int]:
    if not feat:
        return 1.0, 0

    target = sonic_profile.get("target_embedding") or []
    emb = feat.get("embedding") or []
    if len(target) == 24 and len(emb) == 24:
        cos_sim = sum(a * b for a, b in zip(target, emb))
        sonic_pct = int(round(max(45.0, min(99.0, 68.0 + 36.0 * cos_sim))))
        mult = max(0.72, min(1.36, 0.95 + 0.38 * cos_sim))
    else:
        sonic_pct = 75
        mult = 1.0

    vc = feat.get("vocal_clean_score", 50.0)
    vb = feat.get("vocal_brightness", 50.0)
    mel = feat.get("melodic_score", 50.0)

    if vocal_pref == "clean_soaring":
        if vc < 22:
            mult *= 0.08
        elif vc < 45:
            mult *= 0.65
        elif vc >= 55:
            mult *= 1.30 + (0.08 if vb >= 55 else 0.0)
    elif vocal_pref == "melodic_hooks":
        if mel >= 68:
            mult *= 1.25
        elif mel < 45:
            mult *= 0.55
    elif vocal_pref == "gritty_aggressive":
        if vc < 50 or feat.get("riff_heaviness", 50) >= 65:
            mult *= 1.22
        elif vc >= 78 and feat.get("riff_heaviness", 50) < 45:
            mult *= 0.65

    return mult, sonic_pct
