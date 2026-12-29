import glob
import html as html_lib
import json
import math
import os
import sqlite3
import re
from collections import Counter, defaultdict

from .db import connect
from .normalize import (
    clean_artist_display,
    is_non_music_apple_item,
    normalize_artist_key,
    normalize_track_key,
)
from .onboarding import load_manual_seeds
from .recency import recent_cutoff
from .youtube_playlists import load_playlists, load_video_titles, song_from_video

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS artists (
    artist_key TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    sp_plays INTEGER DEFAULT 0,
    sp_skips INTEGER DEFAULT 0,
    sp_ms_played INTEGER DEFAULT 0,
    sp_distinct_days INTEGER DEFAULT 0,
    sp_recent_plays INTEGER DEFAULT 0,
    am_plays INTEGER DEFAULT 0,
    am_skips INTEGER DEFAULT 0,
    am_library_tracks INTEGER DEFAULT 0,
    am_playlist_hits INTEGER DEFAULT 0,
    am_recent_plays INTEGER DEFAULT 0,
    yt_plays INTEGER DEFAULT 0,
    yt_playlist_hits INTEGER DEFAULT 0,
    yt_recent_plays INTEGER DEFAULT 0,
    primary_genre TEXT DEFAULT '',
    platforms_count INTEGER DEFAULT 0,
    total_effective_plays REAL DEFAULT 0,
    affinity_score REAL DEFAULT 0,
    recent_momentum REAL DEFAULT 0,
    is_rejected INTEGER DEFAULT 0,
    cluster_id TEXT DEFAULT 'other',
    first_seen TEXT DEFAULT '',
    last_seen TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS tracks (
    track_id TEXT PRIMARY KEY,
    artist_key TEXT NOT NULL,
    track_key TEXT NOT NULL,
    artist_name TEXT NOT NULL,
    track_name TEXT NOT NULL,
    album_name TEXT DEFAULT '',
    genre TEXT DEFAULT '',
    year INTEGER DEFAULT 0,
    sp_plays INTEGER DEFAULT 0,
    sp_skips INTEGER DEFAULT 0,
    sp_uri TEXT DEFAULT '',
    am_plays INTEGER DEFAULT 0,
    am_skips INTEGER DEFAULT 0,
    am_persistent_id TEXT DEFAULT '',
    yt_plays INTEGER DEFAULT 0,
    yt_playlist_hits INTEGER DEFAULT 0,
    yt_video_id TEXT DEFAULT '',
    last_played TEXT DEFAULT '',
    affinity_score REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cooccurrence (
    artist_a TEXT NOT NULL,
    artist_b TEXT NOT NULL,
    weight REAL NOT NULL,
    PRIMARY KEY (artist_a, artist_b)
);

CREATE TABLE IF NOT EXISTS feedback (
    entity_type TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    artist_key TEXT NOT NULL,
    artist_name TEXT DEFAULT '',
    track_name TEXT DEFAULT '',
    album_name TEXT DEFAULT '',
    preview_url TEXT DEFAULT '',
    artwork_url TEXT DEFAULT '',
    apple_url TEXT DEFAULT '',
    ytm_url TEXT DEFAULT '',
    vote INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (entity_type, entity_key)
);

CREATE TABLE IF NOT EXISTS external_artists (
    artist_key TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    deezer_id INTEGER DEFAULT 0,
    nb_fan INTEGER DEFAULT 0,
    picture_url TEXT DEFAULT '',
    itunes_artist_id INTEGER DEFAULT 0,
    itunes_genre TEXT DEFAULT '',
    genre_checked INTEGER DEFAULT 0,
    apple_artist_url TEXT DEFAULT '',
    mb_tags TEXT DEFAULT '',
    country TEXT DEFAULT '',
    fetched_related INTEGER DEFAULT 0,
    fetched_tracks INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS external_relations (
    seed_artist_key TEXT NOT NULL,
    related_artist_key TEXT NOT NULL,
    rank_order INTEGER NOT NULL,
    similarity REAL NOT NULL,
    source TEXT DEFAULT 'deezer',
    PRIMARY KEY (seed_artist_key, related_artist_key, source)
);

CREATE TABLE IF NOT EXISTS external_tracks (
    ext_track_id TEXT PRIMARY KEY,
    artist_key TEXT NOT NULL,
    artist_name TEXT NOT NULL,
    track_key TEXT NOT NULL,
    track_name TEXT NOT NULL,
    album_name TEXT DEFAULT '',
    release_date TEXT DEFAULT '',
    release_year INTEGER DEFAULT 0,
    duration_sec INTEGER DEFAULT 0,
    rank_score INTEGER DEFAULT 0,
    preview_url TEXT DEFAULT '',
    artwork_url TEXT DEFAULT '',
    apple_track_url TEXT DEFAULT '',
    ytm_url TEXT DEFAULT '',
    genre TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artist_key);
CREATE INDEX IF NOT EXISTS idx_ext_rel_seed ON external_relations(seed_artist_key);
CREATE INDEX IF NOT EXISTS idx_ext_rel_target ON external_relations(related_artist_key);
CREATE INDEX IF NOT EXISTS idx_ext_tracks_artist ON external_tracks(artist_key);
"""

MONTH_MAP = {
    "Jan": "01", "Feb": "02", "Mar": "03", "Apr": "04",
    "May": "05", "Jun": "06", "Jul": "07", "Aug": "08",
    "Sep": "09", "Oct": "10", "Nov": "11", "Dec": "12",
}


def parse_yt_date_iso(raw_dt: str) -> str:
    s = raw_dt.replace("\u202f", " ").strip()
    m = re.match(r"([A-Z][a-z]{2})\s+(\d{1,2}),\s+(\d{4})", s)
    if not m:
        return ""
    mon = MONTH_MAP.get(m.group(1), "01")
    day = int(m.group(2))
    yr = m.group(3)
    return f"{yr}-{mon}-{day:02d}"


def extract_yt_video_id(url: str) -> str:
    m = re.search(r"[?&]v=([A-Za-z0-9_-]{6,})", url)
    return m.group(1) if m else ""


def add_cooccurrence_pair(cooc: dict, a: str, b: str, w: float):
    if not a or not b or a == b:
        return
    pair = (a, b) if a < b else (b, a)
    cooc[pair] += w


def _forget_wrong_song_audio(conn: sqlite3.Connection):
    """
    One-time cleanup. Forgotten Vault used to play and analyze another song by the same artist when it couldn't
    find the right one. Such songs are exactly those never found online themselves. Votes are kept.
    """
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    never_found = "NOT IN (SELECT ext_track_id FROM external_tracks)"
    if "audio_features" in tables:
        conn.execute(f"DELETE FROM audio_features WHERE track_id {never_found}")
    if "feedback" in tables:
        conn.execute(f"UPDATE feedback SET preview_url = '' WHERE entity_type = 'track' AND entity_key {never_found}")


def ensure_core_schema(db_path: str):
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = connect(db_path)
    conn.executescript(SCHEMA_SQL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(external_artists)")}
    if "genre_checked" not in cols:
        conn.execute("ALTER TABLE external_artists ADD COLUMN genre_checked INTEGER DEFAULT 0")
    if conn.execute("PRAGMA user_version").fetchone()[0] < 1:
        _forget_wrong_song_audio(conn)
        conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()


def load_spotify_events(data_dir: str) -> list[dict]:
    """
    Every imported Spotify play, counted once. Exports overlap (the same file dropped in twice, a newer export,
    or the quick and full versions of the same history), so a play found in several files counts as often as it
    appears in the single file that has it most.
    """
    files = []
    for path in sorted(glob.glob(os.path.join(data_dir, "spotify", "Streaming_History_Audio_*.json"))):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                files.append([r for r in json.load(fh) if isinstance(r, dict)])
        except Exception:
            continue
    # Full exports first: their rows carry album names and links that quick exports lack
    files.sort(key=lambda rows: not (rows and "platform" in rows[0]))

    def identity(r):
        song = (r.get("master_metadata_album_artist_name"), r.get("master_metadata_track_name"))
        ms = r.get("ms_played")
        # Saved songs (not real plays) are stamped with their import time, so the time can't identify them
        is_saved_song = ms == 180000 and "spotify_track_uri" in r and "platform" not in r
        return ("saved", *song) if is_saved_song else ((r.get("ts") or "")[:16], ms, *song)

    counted = Counter()
    events = []
    for rows in files:
        in_this_file = Counter()
        for r in rows:
            key = identity(r)
            in_this_file[key] += 1
            if in_this_file[key] > counted[key]:
                counted[key] += 1
                events.append(r)
    return events


def build_taste_database(data_dir: str, db_path: str) -> dict:
    """Ingest Manual Onboarding Seeds, Apple Music, Spotify, and YouTube Music into SQLite taste.db."""
    os.makedirs(data_dir, exist_ok=True)
    ensure_core_schema(db_path)
    recent_since = recent_cutoff()
    seed_artist_rows = []

    artist_names = defaultdict(Counter)
    artist_genres = defaultdict(Counter)
    manual_favorite_keys = set()
    manual_disliked_keys = set()

    artists = defaultdict(lambda: {
        "sp_plays": 0,
        "sp_skips": 0,
        "sp_ms_played": 0,
        "sp_days": set(),
        "sp_recent_plays": 0,
        "am_plays": 0,
        "am_skips": 0,
        "am_library_tracks": 0,
        "am_playlist_hits": 0,
        "am_recent_plays": 0,
        "yt_plays": 0,
        "yt_playlist_hits": 0,
        "yt_recent_plays": 0,
        "manual_boost": 0.0,
        "first_seen": "9999-99-99",
        "last_seen": "",
    })

    tracks = defaultdict(lambda: {
        "artist_key": "",
        "track_key": "",
        "artist_name": "",
        "track_name": "",
        "album_name": "",
        "genre": "",
        "year": 0,
        "sp_plays": 0,
        "sp_skips": 0,
        "sp_uri": "",
        "am_plays": 0,
        "am_skips": 0,
        "am_persistent_id": "",
        "yt_plays": 0,
        "yt_playlist_hits": 0,
        "yt_video_id": "",
        "last_played": "",
    })

    cooc = defaultdict(float)

    def touch_dates(a_rec: dict, t_rec: dict | None, iso_day: str):
        if not iso_day or len(iso_day) < 4:
            return
        day = iso_day[:10]
        if day < a_rec["first_seen"]:
            a_rec["first_seen"] = day
        if day > a_rec["last_seen"]:
            a_rec["last_seen"] = day
        if t_rec is not None and day > t_rec["last_played"]:
            t_rec["last_played"] = day

    # ------------------------------------------------------------------
    # 0. MANUAL ONBOARDING ARTISTS (Favorites + Disliked)
    # ------------------------------------------------------------------
    manual = load_manual_seeds(data_dir)
    for idx, fav in enumerate(manual.get("favorites") or []):
        disp = clean_artist_display(fav.get("display_name") or "")
        ak = normalize_artist_key(disp)
        if not ak:
            continue
        manual_favorite_keys.add(ak)
        artist_names[ak][disp] += 50
        if fav.get("genre"):
            artist_genres[ak][fav["genre"]] += 5
        a_rec = artists[ak]
        # Give explicit onboarding picks strong anchor weight & recent momentum
        a_rec["manual_boost"] = max(22.0, 32.0 - idx * 0.4)
        a_rec["sp_recent_plays"] += 18
        if fav.get("deezer_id") or fav.get("picture_url"):
            seed_artist_rows.append(
                (ak, disp, int(fav.get("deezer_id") or 0), int(fav.get("nb_fan") or 0), fav.get("picture_url") or "")
            )

    for dis in manual.get("disliked") or []:
        disp = clean_artist_display(dis.get("display_name") or "")
        ak = normalize_artist_key(disp)
        if not ak or ak in manual_favorite_keys:
            continue
        manual_disliked_keys.add(ak)
        artist_names[ak][disp] += 5
        artists[ak]["sp_skips"] += 12

    # ------------------------------------------------------------------
    # 1. APPLE MUSIC INGESTION
    # ------------------------------------------------------------------
    am_tracks_path = os.path.join(data_dir, "apple_music", "tracks.json")
    am_playlists_path = os.path.join(data_dir, "apple_music", "playlists.json")
    am_pid_to_artist = {}
    am_ingested = 0

    if os.path.exists(am_tracks_path):
        with open(am_tracks_path, "r", encoding="utf-8") as fh:
            am_items = json.load(fh)
        for item in am_items:
            if is_non_music_apple_item(item):
                continue
            raw_artist = clean_artist_display(item.get("artist") or item.get("album_artist") or "")
            raw_title = (item.get("title") or "").strip()
            akey = normalize_artist_key(raw_artist)
            tkey = normalize_track_key(raw_title)
            if not akey or not tkey:
                continue

            am_ingested += 1
            pid = item.get("persistent_id", "")
            if pid:
                am_pid_to_artist[pid] = akey

            artist_names[akey][raw_artist] += max(1, item.get("play_count", 0))
            genre = (item.get("genre") or "").strip()
            if genre:
                artist_genres[akey][genre] += 1

            a_rec = artists[akey]
            plays = int(item.get("play_count") or 0)
            skips = int(item.get("skip_count") or 0)
            a_rec["am_plays"] += plays
            a_rec["am_skips"] += skips
            a_rec["am_library_tracks"] += 1

            last_played = (item.get("last_played_date") or "")[:10]
            added_date = (item.get("added_date") or "")[:10]
            if last_played >= recent_since:
                a_rec["am_recent_plays"] += max(1, min(plays, 25))

            tid = f"{akey}::{tkey}"
            t_rec = tracks[tid]
            t_rec["artist_key"] = akey
            t_rec["track_key"] = tkey
            t_rec["artist_name"] = raw_artist
            t_rec["track_name"] = raw_title
            if not t_rec["album_name"] and item.get("album"):
                t_rec["album_name"] = item["album"]
            if not t_rec["genre"] and genre:
                t_rec["genre"] = genre
            if not t_rec["year"] and item.get("year"):
                t_rec["year"] = int(item["year"])
            t_rec["am_plays"] += plays
            t_rec["am_skips"] += skips
            if pid:
                t_rec["am_persistent_id"] = pid
            touch_dates(a_rec, t_rec, last_played or added_date)

    if os.path.exists(am_playlists_path):
        with open(am_playlists_path, "r", encoding="utf-8") as fh:
            am_pls = json.load(fh)
        for pl in am_pls:
            tids = pl.get("track_ids") or []
            pl_artists = []
            for pid in tids:
                ak = am_pid_to_artist.get(pid)
                if ak:
                    artists[ak]["am_playlist_hits"] += 1
                    pl_artists.append(ak)
            uniq_a = list(dict.fromkeys(pl_artists))
            if 2 <= len(uniq_a) <= 120:
                w = 1.5 / math.sqrt(len(uniq_a))
                for i in range(len(uniq_a)):
                    for j in range(i + 1, min(i + 25, len(uniq_a))):
                        add_cooccurrence_pair(cooc, uniq_a[i], uniq_a[j], w)

    # ------------------------------------------------------------------
    # 2. SPOTIFY STREAMING HISTORY & PUBLIC PLAYLISTS INGESTION
    # ------------------------------------------------------------------
    sp_events = load_spotify_events(data_dir)

    sp_events.sort(key=lambda r: r.get("ts") or "")
    prev_sp_artist = ""
    prev_sp_epoch = 0
    sp_ingested = 0

    for row in sp_events:
        raw_title = (row.get("master_metadata_track_name") or "").strip()
        raw_artist = clean_artist_display(row.get("master_metadata_album_artist_name") or "")
        if not raw_title or not raw_artist:
            continue
        akey = normalize_artist_key(raw_artist)
        tkey = normalize_track_key(raw_title)
        if not akey or not tkey:
            continue

        sp_ingested += 1
        ms = int(row.get("ms_played") or 0)
        ts = row.get("ts") or ""
        day = ts[:10]
        reason_end = row.get("reason_end") or ""
        skipped_flag = bool(row.get("skipped"))

        is_good_play = (ms >= 45000) or (reason_end == "trackdone" and ms >= 25000)
        is_skip = (ms < 25000 and reason_end != "trackdone") or (skipped_flag and ms < 35000)

        a_rec = artists[akey]
        a_rec["sp_ms_played"] += ms
        tid = f"{akey}::{tkey}"
        t_rec = tracks[tid]
        t_rec["artist_key"] = akey
        t_rec["track_key"] = tkey
        if not t_rec["artist_name"]:
            t_rec["artist_name"] = raw_artist
        if not t_rec["track_name"]:
            t_rec["track_name"] = raw_title
        if not t_rec["album_name"] and row.get("master_metadata_album_album_name"):
            t_rec["album_name"] = row["master_metadata_album_album_name"]
        if not t_rec["sp_uri"] and row.get("spotify_track_uri"):
            t_rec["sp_uri"] = row["spotify_track_uri"]

        if is_good_play:
            artist_names[akey][raw_artist] += 2
            a_rec["sp_plays"] += 1
            t_rec["sp_plays"] += 1
            if day:
                a_rec["sp_days"].add(day)
            if day >= recent_since:
                a_rec["sp_recent_plays"] += 1
            touch_dates(a_rec, t_rec, day)

            if len(ts) >= 16:
                try:
                    from datetime import datetime
                    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                    ep = dt.timestamp()
                    if prev_sp_artist and prev_sp_artist != akey and (ep - prev_sp_epoch) <= 1800:
                        add_cooccurrence_pair(cooc, prev_sp_artist, akey, 0.45)
                    prev_sp_artist = akey
                    prev_sp_epoch = ep
                except ValueError:
                    pass
        elif is_skip:
            artist_names[akey][raw_artist] += 1
            a_rec["sp_skips"] += 1
            t_rec["sp_skips"] += 1

    # Public / Imported Spotify Playlists
    sp_pub_path = os.path.join(data_dir, "spotify", "public_playlists.json")
    if os.path.exists(sp_pub_path):
        try:
            with open(sp_pub_path, "r", encoding="utf-8") as fh:
                sp_pls = json.load(fh)
        except Exception:
            sp_pls = []
        seen_playlists = set()
        for pl in sp_pls:
            signature = json.dumps([pl.get("name"), pl.get("tracks")], sort_keys=True)
            if signature in seen_playlists:
                continue
            seen_playlists.add(signature)
            pl_artists = []
            for tr in pl.get("tracks") or []:
                raw_artist = clean_artist_display(tr.get("artist") or "")
                raw_song = (tr.get("track") or "").strip()
                ak = normalize_artist_key(raw_artist)
                tk = normalize_track_key(raw_song)
                if not ak or not tk:
                    continue
                sp_ingested += 1
                artist_names[ak][raw_artist] += 3
                a_rec = artists[ak]
                a_rec["sp_plays"] += 3
                a_rec["sp_recent_plays"] += 2
                pl_artists.append(ak)

                tid = f"{ak}::{tk}"
                t_rec = tracks[tid]
                t_rec["artist_key"] = ak
                t_rec["track_key"] = tk
                t_rec["artist_name"] = t_rec["artist_name"] or raw_artist
                t_rec["track_name"] = t_rec["track_name"] or raw_song
                t_rec["sp_plays"] += 2
                if tr.get("uri") and not t_rec["sp_uri"]:
                    t_rec["sp_uri"] = tr["uri"]

            uniq_a = list(dict.fromkeys(pl_artists))
            if 2 <= len(uniq_a) <= 140:
                w = 1.4 / math.sqrt(len(uniq_a))
                for i in range(len(uniq_a)):
                    for j in range(i + 1, min(i + 25, len(uniq_a))):
                        add_cooccurrence_pair(cooc, uniq_a[i], uniq_a[j], w)

    # ------------------------------------------------------------------
    # 3. YOUTUBE PLAYLIST CSVs INGESTION
    # ------------------------------------------------------------------
    video_titles = load_video_titles(data_dir)
    artists_before_playlists = set(artists.keys())
    yt_pl_ingested = 0
    yt_pl_videos = 0
    yt_pl_pending = 0
    for playlist in load_playlists(data_dir):
        pl_artists = []
        for row in playlist:
            yt_pl_videos += 1
            raw_artist, raw_song = clean_artist_display(row["artist"]), row["song"]
            if not raw_artist and row["channel"].endswith(" - Topic"):
                raw_artist, raw_song = clean_artist_display(row["channel"]), row["title"]
            if not raw_artist and row["video_id"]:
                info = video_titles.get(row["video_id"])
                if info is None:
                    yt_pl_pending += 1
                elif info:
                    raw_artist, raw_song = song_from_video(info["title"], info["channel"], artists_before_playlists)
            if not raw_artist or not raw_song:
                continue
            akey = normalize_artist_key(raw_artist)
            tkey = normalize_track_key(raw_song)
            if not akey or not tkey:
                continue

            yt_pl_ingested += 1
            artist_names[akey][raw_artist] += 1
            artists[akey]["yt_playlist_hits"] += 1
            pl_artists.append(akey)

            tid = f"{akey}::{tkey}"
            t_rec = tracks[tid]
            t_rec["artist_key"] = akey
            t_rec["track_key"] = tkey
            t_rec["artist_name"] = t_rec["artist_name"] or raw_artist
            t_rec["track_name"] = t_rec["track_name"] or raw_song
            t_rec["yt_playlist_hits"] += 1
            vid = row["video_id"]
            if vid and not t_rec["yt_video_id"]:
                t_rec["yt_video_id"] = vid

        uniq_a = list(dict.fromkeys(pl_artists))
        if 2 <= len(uniq_a) <= 100:
            w = 1.0 / math.sqrt(len(uniq_a))
            for i in range(len(uniq_a)):
                for j in range(i + 1, min(i + 20, len(uniq_a))):
                    add_cooccurrence_pair(cooc, uniq_a[i], uniq_a[j], w)

    # ------------------------------------------------------------------
    # 4. YOUTUBE & YOUTUBE MUSIC WATCH HISTORY (.html & .json)
    # ------------------------------------------------------------------
    known_music_artists = set(artists.keys())
    yt_html_path = os.path.join(data_dir, "youtube", "history", "watch-history.html")
    yt_json_path = os.path.join(data_dir, "youtube", "history", "watch-history.json")
    yt_hist_ingested = 0
    prev_yt_artist = ""

    if os.path.exists(yt_json_path):
        try:
            with open(yt_json_path, "r", encoding="utf-8", errors="replace") as fh:
                yt_jrows = json.load(fh)
        except Exception:
            yt_jrows = []
        for entry in yt_jrows:
            if not isinstance(entry, dict):
                continue
            hdr = entry.get("header") or ""
            url = entry.get("titleUrl") or ""
            title = re.sub(r"^Watched\s+", "", (entry.get("title") or "").strip())
            subs = entry.get("subtitles") or []
            channel = (subs[0].get("name") if subs and isinstance(subs[0], dict) else "") or ""
            is_ytm = (hdr == "YouTube Music") or ("music.youtube.com" in url)
            is_topic = channel.endswith(" - Topic")
            if not (is_ytm or is_topic):
                continue
            raw_artist = clean_artist_display(channel) if channel else ""
            raw_song = title
            if not raw_artist and " - " in title:
                p0, p1 = title.split(" - ", 1)
                raw_artist, raw_song = clean_artist_display(p0), p1.strip()
            ak = normalize_artist_key(raw_artist)
            tk = normalize_track_key(raw_song)
            if not ak or not tk:
                continue
            yt_hist_ingested += 1
            artist_names[ak][raw_artist] += 1
            iso_day = (entry.get("time") or "")[:10]
            a_rec = artists[ak]
            a_rec["yt_plays"] += 1
            if iso_day >= recent_since:
                a_rec["yt_recent_plays"] += 1
            tid = f"{ak}::{tk}"
            t_rec = tracks[tid]
            t_rec["artist_key"] = ak
            t_rec["track_key"] = tk
            t_rec["artist_name"] = t_rec["artist_name"] or raw_artist
            t_rec["track_name"] = t_rec["track_name"] or raw_song
            t_rec["yt_plays"] += 1
            vid = extract_yt_video_id(url)
            if vid and not t_rec["yt_video_id"]:
                t_rec["yt_video_id"] = vid
            touch_dates(a_rec, t_rec, iso_day)
            if prev_yt_artist and prev_yt_artist != ak:
                add_cooccurrence_pair(cooc, prev_yt_artist, ak, 0.25)
            prev_yt_artist = ak

    if os.path.exists(yt_html_path):
        with open(yt_html_path, "r", encoding="utf-8", errors="replace") as fh:
            raw_html = fh.read()

        cards = raw_html.split('<div class="outer-cell ')
        hdr_re = re.compile(r'mdl-typography--title">(YouTube(?: Music)?)<br></p>')
        link_re = re.compile(r'<a href="([^"]+)">(.*?)</a>', re.DOTALL)
        dt_re = re.compile(r'<br>([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4},[^<]+)<br>')

        for card in cards[1:]:
            hm = hdr_re.search(card)
            if not hm:
                continue
            product = hm.group(1)
            body_end = card.find("mdl-typography--caption")
            body = card[:body_end] if body_end != -1 else card
            links = link_re.findall(body)
            if not links:
                continue
            url, raw_title_html = links[0]
            if "/post/" in url:
                continue
            raw_channel_html = links[1][1] if len(links) >= 2 and ("/channel/" in links[1][0] or "/@" in links[1][0]) else ""
            dm = dt_re.search(body)
            raw_dt = dm.group(1) if dm else ""

            title = html_lib.unescape(raw_title_html or "").strip()
            channel = html_lib.unescape(raw_channel_html or "").strip()
            if not title or title.startswith("http") or title == "Deleted video":
                continue

            is_ytm = (product == "YouTube Music") or ("music.youtube.com" in url)
            is_topic = channel.endswith(" - Topic")

            raw_artist = ""
            raw_song = ""
            if is_topic:
                raw_artist = clean_artist_display(channel)
                raw_song = title
            elif is_ytm:
                if " - " in title and not channel:
                    parts = title.split(" - ", 1)
                    raw_artist, raw_song = clean_artist_display(parts[0]), parts[1].strip()
                elif channel:
                    raw_artist = clean_artist_display(channel)
                    raw_song = title
            else:
                if " - " in title:
                    cand_artist, cand_song = title.split(" - ", 1)
                    cand_key = normalize_artist_key(cand_artist)
                    if cand_key in known_music_artists:
                        raw_artist = clean_artist_display(cand_artist)
                        raw_song = cand_song.strip()

            akey = normalize_artist_key(raw_artist)
            tkey = normalize_track_key(raw_song)
            if not akey or not tkey:
                continue

            yt_hist_ingested += 1
            artist_names[akey][raw_artist] += 1
            iso_day = parse_yt_date_iso(html_lib.unescape(raw_dt))
            a_rec = artists[akey]
            a_rec["yt_plays"] += 1
            if iso_day >= recent_since:
                a_rec["yt_recent_plays"] += 1

            tid = f"{akey}::{tkey}"
            t_rec = tracks[tid]
            t_rec["artist_key"] = akey
            t_rec["track_key"] = tkey
            t_rec["artist_name"] = t_rec["artist_name"] or raw_artist
            t_rec["track_name"] = t_rec["track_name"] or raw_song
            t_rec["yt_plays"] += 1
            vid = extract_yt_video_id(url)
            if vid and not t_rec["yt_video_id"]:
                t_rec["yt_video_id"] = vid
            touch_dates(a_rec, t_rec, iso_day)

            if prev_yt_artist and prev_yt_artist != akey:
                add_cooccurrence_pair(cooc, prev_yt_artist, akey, 0.25)
            prev_yt_artist = akey

    # ------------------------------------------------------------------
    # 5. SCORE ARTISTS & TRACKS ACROSS ALL SOURCES
    # ------------------------------------------------------------------
    artist_rows = []
    raw_scores = {}
    raw_momentum = {}

    for akey, rec in artists.items():
        disp = artist_names[akey].most_common(1)[0][0] if artist_names[akey] else akey.title()
        genre = artist_genres[akey].most_common(1)[0][0] if artist_genres[akey] else ""

        has_sp = 1 if (rec["sp_plays"] > 0) else 0
        has_am = 1 if (rec["am_plays"] > 0 or rec["am_library_tracks"] > 0) else 0
        has_yt = 1 if (rec["yt_plays"] > 0 or rec["yt_playlist_hits"] > 0) else 0
        has_man = 1 if (akey in manual_favorite_keys) else 0
        platforms_count = max(has_man, has_sp + has_am + has_yt)

        sp_days_cnt = len(rec["sp_days"])
        eff_plays = (
            rec["sp_plays"] * 1.4
            + rec["am_plays"] * 0.75
            + rec["am_library_tracks"] * 0.5
            + rec["yt_plays"] * 1.0
            + math.log1p(rec["yt_playlist_hits"]) * 2.5
            + rec["am_playlist_hits"] * 1.5
            + (25.0 if has_man else 0.0)
        )

        total_sp_attempts = rec["sp_plays"] + rec["sp_skips"]
        is_rejected = 0
        if akey in manual_disliked_keys:
            is_rejected = 1
        elif not has_man:
            if total_sp_attempts >= 4 and (rec["sp_plays"] / total_sp_attempts) <= 0.22 and rec["am_plays"] == 0 and rec["yt_plays"] <= 1:
                is_rejected = 1
            elif rec["am_skips"] >= 4 and rec["am_plays"] == 0 and rec["sp_plays"] == 0:
                is_rejected = 1

        sp_component = math.log1p(rec["sp_plays"]) * 3.2 + math.log1p(sp_days_cnt) * 2.8
        am_component = math.log1p(rec["am_plays"]) * 2.6 + math.log1p(rec["am_library_tracks"]) * 1.3 + math.log1p(rec["am_playlist_hits"]) * 1.4
        yt_component = math.log1p(rec["yt_plays"]) * 2.5 + math.log1p(rec["yt_playlist_hits"]) * 1.1

        platform_mult = 1.0 + 0.16 * max(0, platforms_count - 1)
        skip_ratio = (rec["sp_skips"] + rec["am_skips"]) / max(1.0, eff_plays + rec["sp_skips"] + rec["am_skips"])
        skip_mult = max(0.35, 1.0 - 0.55 * skip_ratio) if not has_man else 1.0

        score = (sp_component + am_component + yt_component + rec["manual_boost"]) * platform_mult * skip_mult
        if is_rejected:
            score *= 0.10

        momentum = (
            math.log1p(rec["sp_recent_plays"]) * 4.2
            + math.log1p(rec["am_recent_plays"]) * 3.0
            + math.log1p(rec["yt_recent_plays"]) * 3.2
        ) * skip_mult

        raw_scores[akey] = score
        raw_momentum[akey] = momentum

        first_seen = "" if rec["first_seen"] == "9999-99-99" else rec["first_seen"]
        artist_rows.append((
            akey, disp,
            rec["sp_plays"], rec["sp_skips"], rec["sp_ms_played"], sp_days_cnt, rec["sp_recent_plays"],
            rec["am_plays"], rec["am_skips"], rec["am_library_tracks"], rec["am_playlist_hits"], rec["am_recent_plays"],
            rec["yt_plays"], rec["yt_playlist_hits"], rec["yt_recent_plays"],
            genre, platforms_count, round(eff_plays, 2),
            score, momentum, is_rejected, "other",
            first_seen, rec["last_seen"],
        ))

    max_score = max(raw_scores.values()) if raw_scores else 1.0
    max_mom = max(raw_momentum.values()) if raw_momentum else 1.0
    if max_score <= 0:
        max_score = 1.0
    if max_mom <= 0:
        max_mom = 1.0

    normalized_artist_rows = []
    for r in artist_rows:
        lst = list(r)
        lst[18] = round(100.0 * (lst[18] / max_score), 2)
        lst[19] = round(100.0 * (lst[19] / max_mom), 2)
        normalized_artist_rows.append(tuple(lst))

    # Everything slow is done; swap the new library in as one quick write
    conn = connect(db_path)
    conn.execute("DELETE FROM artists")
    conn.execute("DELETE FROM tracks")
    conn.execute("DELETE FROM cooccurrence")
    conn.executemany(
        """
        INSERT INTO external_artists (artist_key, display_name, deezer_id, nb_fan, picture_url, updated_at)
        VALUES (?, ?, ?, ?, ?, 'manual')
        ON CONFLICT(artist_key) DO UPDATE SET
            deezer_id = CASE WHEN excluded.deezer_id > 0 THEN excluded.deezer_id ELSE external_artists.deezer_id END,
            picture_url = CASE WHEN excluded.picture_url != '' THEN excluded.picture_url ELSE external_artists.picture_url END
        """,
        seed_artist_rows,
    )
    conn.executemany(
        "INSERT INTO artists VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        normalized_artist_rows,
    )

    track_rows = []
    for tid, tr in tracks.items():
        t_aff = (
            math.log1p(tr["sp_plays"]) * 3.5
            + math.log1p(tr["am_plays"]) * 2.8
            + math.log1p(tr["yt_plays"]) * 2.6
            + math.log1p(tr["yt_playlist_hits"]) * 1.0
            - math.log1p(tr["sp_skips"] + tr["am_skips"]) * 1.2
        )
        track_rows.append((
            tid,
            tr["artist_key"],
            tr["track_key"],
            tr["artist_name"],
            tr["track_name"],
            tr["album_name"],
            tr["genre"],
            tr["year"],
            tr["sp_plays"],
            tr["sp_skips"],
            tr["sp_uri"],
            tr["am_plays"],
            tr["am_skips"],
            tr["am_persistent_id"],
            tr["yt_plays"],
            tr["yt_playlist_hits"],
            tr["yt_video_id"],
            tr["last_played"],
            round(max(0.0, t_aff), 2),
        ))

    conn.executemany("INSERT INTO tracks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", track_rows)

    cooc_rows = [(a, b, round(w, 3)) for (a, b), w in cooc.items() if w >= 0.25]
    conn.executemany("INSERT INTO cooccurrence VALUES (?,?,?)", cooc_rows)

    conn.commit()
    conn.close()

    return {
        "manual_favorites": len(manual_favorite_keys),
        "apple_music_tracks": am_ingested,
        "spotify_events": sp_ingested,
        "youtube_playlist_videos": yt_pl_videos,
        "youtube_playlist_rows": yt_pl_ingested,
        "youtube_playlist_lookups_pending": yt_pl_pending,
        "youtube_history_music_plays": yt_hist_ingested,
        "unique_artists": len(normalized_artist_rows),
        "unique_tracks": len(track_rows),
        "cooccurrence_edges": len(cooc_rows),
    }
