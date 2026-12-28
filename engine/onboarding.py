import glob
import io
import json
import os
import plistlib
import subprocess
import sys
import zipfile
from datetime import datetime, timezone

from .db import connect
from .normalize import clean_artist_display, is_non_music_apple_item, normalize_artist_key
from .providers import fetch_public_spotify_playlist
from .youtube_playlists import parse_playlist_csv

# Curated multi-genre starter suggestions for rapid 60-second onboarding across ALL musical worlds
STARTER_GENRE_SUGGESTIONS = [
    {"genre": "Indie & Alt-Rock", "artists": ["Radiohead", "Arctic Monkeys", "Phoebe Bridgers", "The Strokes", "Tame Impala", "The National"]},
    {"genre": "Hip-Hop & Rap", "artists": ["Kendrick Lamar", "Outkast", "J. Cole", "A Tribe Called Quest", "Tyler, The Creator", "MF DOOM"]},
    {"genre": "R&B, Soul & Funk", "artists": ["SZA", "Frank Ocean", "Stevie Wonder", "Khruangbin", "Anderson .Paak", "Erykah Badu"]},
    {"genre": "Electronic & House", "artists": ["Daft Punk", "Fred again..", "RÜFÜS DU SOL", "ODESZA", "Disclosure", "Bonobo"]},
    {"genre": "Country, Folk & Americana", "artists": ["Chris Stapleton", "Zach Bryan", "Sturgill Simpson", "Jason Isbell", "Kacey Musgraves", "Fleet Foxes"]},
    {"genre": "Pop & Synth-Pop", "artists": ["Chappell Roan", "Dua Lipa", "The Weeknd", "Charli xcx", "Lorde", "Depeche Mode"]},
    {"genre": "Classic & Hard Rock", "artists": ["Led Zeppelin", "Fleetwood Mac", "Tom Petty", "Foo Fighters", "Queens of the Stone Age", "Pearl Jam"]},
    {"genre": "Metal, Punk & Heavy", "artists": ["Metallica", "Mastodon", "Gojira", "Judas Priest", "Turnstile", "Deftones"]},
    {"genre": "Jazz, Blues & Instrumental", "artists": ["Miles Davis", "Kamasi Washington", "Gary Clark Jr.", "John Coltrane", "Snarky Puppy", "Nils Frahm"]},
    {"genre": "Latin & Global", "artists": ["Bad Bunny", "ROSALÍA", "Burna Boy", "Karol G", "Tems", "Peso Pluma"]},
]


def _manual_seeds_path(data_dir: str) -> str:
    return os.path.join(data_dir, "manual_seeds.json")


def load_manual_seeds(data_dir: str) -> dict:
    path = _manual_seeds_path(data_dir)
    if not os.path.exists(path):
        return {"favorites": [], "disliked": []}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return {
            "favorites": data.get("favorites") or [],
            "disliked": data.get("disliked") or [],
        }
    except Exception:
        return {"favorites": [], "disliked": []}


def save_manual_seeds(data_dir: str, favorites: list[dict], disliked: list[dict]) -> dict:
    os.makedirs(data_dir, exist_ok=True)
    fav_out = []
    seen_f = set()
    for item in favorites or []:
        name = clean_artist_display(item.get("display_name") or item.get("name") or "")
        ak = normalize_artist_key(name)
        if not ak or ak in seen_f:
            continue
        seen_f.add(ak)
        fav_out.append({
            "artist_key": ak,
            "display_name": name,
            "deezer_id": int(item.get("deezer_id") or 0),
            "nb_fan": int(item.get("nb_fan") or 0),
            "picture_url": item.get("picture_url") or "",
            "genre": item.get("genre") or "",
        })

    dis_out = []
    seen_d = set()
    for item in disliked or []:
        name = clean_artist_display(item.get("display_name") or item.get("name") or "")
        ak = normalize_artist_key(name)
        if not ak or ak in seen_d or ak in seen_f:
            continue
        seen_d.add(ak)
        dis_out.append({
            "artist_key": ak,
            "display_name": name,
            "deezer_id": int(item.get("deezer_id") or 0),
            "picture_url": item.get("picture_url") or "",
        })

    payload = {"favorites": fav_out, "disliked": dis_out}
    with open(_manual_seeds_path(data_dir), "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return payload


def get_onboarding_status(data_dir: str, db_path: str) -> dict:
    seeds = load_manual_seeds(data_dir)
    am_tracks_path = os.path.join(data_dir, "apple_music", "tracks.json")
    am_count = 0
    if os.path.exists(am_tracks_path):
        try:
            with open(am_tracks_path, "r", encoding="utf-8") as fh:
                am_count = len(json.load(fh))
        except Exception:
            pass

    sp_files = glob.glob(os.path.join(data_dir, "spotify", "Streaming_History_Audio_*.json"))
    sp_pub_path = os.path.join(data_dir, "spotify", "public_playlists.json")
    sp_pl_count = 0
    if os.path.exists(sp_pub_path):
        try:
            with open(sp_pub_path, "r", encoding="utf-8") as fh:
                sp_pl_count = len(json.load(fh))
        except Exception:
            pass

    yt_hist_exists = (
        os.path.exists(os.path.join(data_dir, "youtube", "history", "watch-history.html"))
        or os.path.exists(os.path.join(data_dir, "youtube", "history", "watch-history.json"))
    )
    yt_pls = glob.glob(os.path.join(data_dir, "youtube", "playlists", "*.csv"))

    db_artists = 0
    db_tracks = 0
    if os.path.exists(db_path):
        try:
            conn = connect(db_path)
            db_artists = conn.execute("SELECT COUNT(*) FROM artists WHERE is_rejected = 0").fetchone()[0]
            db_tracks = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
            conn.close()
        except Exception:
            pass

    return {
        "is_macos": sys.platform == "darwin",
        "platform": sys.platform,
        "needs_onboarding": db_artists == 0,
        "db_artists": db_artists,
        "db_tracks": db_tracks,
        "manual_seeds": seeds,
        "sources": {
            "manual_favorites": len(seeds["favorites"]),
            "manual_disliked": len(seeds["disliked"]),
            "apple_music_tracks": am_count,
            "spotify_history_files": len(sp_files),
            "spotify_playlists": sp_pl_count,
            "youtube_watch_history": yt_hist_exists,
            "youtube_playlist_csvs": len(yt_pls),
        },
        "starter_genres": STARTER_GENRE_SUGGESTIONS,
    }


# ----------------------------------------------------------------------
# 1. MAC 1-CLICK LOCAL APPLE MUSIC IMPORTER (Zero XML Export Needed!)
# ----------------------------------------------------------------------
def import_local_macos_apple_music(data_dir: str) -> dict:
    if sys.platform != "darwin":
        return {
            "ok": False,
            "error": "Direct Music.app automation is macOS-only. On Windows, export Library.xml from Apple Music / iTunes and drop it in.",
        }

    jxa = r"""
    const Music = Application('Music');
    const trs = Music.libraryPlaylists[0].tracks;
    const names = trs.name();
    const artists = trs.artist();
    const albums = trs.album();
    const genres = trs.genre();
    const years = trs.year();
    const plays = trs.playedCount();
    const skips = trs.skippedCount();
    const durations = trs.duration();
    const pids = trs.persistentID();
    let addedDates = [];
    let playedDates = [];
    try { addedDates = trs.dateAdded(); } catch (e) {}
    try { playedDates = trs.playedDate(); } catch (e) {}

    const tracksOut = [];
    for (let i = 0; i < names.length; i++) {
      if (!names[i] || !artists[i]) continue;
      const ad = (addedDates[i] && addedDates[i].toISOString) ? addedDates[i].toISOString() : "";
      const pd = (playedDates[i] && playedDates[i].toISOString) ? playedDates[i].toISOString() : "";
      tracksOut.push({
        persistent_id: pids[i] || "",
        title: names[i] || "",
        artist: artists[i] || "",
        album: albums[i] || "",
        genre: genres[i] || "",
        year: years[i] || 0,
        play_count: plays[i] || 0,
        skip_count: skips[i] || 0,
        total_time_ms: Math.round((durations[i] || 0) * 1000),
        added_date: ad,
        last_played_date: pd
      });
    }

    const plsOut = [];
    const uPls = Music.userPlaylists();
    for (let p = 0; p < uPls.length; p++) {
      try {
        const pl = uPls[p];
        if (pl.specialKind && pl.specialKind() !== "none") continue;
        const tpids = pl.tracks.persistentID();
        if (tpids && tpids.length >= 2 && tpids.length <= 500) {
          plsOut.push({ name: pl.name(), track_ids: tpids });
        }
      } catch (e) {}
    }
    JSON.stringify({ tracks: tracksOut, playlists: plsOut });
    """

    try:
        res = subprocess.run(
            ["osascript", "-l", "JavaScript", "-e", jxa],
            capture_output=True,
            text=True,
            timeout=90,
        )
        if res.returncode != 0:
            err = (res.stderr or "").strip()
            return {
                "ok": False,
                "error": (
                    "macOS blocked or couldn't read Music.app. Open Music.app once and click 'Allow' when macOS asks "
                    f"(or enable in System Settings → Privacy & Security → Automation). Details: {err[:180]}"
                ),
            }
        parsed = json.loads(res.stdout.strip() or "{}")
    except Exception as exc:
        return {"ok": False, "error": f"Failed reading macOS Music.app: {exc}"}

    tracks = [t for t in (parsed.get("tracks") or []) if not is_non_music_apple_item(t)]
    playlists = parsed.get("playlists") or []
    am_dir = os.path.join(data_dir, "apple_music")
    os.makedirs(am_dir, exist_ok=True)
    with open(os.path.join(am_dir, "tracks.json"), "w", encoding="utf-8") as fh:
        json.dump(tracks, fh, ensure_ascii=False)
    with open(os.path.join(am_dir, "playlists.json"), "w", encoding="utf-8") as fh:
        json.dump(playlists, fh, ensure_ascii=False)

    return {
        "ok": True,
        "tracks_imported": len(tracks),
        "playlists_imported": len(playlists),
    }


# ----------------------------------------------------------------------
# 2. APPLE MUSIC / iTUNES Library.xml PARSER (Windows PC & Mac Manual Drop)
# ----------------------------------------------------------------------
def import_apple_music_xml_bytes(raw_bytes: bytes, data_dir: str) -> dict:
    try:
        # Handle Library.xml directly or zipped Library.xml
        if raw_bytes[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                xml_names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
                if not xml_names:
                    return {"ok": False, "error": "No .xml file found inside that zip archive."}
                raw_bytes = zf.read(xml_names[0])
        plist = plistlib.loads(raw_bytes)
    except Exception as exc:
        return {"ok": False, "error": f"Could not parse Apple Music Library.xml: {exc}"}

    raw_tracks = plist.get("Tracks") or {}
    if not raw_tracks:
        return {"ok": False, "error": "Library.xml did not contain any Tracks entries."}

    def _fmt_dt(val) -> str:
        if isinstance(val, datetime):
            return val.strftime("%Y-%m-%dT%H:%M:%SZ")
        return str(val or "")

    tid_to_pid = {}
    tracks_out = []
    for k, tr in raw_tracks.items():
        if tr.get("Podcast") or tr.get("Audiobook") or tr.get("Has Video"):
            continue
        pid = str(tr.get("Persistent ID") or k)
        tid_to_pid[str(tr.get("Track ID") or k)] = pid
        item = {
            "persistent_id": pid,
            "title": (tr.get("Name") or "").strip(),
            "artist": (tr.get("Artist") or tr.get("Album Artist") or "").strip(),
            "album": (tr.get("Album") or "").strip(),
            "genre": (tr.get("Genre") or "").strip(),
            "year": int(tr.get("Year") or 0),
            "play_count": int(tr.get("Play Count") or 0),
            "skip_count": int(tr.get("Skip Count") or 0),
            "total_time_ms": int(tr.get("Total Time") or 0),
            "added_date": _fmt_dt(tr.get("Date Added")),
            "last_played_date": _fmt_dt(tr.get("Play Date UTC")),
        }
        if item["title"] and item["artist"] and not is_non_music_apple_item(item):
            tracks_out.append(item)

    playlists_out = []
    for pl in plist.get("Playlists") or []:
        if pl.get("Master") or pl.get("Distinguished Kind") or pl.get("Folder"):
            continue
        items = pl.get("Playlist Items") or []
        pids = [tid_to_pid[str(it.get("Track ID"))] for it in items if str(it.get("Track ID")) in tid_to_pid]
        if 2 <= len(pids) <= 500:
            playlists_out.append({"name": pl.get("Name") or "Playlist", "track_ids": pids})

    am_dir = os.path.join(data_dir, "apple_music")
    os.makedirs(am_dir, exist_ok=True)
    with open(os.path.join(am_dir, "tracks.json"), "w", encoding="utf-8") as fh:
        json.dump(tracks_out, fh, ensure_ascii=False)
    with open(os.path.join(am_dir, "playlists.json"), "w", encoding="utf-8") as fh:
        json.dump(playlists_out, fh, ensure_ascii=False)

    return {
        "ok": True,
        "tracks_imported": len(tracks_out),
        "playlists_imported": len(playlists_out),
    }


# ----------------------------------------------------------------------
# 3. SPOTIFY IMPORTER (.zip, Extended JSON, Quick Account JSON, or Public Playlist URL)
# ----------------------------------------------------------------------
def _convert_spotify_json_blob(obj, stream_rows_out: list, playlists_out: list):
    if isinstance(obj, list):
        for r in obj:
            if not isinstance(r, dict):
                continue
            # Format 1: Extended Streaming History
            if "master_metadata_track_name" in r or "ms_played" in r:
                if r.get("master_metadata_track_name") and r.get("master_metadata_album_artist_name"):
                    stream_rows_out.append(r)
            # Format 2: Quick Account Data (StreamingHistory_music_*.json / StreamingHistory0.json)
            elif "trackName" in r and "artistName" in r:
                end_t = (r.get("endTime") or "").strip()
                ts_iso = end_t.replace(" ", "T") + ":00Z" if (len(end_t) == 16 and " " in end_t) else end_t
                stream_rows_out.append({
                    "ts": ts_iso,
                    "ms_played": int(r.get("msPlayed") or 0),
                    "master_metadata_track_name": r.get("trackName"),
                    "master_metadata_album_artist_name": r.get("artistName"),
                    "master_metadata_album_album_name": "",
                    "reason_end": "trackdone" if int(r.get("msPlayed") or 0) >= 35000 else "fwdbtn",
                    "skipped": int(r.get("msPlayed") or 0) < 25000,
                })
    elif isinstance(obj, dict):
        # Format 3A: Quick Account Data YourLibrary.json
        if isinstance(obj.get("tracks"), list):
            lib_pl = []
            for t in obj["tracks"]:
                if isinstance(t, dict) and t.get("artist") and t.get("track"):
                    stream_rows_out.append({
                        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "ms_played": 180000,
                        "master_metadata_track_name": t["track"],
                        "master_metadata_album_artist_name": t["artist"],
                        "master_metadata_album_album_name": t.get("album") or "",
                        "spotify_track_uri": t.get("uri") or "",
                        "reason_end": "trackdone",
                        "skipped": False,
                    })
                    lib_pl.append({"artist": t["artist"], "track": t["track"], "uri": t.get("uri") or ""})
            if lib_pl:
                playlists_out.append({"name": "Spotify Saved Tracks", "tracks": lib_pl[:120]})

        # Format 3B: Quick Account Data Playlist1.json
        if isinstance(obj.get("playlists"), list):
            for pl in obj["playlists"]:
                if not isinstance(pl, dict):
                    continue
                pl_tracks = []
                for it in pl.get("items") or []:
                    tr = (it or {}).get("track") or {}
                    if tr.get("artistName") and tr.get("trackName"):
                        pl_tracks.append({
                            "artist": tr["artistName"],
                            "track": tr["trackName"],
                            "uri": tr.get("trackUri") or "",
                        })
                if pl_tracks:
                    playlists_out.append({"name": pl.get("name") or "Spotify Playlist", "tracks": pl_tracks})


def import_spotify_bytes(filename: str, raw_bytes: bytes, data_dir: str) -> dict:
    stream_rows = []
    playlists = []

    try:
        if raw_bytes[:4] == b"PK\x03\x04" or filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for member in zf.namelist():
                    low = member.lower()
                    if not low.endswith(".json") or "video" in low or "__macosx" in low:
                        continue
                    try:
                        blob = json.loads(zf.read(member).decode("utf-8", errors="replace"))
                        _convert_spotify_json_blob(blob, stream_rows, playlists)
                    except Exception:
                        continue
        else:
            blob = json.loads(raw_bytes.decode("utf-8", errors="replace"))
            _convert_spotify_json_blob(blob, stream_rows, playlists)
    except Exception as exc:
        return {"ok": False, "error": f"Could not parse Spotify file: {exc}"}

    if not stream_rows and not playlists:
        return {
            "ok": False,
            "error": "No Spotify music streams, saved tracks, or playlists were found in that file.",
        }

    sp_dir = os.path.join(data_dir, "spotify")
    os.makedirs(sp_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")

    if stream_rows:
        out_path = os.path.join(sp_dir, f"Streaming_History_Audio_import_{stamp}.json")
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(stream_rows, fh, ensure_ascii=False)

    if playlists:
        pub_path = os.path.join(sp_dir, "public_playlists.json")
        existing = []
        if os.path.exists(pub_path):
            try:
                with open(pub_path, "r", encoding="utf-8") as fh:
                    existing = json.load(fh)
            except Exception:
                existing = []
        # A newer copy of a playlist replaces the older one; playlists added by link keep their own ID
        names = {p["name"] for p in playlists}
        existing = [p for p in existing if p.get("playlist_id") or p.get("name") not in names]
        existing.extend(playlists)
        with open(pub_path, "w", encoding="utf-8") as fh:
            json.dump(existing, fh, ensure_ascii=False)

    return {
        "ok": True,
        "streams_imported": len(stream_rows),
        "playlists_imported": len(playlists),
    }


def import_spotify_playlist_url(playlist_url: str, data_dir: str) -> dict:
    res = fetch_public_spotify_playlist(playlist_url)
    if not res.get("ok"):
        return res

    sp_dir = os.path.join(data_dir, "spotify")
    os.makedirs(sp_dir, exist_ok=True)
    pub_path = os.path.join(sp_dir, "public_playlists.json")
    existing = []
    if os.path.exists(pub_path):
        try:
            with open(pub_path, "r", encoding="utf-8") as fh:
                existing = json.load(fh)
        except Exception:
            existing = []

    existing = [p for p in existing if p.get("playlist_id") != res["playlist_id"]]
    existing.append({
        "playlist_id": res["playlist_id"],
        "name": res["playlist_name"],
        "tracks": res["tracks"],
    })
    with open(pub_path, "w", encoding="utf-8") as fh:
        json.dump(existing, fh, ensure_ascii=False, indent=2)

    return {
        "ok": True,
        "playlist_name": res["playlist_name"],
        "tracks_imported": len(res["tracks"]),
    }


# ----------------------------------------------------------------------
# 4. YOUTUBE / YOUTUBE MUSIC GOOGLE TAKEOUT IMPORTER (.zip, .html, .json, .csv)
# ----------------------------------------------------------------------
def import_youtube_bytes(filename: str, raw_bytes: bytes, data_dir: str) -> dict:
    yt_hist_dir = os.path.join(data_dir, "youtube", "history")
    yt_pl_dir = os.path.join(data_dir, "youtube", "playlists")
    os.makedirs(yt_hist_dir, exist_ok=True)
    os.makedirs(yt_pl_dir, exist_ok=True)

    saved_hist = 0
    saved_csvs = 0

    def _handle_single(name: str, content: bytes):
        nonlocal saved_hist, saved_csvs
        base = os.path.basename(name)
        low = base.lower()
        if "watch-history" in low and low.endswith(".html"):
            with open(os.path.join(yt_hist_dir, "watch-history.html"), "wb") as fh:
                fh.write(content)
            saved_hist += 1
        elif "watch-history" in low and low.endswith(".json"):
            with open(os.path.join(yt_hist_dir, "watch-history.json"), "wb") as fh:
                fh.write(content)
            saved_hist += 1
        elif low.endswith(".csv") and parse_playlist_csv(content.decode("utf-8", errors="replace")):
            safe_csv = "".join(c if c.isalnum() or c in " -_." else "_" for c in base)
            with open(os.path.join(yt_pl_dir, safe_csv), "wb") as fh:
                fh.write(content)
            saved_csvs += 1

    try:
        if raw_bytes[:4] == b"PK\x03\x04" or filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for member in zf.namelist():
                    if "__macosx" in member.lower() or member.endswith("/"):
                        continue
                    low = member.lower()
                    if ("watch-history" in low and (low.endswith(".html") or low.endswith(".json"))) or low.endswith(".csv"):
                        _handle_single(member, zf.read(member))
        else:
            _handle_single(filename, raw_bytes)
    except Exception as exc:
        return {"ok": False, "error": f"Could not parse YouTube Takeout file: {exc}"}

    if saved_hist == 0 and saved_csvs == 0:
        return {
            "ok": False,
            "error": "No watch-history.html/.json or YouTube playlist .csv files were found in that upload.",
        }

    return {
        "ok": True,
        "watch_history_files": saved_hist,
        "playlist_csvs": saved_csvs,
    }
