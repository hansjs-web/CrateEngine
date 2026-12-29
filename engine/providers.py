import json
import os
import re
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from .db import connect
from .normalize import clean_artist_display, normalize_artist_key, normalize_track_key

USER_AGENT = "CrateEngine/2.0 (Cross-Platform Personal Music Discovery Studio)"


def _ssl_ctx():
    """Cross-platform SSL context supporting Windows, macOS (python.org & Homebrew), and Linux."""
    cafile = None
    try:
        import certifi
        cpath = certifi.where()
        if cpath and os.path.exists(cpath):
            cafile = cpath
    except Exception:
        pass
    if not cafile and os.path.exists("/etc/ssl/cert.pem"):
        cafile = "/etc/ssl/cert.pem"
    if cafile:
        os.environ.setdefault("SSL_CERT_FILE", cafile)
        return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def http_get_json_checked(url: str, timeout: float = 8.0) -> tuple[dict, int]:
    """Returns (data, HTTP status), so callers can tell "refused or offline" from "no results". Status 0 = no reply."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return {}, exc.code
    except Exception:
        return {}, 0
    if not isinstance(data, dict):
        return {}, 0
    if data.get("error") and not data.get("data"):
        return {}, 429  # Deezer reports "too many requests" inside a normal-looking reply
    return data, 200


def http_get_json(url: str, timeout: float = 8.0) -> dict:
    return http_get_json_checked(url, timeout)[0]


class RateLimiter:
    """Allows `calls` per `per` seconds and pauses completely for `per` seconds after a refusal."""

    def __init__(self, calls: int, per: float):
        self.calls = calls
        self.per = per
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        self._times = deque()
        self._paused_until = 0.0

    def try_acquire(self, reserve: int = 0) -> bool:
        """`reserve` leaves that many calls free for more urgent requests."""
        with self._lock:
            now = time.monotonic()
            while self._times and now - self._times[0] >= self.per:
                self._times.popleft()
            if now < self._paused_until or len(self._times) >= self.calls - reserve:
                return False
            self._times.append(now)
            return True

    def pause(self):
        with self._lock:
            self._paused_until = time.monotonic() + self.per


# Apple documents about 20 searches a minute and answers 403 beyond that
ITUNES_LIMITER = RateLimiter(calls=18, per=60.0)


def itunes_search(term: str, limit: int, reserve: int = 0) -> tuple[list, bool]:
    """Returns (songs, answered). answered is False when Apple refused or we are holding back."""
    if not ITUNES_LIMITER.try_acquire(reserve):
        return [], False
    q = urllib.parse.quote(term)
    data, status = http_get_json_checked(f"https://itunes.apple.com/search?term={q}&entity=song&limit={limit}")
    if status in (403, 429):
        ITUNES_LIMITER.pause()
    return data.get("results") or [], status == 200


def http_get_text(url: str, timeout: float = 10.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_ytm_search_url(artist: str, track: str = "") -> str:
    q = f"{artist} {track}".strip()
    return f"https://music.youtube.com/search?q={urllib.parse.quote(q)}"


def make_spotify_search_url(artist: str, track: str = "") -> str:
    q = f"{artist} {track}".strip()
    return f"https://open.spotify.com/search/{urllib.parse.quote(q)}"


def to_apple_music_app_url(itunes_url: str) -> str:
    if not itunes_url:
        return ""
    if itunes_url.startswith("https://music.apple.com"):
        return "music://" + itunes_url[len("https://"):]
    if itunes_url.startswith("https://itunes.apple.com"):
        return "music://music.apple.com" + itunes_url[len("https://itunes.apple.com"):]
    return itunes_url


# ----------------------------------------------------------------------
# LIVE CATALOG ARTIST SEARCH (For Onboarding & Custom Seed Picker)
# ----------------------------------------------------------------------
def catalog_search_artists(query: str, limit: int = 10) -> list[dict]:
    """Search global music catalog (Deezer + iTunes genre fallback) so brand-new users can pick any artist."""
    q_clean = (query or "").strip()
    if len(q_clean) < 2:
        return []
    q = urllib.parse.quote(q_clean)
    data = http_get_json(f"https://api.deezer.com/search/artist?q={q}&limit={limit}")
    items = data.get("data") or []
    out = []
    seen = set()
    for item in items:
        disp = clean_artist_display(item.get("name") or "")
        ak = normalize_artist_key(disp)
        if not ak or ak in seen:
            continue
        seen.add(ak)
        out.append({
            "artist_key": ak,
            "display_name": disp,
            "deezer_id": int(item.get("id") or 0),
            "nb_fan": int(item.get("nb_fan") or 0),
            "picture_url": item.get("picture_medium") or item.get("picture_big") or "",
        })
    return out


# ----------------------------------------------------------------------
# PUBLIC SPOTIFY PLAYLIST URL SCRAPER-FREE EMBED PARSER (No API Key Needed)
# ----------------------------------------------------------------------
def fetch_public_spotify_playlist(playlist_url: str) -> dict:
    """
    Parse a public open.spotify.com/playlist/<id> embed JSON payload to extract (artist, track) rows
    in ~1 second so testers on Spotify can onboard immediately without waiting days for a data export.
    """
    m = re.search(r"open\.spotify\.com/(?:embed/)?playlist/([A-Za-z0-9]+)", playlist_url or "")
    if not m:
        return {"ok": False, "error": "Please paste a valid https://open.spotify.com/playlist/... link."}
    pid = m.group(1)
    embed_html = http_get_text(f"https://open.spotify.com/embed/playlist/{pid}", timeout=10.0)
    if not embed_html:
        return {"ok": False, "error": "Could not reach Spotify embed page (check internet connection or playlist privacy)."}

    playlist_title = f"Spotify Playlist {pid[:6]}"
    tracks_out = []

    next_match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', embed_html, re.DOTALL)
    if next_match:
        try:
            nd = json.loads(next_match.group(1))
            entity = (
                nd.get("props", {})
                .get("pageProps", {})
                .get("state", {})
                .get("data", {})
                .get("entity", {})
            )
            if entity.get("name") or entity.get("title"):
                playlist_title = entity.get("name") or entity.get("title")
            for item in entity.get("trackList") or []:
                t_name = (item.get("title") or "").strip()
                # In Spotify embed JSON, 'subtitle' holds the artist(s) separated by \xa0 or commas
                raw_sub = (item.get("subtitle") or "").replace("\xa0", " ").strip()
                primary_artist = raw_sub.split(",")[0].strip() if raw_sub else ""
                if t_name and primary_artist:
                    tracks_out.append({
                        "artist": clean_artist_display(primary_artist),
                        "track": t_name,
                        "uri": item.get("uri") or "",
                    })
        except Exception:
            pass

    if not tracks_out:
        return {
            "ok": False,
            "error": "No tracks found on that link — make sure the Spotify playlist is set to Public.",
        }

    return {
        "ok": True,
        "playlist_id": pid,
        "playlist_name": playlist_title,
        "tracks": tracks_out,
    }


# ----------------------------------------------------------------------
# DEEZER GRAPH PROVIDER
# ----------------------------------------------------------------------
def deezer_resolve_artist(artist_name: str) -> dict:
    target_key = normalize_artist_key(artist_name)
    if not target_key:
        return {}
    q = urllib.parse.quote(artist_name)
    data = http_get_json(f"https://api.deezer.com/search/artist?q={q}&limit=6")
    items = data.get("data") or []
    if not items:
        return {}

    best = None
    for item in items:
        ik = normalize_artist_key(item.get("name") or "")
        if ik == target_key:
            best = item
            break
    if not best:
        for item in items:
            ik = normalize_artist_key(item.get("name") or "")
            if ik and (ik in target_key or target_key in ik):
                best = item
                break
    if not best:
        return {}

    return {
        "artist_key": normalize_artist_key(best.get("name") or artist_name),
        "display_name": clean_artist_display(best.get("name") or artist_name),
        "deezer_id": int(best.get("id") or 0),
        "nb_fan": int(best.get("nb_fan") or 0),
        "picture_url": best.get("picture_xl") or best.get("picture_big") or best.get("picture_medium") or "",
    }


def deezer_fetch_related(deezer_id: int, limit: int = 30) -> list:
    if not deezer_id:
        return []
    data = http_get_json(f"https://api.deezer.com/artist/{deezer_id}/related?limit={limit}")
    items = data.get("data") or []
    out = []
    for idx, item in enumerate(items):
        name = clean_artist_display(item.get("name") or "")
        ak = normalize_artist_key(name)
        if not ak:
            continue
        sim = round(1.0 / (1.0 + 0.045 * idx), 4)
        out.append({
            "artist_key": ak,
            "display_name": name,
            "deezer_id": int(item.get("id") or 0),
            "nb_fan": int(item.get("nb_fan") or 0),
            "picture_url": item.get("picture_xl") or item.get("picture_big") or item.get("picture_medium") or "",
            "rank_order": idx + 1,
            "similarity": sim,
        })
    return out


# Deezer's genre numbers, named the way Apple names them so lanes treat both the same
DEEZER_GENRES = {
    2: "World", 12: "World", 16: "World", 81: "World",
    65: "Regional Mexicano", 67: "Salsa", 71: "Latin", 75: "Brazilian", 122: "Reggaeton", 197: "Latin",
    84: "Country", 85: "Alternative", 95: "Children's Music", 98: "Classical", 106: "Electronic", 113: "Dance",
    116: "Hip-Hop/Rap", 129: "Jazz", 132: "Pop", 144: "Reggae", 152: "Rock", 153: "Blues", 165: "R&B/Soul",
    169: "Soul/Funk", 173: "Soundtrack", 186: "Christian", 464: "Metal", 466: "Folk",
}


def deezer_fetch_albums(deezer_id: int) -> tuple[list, bool]:
    data, status = http_get_json_checked(f"https://api.deezer.com/artist/{deezer_id}/albums?limit=40")
    return data.get("data") or [], status == 200


def deezer_genre_from_albums(albums: list) -> str:
    """The genre most of the artist's own releases carry (compilations are often mislabeled)."""
    counts = Counter(
        DEEZER_GENRES[a.get("genre_id")] for a in albums
        if a.get("genre_id") in DEEZER_GENRES and a.get("record_type") != "compile"
    )
    return counts.most_common(1)[0][0] if counts else ""


def deezer_fetch_top_tracks(deezer_id: int, artist_name: str, limit: int = 10, albums: list | None = None) -> list:
    if not deezer_id:
        return []
    data = http_get_json(f"https://api.deezer.com/artist/{deezer_id}/top?limit={limit}")
    items = data.get("data") or []
    if not items:
        return []

    if albums is None:
        albums, _ = deezer_fetch_albums(deezer_id)
    album_years = {}
    for alb_item in albums:
        aid = alb_item.get("id")
        rdate = (alb_item.get("release_date") or "")[:10]
        if aid and len(rdate) >= 4 and rdate[:4].isdigit():
            album_years[aid] = (rdate, int(rdate[:4]))
        atitle_k = normalize_track_key(alb_item.get("title") or "")
        if atitle_k and len(rdate) >= 4 and rdate[:4].isdigit():
            cur = album_years.get(atitle_k)
            yr_i = int(rdate[:4])
            if not cur or (0 < yr_i < cur[1]):
                album_years[atitle_k] = (rdate, yr_i)

    akey = normalize_artist_key(artist_name)
    out = []
    for idx, item in enumerate(items):
        title = (item.get("title") or "").strip()
        tkey = normalize_track_key(title)
        if not tkey:
            continue
        album = item.get("album") or {}
        alb_title = (album.get("title") or "").strip()
        hit_yr = album_years.get(album.get("id")) or album_years.get(normalize_track_key(alb_title)) or ("", 0)
        cover = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium") or ""
        out.append({
            "ext_track_id": f"{akey}::{tkey}",
            "artist_key": akey,
            "artist_name": artist_name,
            "track_key": tkey,
            "track_name": title,
            "album_name": alb_title,
            "release_date": hit_yr[0],
            "release_year": hit_yr[1],
            "duration_sec": int(item.get("duration") or 0),
            "rank_score": int(item.get("rank") or (100000 - idx * 5000)),
            "preview_url": item.get("preview") or "",
            "artwork_url": cover,
            "apple_track_url": "",
            "ytm_url": make_ytm_search_url(artist_name, title),
            "genre": "",
        })
    return out


def deezer_fetch_mp3_preview(artist_name: str, track_name: str) -> str:
    """Return a signed 30s MP3 preview URL from Deezer (used on Windows/Linux when decoding without ffmpeg)."""
    q = urllib.parse.quote(f"{artist_name} {track_name}".strip())
    ak = normalize_artist_key(artist_name)
    tk = normalize_track_key(track_name)
    data = http_get_json(f"https://api.deezer.com/search/track?q={q}&limit=5")
    for r in data.get("data") or []:
        r_artist = (r.get("artist") or {}).get("name") or ""
        same_song = normalize_track_key(r.get("title") or "") == tk
        if same_song and (not ak or normalize_artist_key(r_artist) == ak) and r.get("preview"):
            return r["preview"]
    return ""


# ----------------------------------------------------------------------
# APPLE iTUNES SEARCH PROVIDER
# ----------------------------------------------------------------------
def itunes_fetch_artist_tracks(artist_name: str, limit: int = 12, reserve: int = 0) -> tuple[dict, list, bool]:
    """Returns (artist details, tracks, whether Apple actually answered)."""
    target_key = normalize_artist_key(artist_name)
    if not target_key:
        return {}, [], True
    results, answered = itunes_search(artist_name, limit * 2, reserve)

    artist_meta = {}
    tracks = []
    seen_tkeys = set()

    for idx, r in enumerate(results):
        r_artist = clean_artist_display(r.get("artistName") or "")
        if normalize_artist_key(r_artist) != target_key:
            continue
        title = (r.get("trackName") or "").strip()
        tkey = normalize_track_key(title)
        if not tkey or tkey in seen_tkeys:
            continue
        seen_tkeys.add(tkey)

        genre = (r.get("primaryGenreName") or "").strip()
        if not artist_meta:
            artist_meta = {
                "itunes_artist_id": int(r.get("artistId") or 0),
                "itunes_genre": genre,
                "apple_artist_url": to_apple_music_app_url(r.get("artistViewUrl") or ""),
            }

        rel_date = (r.get("releaseDate") or "")[:10]
        rel_year = int(rel_date[:4]) if len(rel_date) >= 4 and rel_date[:4].isdigit() else 0
        art = (r.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
        track_url = to_apple_music_app_url(r.get("trackViewUrl") or r.get("collectionViewUrl") or "")

        tracks.append({
            "ext_track_id": f"{target_key}::{tkey}",
            "artist_key": target_key,
            "artist_name": r_artist,
            "track_key": tkey,
            "track_name": title,
            "album_name": (r.get("collectionName") or "").strip(),
            "release_date": rel_date,
            "release_year": rel_year,
            "duration_sec": int((r.get("trackTimeMillis") or 0) // 1000),
            "rank_score": 100000 - idx * 4000,
            "preview_url": r.get("previewUrl") or "",
            "artwork_url": art,
            "apple_track_url": track_url,
            "ytm_url": make_ytm_search_url(r_artist, title),
            "genre": genre,
        })
        if len(tracks) >= limit:
            break

    return artist_meta, tracks, answered


def refresh_single_preview(artist_name: str, track_name: str, reserve: int = 0) -> dict:
    """Preview and artwork for exactly this song, or {}. Never another song by the same artist."""
    q = urllib.parse.quote(f"{artist_name} {track_name}")
    ak = normalize_artist_key(artist_name)
    tk = normalize_track_key(track_name)

    for r in itunes_search(f"{artist_name} {track_name}", 6, reserve)[0]:
        if (
            normalize_artist_key(r.get("artistName") or "") == ak
            and normalize_track_key(r.get("trackName") or "") == tk
            and r.get("previewUrl")
        ):
            return {
                "preview_url": r["previewUrl"],
                "apple_track_url": to_apple_music_app_url(r.get("trackViewUrl") or ""),
                "artwork_url": (r.get("artworkUrl100") or "").replace("100x100bb", "600x600bb"),
                "album_name": r.get("collectionName") or "",
                "duration_sec": int((r.get("trackTimeMillis") or 0) / 1000),
            }

    dz_data = http_get_json(f"https://api.deezer.com/search/track?q={q}&limit=6")
    for r in dz_data.get("data") or []:
        r_artist = (r.get("artist") or {}).get("name") or ""
        if normalize_artist_key(r_artist) == ak and normalize_track_key(r.get("title") or "") == tk and r.get("preview"):
            alb = r.get("album") or {}
            return {
                "preview_url": r["preview"],
                "apple_track_url": "",
                "artwork_url": alb.get("cover_xl") or alb.get("cover_medium") or "",
                "album_name": alb.get("title") or "",
                "duration_sec": int(r.get("duration") or 0),
            }
    return {}


# ----------------------------------------------------------------------
# CACHE-BACKED GRAPH EXPANDER & TRACK HYDRATOR
# ----------------------------------------------------------------------
def _run_all(worker, items: list, max_workers: int) -> list:
    """Run every lookup and return the successful results, before anything touches the database."""
    out = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for fut in as_completed([pool.submit(worker, item) for item in items]):
            try:
                out.append(fut.result())
            except Exception:
                continue
    return out


def expand_seed_artists(db_path: str, seed_artists: list[tuple[str, str]], max_workers: int = 8) -> int:
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row

    to_fetch = []
    for akey, disp in seed_artists:
        row = conn.execute(
            "SELECT deezer_id, fetched_related FROM external_artists WHERE artist_key = ?",
            (akey,),
        ).fetchone()
        if not row or not row["fetched_related"]:
            to_fetch.append((akey, disp, row["deezer_id"] if row else 0))

    if not to_fetch:
        conn.close()
        return 0

    def _worker(item):
        akey, disp, dz_id = item
        meta = {"artist_key": akey, "display_name": disp, "deezer_id": dz_id, "nb_fan": 0, "picture_url": ""}
        if not dz_id:
            resolved = deezer_resolve_artist(disp)
            if resolved:
                meta.update(resolved)
                meta["artist_key"] = akey
        related = deezer_fetch_related(meta["deezer_id"], limit=32) if meta["deezer_id"] else []
        return akey, meta, related

    conn.close()
    results = _run_all(_worker, to_fetch, max_workers)

    ts = now_iso()
    fetched_count = 0
    conn = connect(db_path)
    for akey, meta, related in results:
        if not meta["deezer_id"]:
            continue
        fetched_count += 1
        conn.execute(
            """
            INSERT INTO external_artists (artist_key, display_name, deezer_id, nb_fan, picture_url, fetched_related, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(artist_key) DO UPDATE SET
                deezer_id = CASE WHEN excluded.deezer_id > 0 THEN excluded.deezer_id ELSE external_artists.deezer_id END,
                nb_fan = CASE WHEN excluded.nb_fan > 0 THEN excluded.nb_fan ELSE external_artists.nb_fan END,
                picture_url = CASE WHEN excluded.picture_url != '' THEN excluded.picture_url ELSE external_artists.picture_url END,
                fetched_related = CASE WHEN excluded.fetched_related > 0 THEN 1 ELSE external_artists.fetched_related END,
                updated_at = excluded.updated_at
            """,
            (akey, meta["display_name"], meta["deezer_id"], meta["nb_fan"], meta["picture_url"], 1 if related else 0, ts),
        )
        for rel in related:
            conn.execute(
                """
                INSERT INTO external_artists (artist_key, display_name, deezer_id, nb_fan, picture_url, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(artist_key) DO UPDATE SET
                    deezer_id = CASE WHEN excluded.deezer_id > 0 THEN excluded.deezer_id ELSE external_artists.deezer_id END,
                    nb_fan = CASE WHEN excluded.nb_fan > 0 THEN excluded.nb_fan ELSE external_artists.nb_fan END,
                    picture_url = CASE WHEN excluded.picture_url != '' THEN excluded.picture_url ELSE external_artists.picture_url END
                """,
                (rel["artist_key"], rel["display_name"], rel["deezer_id"], rel["nb_fan"], rel["picture_url"], ts),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO external_relations (seed_artist_key, related_artist_key, rank_order, similarity, source)
                VALUES (?, ?, ?, ?, 'deezer')
                """,
                (akey, rel["artist_key"], rel["rank_order"], rel["similarity"]),
            )

    conn.commit()
    conn.close()
    return fetched_count


def hydrate_exact_songs(db_path: str, songs: list[dict], max_workers: int = 4) -> None:
    """Look up library songs that aren't among their artist's fetched hits, and remember what was found."""
    conn = connect(db_path)
    known = {
        s["track_id"] for s in songs
        if conn.execute("SELECT 1 FROM external_tracks WHERE ext_track_id = ? AND preview_url != ''", (s["track_id"],)).fetchone()
    }
    conn.close()

    def _worker(song):
        return song, refresh_single_preview(song["artist_name"], song["track_name"], reserve=4)

    results = _run_all(_worker, [s for s in songs if s["track_id"] not in known], max_workers)

    conn = connect(db_path)
    conn.executemany(
        """
        INSERT INTO external_tracks (
            ext_track_id, artist_key, artist_name, track_key, track_name,
            album_name, duration_sec, preview_url, artwork_url, apple_track_url
        ) VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(ext_track_id) DO UPDATE SET
            preview_url = excluded.preview_url,
            artwork_url = CASE WHEN excluded.artwork_url != '' THEN excluded.artwork_url ELSE external_tracks.artwork_url END
        """,
        [
            (
                song["track_id"], song["artist_key"], song["artist_name"], song["track_key"], song["track_name"],
                found["album_name"], found["duration_sec"], found["preview_url"], found["artwork_url"], found["apple_track_url"],
            )
            for song, found in results if found
        ],
    )
    conn.commit()
    conn.close()


def hydrate_candidate_tracks(db_path: str, candidates: list[tuple[str, str, int]], max_workers: int = 4) -> int:
    """Fetch songs and a genre for artists that lack them, including genres that an earlier refusal left blank."""
    conn = connect(db_path)
    conn.row_factory = sqlite3.Row

    to_fetch = []
    for akey, disp, dz_id in candidates:
        row = conn.execute(
            "SELECT fetched_tracks, deezer_id, itunes_genre, genre_checked FROM external_artists WHERE artist_key = ?",
            (akey,),
        ).fetchone()
        needs_tracks = not row or not row["fetched_tracks"]
        needs_genre = not row or not (row["itunes_genre"] or row["genre_checked"])
        if needs_tracks or needs_genre:
            to_fetch.append((akey, disp, dz_id or (row["deezer_id"] if row else 0), needs_tracks))
    conn.close()
    if not to_fetch:
        return 0

    def _worker(item):
        akey, disp, dz_id, needs_tracks = item
        it_meta, it_tracks, apple_answered = {}, [], False
        if needs_tracks:
            it_meta, it_tracks, apple_answered = itunes_fetch_artist_tracks(disp, limit=10, reserve=4)
        genre = it_meta.get("itunes_genre", "")
        few_previews = needs_tracks and sum(1 for t in it_tracks if t["preview_url"]) < 3

        dz_tracks, deezer_answered = [], False
        if few_previews or not genre:
            dz_id = dz_id or deezer_resolve_artist(disp).get("deezer_id", 0)
            if dz_id:
                albums, deezer_answered = deezer_fetch_albums(dz_id)
                genre = genre or deezer_genre_from_albums(albums)
                if few_previews:
                    dz_tracks = deezer_fetch_top_tracks(dz_id, disp, limit=8, albums=albums)
        if not needs_tracks and not genre:
            it_meta, _, apple_answered = itunes_fetch_artist_tracks(disp, limit=10, reserve=4)
            genre = it_meta.get("itunes_genre", "")

        merged = {}
        for t in it_tracks:
            merged[t["ext_track_id"]] = t
        for t in dz_tracks:
            tid = t["ext_track_id"]
            if tid not in merged:
                merged[tid] = t
            elif not merged[tid]["preview_url"] and t["preview_url"]:
                merged[tid]["preview_url"] = t["preview_url"]
        # Only stop asking about a blank genre once both services have really answered
        genre_checked = 1 if genre or (apple_answered and deezer_answered) else 0
        return akey, disp, dz_id, it_meta, genre, genre_checked, needs_tracks, list(merged.values())

    results = _run_all(_worker, to_fetch, max_workers)

    ts = now_iso()
    hydrated = 0
    conn = connect(db_path)
    for akey, disp, dz_id, it_meta, genre, genre_checked, needs_tracks, track_list in results:
        if not needs_tracks:
            conn.execute(
                "UPDATE external_artists SET itunes_genre = ?, genre_checked = ? WHERE artist_key = ?",
                (genre, genre_checked, akey),
            )
            continue
        if not track_list:
            continue
        hydrated += 1
        conn.execute(
            """
            INSERT INTO external_artists (
                artist_key, display_name, deezer_id, itunes_artist_id, itunes_genre, genre_checked, apple_artist_url, fetched_tracks, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(artist_key) DO UPDATE SET
                deezer_id = CASE WHEN external_artists.deezer_id > 0 THEN external_artists.deezer_id ELSE excluded.deezer_id END,
                itunes_artist_id = CASE WHEN excluded.itunes_artist_id > 0 THEN excluded.itunes_artist_id ELSE external_artists.itunes_artist_id END,
                itunes_genre = CASE WHEN excluded.itunes_genre != '' THEN excluded.itunes_genre ELSE external_artists.itunes_genre END,
                genre_checked = excluded.genre_checked,
                apple_artist_url = CASE WHEN excluded.apple_artist_url != '' THEN excluded.apple_artist_url ELSE external_artists.apple_artist_url END,
                fetched_tracks = 1,
                updated_at = excluded.updated_at
            """,
            (
                akey,
                disp,
                dz_id,
                it_meta.get("itunes_artist_id", 0),
                genre,
                genre_checked,
                it_meta.get("apple_artist_url", ""),
                ts,
            ),
        )
        for tr in track_list:
            conn.execute(
                """
                INSERT OR REPLACE INTO external_tracks (
                    ext_track_id, artist_key, artist_name, track_key, track_name,
                    album_name, release_date, release_year, duration_sec, rank_score,
                    preview_url, artwork_url, apple_track_url, ytm_url, genre
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    tr["ext_track_id"],
                    tr["artist_key"],
                    tr["artist_name"],
                    tr["track_key"],
                    tr["track_name"],
                    tr["album_name"],
                    tr["release_date"],
                    tr["release_year"],
                    tr["duration_sec"],
                    tr["rank_score"],
                    tr["preview_url"],
                    tr["artwork_url"],
                    tr["apple_track_url"],
                    tr["ytm_url"],
                    tr["genre"],
                ),
            )

    conn.commit()
    conn.close()
    return hydrated


# ----------------------------------------------------------------------
# OFFICIAL YOUTUBE EMBED RESOLVER
# ----------------------------------------------------------------------
def ensure_yt_columns(conn: sqlite3.Connection):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(external_tracks)").fetchall()}
    for col_name, col_def in (
        ("yt_video_id", "TEXT DEFAULT ''"),
        ("yt_fallbacks", "TEXT DEFAULT ''"),
        ("yt_duration_sec", "INTEGER DEFAULT 0"),
    ):
        if col_name not in cols:
            conn.execute(f"ALTER TABLE external_tracks ADD COLUMN {col_name} {col_def}")
    conn.commit()


def _is_yt_embeddable(video_id: str) -> bool:
    if not video_id:
        return False
    url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={urllib.parse.quote(video_id)}&format=json"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=3.5, context=_ssl_ctx()) as resp:
            return resp.status == 200
    except Exception:
        return False


def resolve_youtube_embed(db_path: str, artist_name: str, track_name: str) -> dict:
    akey = normalize_artist_key(artist_name)
    tkey = normalize_track_key(track_name)
    ext_id = f"{akey}::{tkey}"

    conn = connect(db_path)
    conn.row_factory = sqlite3.Row
    ensure_yt_columns(conn)

    row = conn.execute(
        "SELECT yt_video_id, yt_fallbacks, yt_duration_sec, duration_sec FROM external_tracks WHERE ext_track_id = ?",
        (ext_id,),
    ).fetchone()
    if row and row["yt_video_id"]:
        vid = row["yt_video_id"]
        fbs = [x for x in (row["yt_fallbacks"] or "").split(",") if x]
        dur = row["yt_duration_sec"] or row["duration_sec"] or 240
        conn.close()
        return {
            "video_id": vid,
            "fallback_ids": fbs,
            "duration_sec": dur,
            "ytm_url": f"https://music.youtube.com/watch?v={vid}",
            "cached": True,
        }

    hist = conn.execute("SELECT yt_video_id FROM tracks WHERE track_id = ? AND yt_video_id != ''", (ext_id,)).fetchone()
    conn.close()

    candidates = []
    if hist and hist["yt_video_id"] and _is_yt_embeddable(hist["yt_video_id"]):
        candidates.append((hist["yt_video_id"], 240))

    try:
        import yt_dlp
        _ssl_ctx()
        opts = {"extract_flat": True, "quiet": True, "no_warnings": True}
        query = f"ytsearch6:{artist_name} - {track_name} official audio"
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(query, download=False)

        entries = info.get("entries") or []
        scored = []
        for idx, e in enumerate(entries):
            vid = e.get("id") or ""
            if not vid or len(vid) < 6:
                continue
            dur = int(e.get("duration") or 0)
            if (dur > 0 and dur < 45) or dur > 1400:
                continue
            title_l = (e.get("title") or "").lower()
            chan_l = (e.get("channel") or e.get("uploader") or "").lower()
            score = 100 - idx * 8
            if " - topic" in chan_l or "official audio" in title_l:
                score += 25
            if tkey and tkey in normalize_track_key(title_l):
                score += 20
            if akey and (akey in normalize_artist_key(title_l) or akey in normalize_artist_key(chan_l)):
                score += 20
            if "live" in title_l and "live" not in track_name.lower():
                score -= 15
            if "cover" in title_l and "cover" not in track_name.lower():
                score -= 35
            scored.append((score, vid, dur))

        scored.sort(key=lambda x: x[0], reverse=True)
        for _, vid, dur in scored:
            if any(c[0] == vid for c in candidates):
                continue
            if _is_yt_embeddable(vid):
                candidates.append((vid, dur or 240))
                if len(candidates) >= 3:
                    break
    except Exception:
        pass

    if not candidates:
        return {"video_id": "", "fallback_ids": [], "duration_sec": 0, "ytm_url": make_ytm_search_url(artist_name, track_name)}

    primary_vid, primary_dur = candidates[0]
    fallback_ids = [c[0] for c in candidates[1:]]
    ytm_direct = f"https://music.youtube.com/watch?v={primary_vid}"

    conn = connect(db_path)
    ensure_yt_columns(conn)
    conn.execute(
        """
        UPDATE external_tracks
        SET yt_video_id = ?, yt_fallbacks = ?, yt_duration_sec = ?, ytm_url = ?
        WHERE ext_track_id = ?
        """,
        (primary_vid, ",".join(fallback_ids), primary_dur, ytm_direct, ext_id),
    )
    conn.commit()
    conn.close()

    return {
        "video_id": primary_vid,
        "fallback_ids": fallback_ids,
        "duration_sec": primary_dur,
        "ytm_url": ytm_direct,
        "cached": False,
    }
