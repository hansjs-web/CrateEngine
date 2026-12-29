#!/usr/bin/env python3
import csv
import errno
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from collections import OrderedDict
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from engine.analytics import (
    build_analytics_payload,
    build_beta_feedback_markdown,
    ensure_analytics_schema,
    invalidate_temporal_cache,
    log_recommendation_run,
    log_ui_event,
)
from engine.audio_dna import (
    analyze_and_cache_tracks,
    compute_user_sonic_profile,
    ensure_audio_schema,
)
from engine.clusters import (
    assign_sonic_lanes,
    ensure_lanes_schema,
    get_sonic_lanes,
    infer_external_artist_lane,
    rename_sonic_lane,
)
from engine.db import connect
from engine.ingest import build_taste_database, ensure_core_schema
from engine.normalize import normalize_artist_key
from engine.onboarding import (
    get_onboarding_status,
    import_apple_music_xml_bytes,
    import_local_macos_apple_music,
    import_spotify_bytes,
    import_spotify_playlist_url,
    import_youtube_bytes,
    save_manual_seeds,
)
from engine.providers import (
    catalog_search_artists,
    make_spotify_search_url,
    make_ytm_search_url,
    refresh_single_preview,
    resolve_youtube_embed,
)
from engine.qr_svg import make_qr_svg
from engine.recommender import (
    ensure_feedback_columns,
    fan_tier_badge,
    generate_recommendations,
    swap_artist_track,
)
from engine.wifi_access import WifiAccess
from engine.youtube_playlists import resolve_video_titles

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "taste.db")
STATIC_DIR = os.path.join(BASE_DIR, "static")


def get_db():
    ensure_core_schema(DB_PATH)
    conn = connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    ensure_lanes_schema(conn)
    ensure_feedback_columns(conn)
    ensure_analytics_schema(conn)
    ensure_audio_schema(conn)
    return conn


def _rebuild_all() -> dict:
    resolve_video_titles(DATA_DIR)
    stats = build_taste_database(DATA_DIR, DB_PATH)
    lanes_counts = assign_sonic_lanes(DB_PATH)
    invalidate_temporal_cache(DB_PATH)
    stats["lanes"] = lanes_counts
    return stats


def get_profile_payload() -> dict:
    conn = get_db()
    totals = conn.execute(
        """
        SELECT
            COUNT(*) AS total_artists,
            SUM(CASE WHEN is_rejected = 0 THEN 1 ELSE 0 END) AS active_artists,
            SUM(sp_plays) AS sp_plays,
            SUM(sp_ms_played) AS sp_ms,
            SUM(am_plays) AS am_plays,
            SUM(yt_plays) AS yt_plays,
            SUM(yt_playlist_hits) AS yt_pl_hits,
            SUM(CASE WHEN is_rejected = 1 THEN 1 ELSE 0 END) AS rejected_count
        FROM artists
        """
    ).fetchone()
    track_cnt = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
    cached_ext_artists = conn.execute("SELECT COUNT(*) FROM external_artists").fetchone()[0]
    analyzed_audio_cnt = conn.execute("SELECT COUNT(*) FROM audio_features").fetchone()[0]

    lanes_list = get_sonic_lanes(DB_PATH)
    lanes_out = []
    for lane in lanes_list:
        lid = lane["id"]
        cnt = conn.execute(
            "SELECT COUNT(*) FROM artists WHERE cluster_id = ? AND is_rejected = 0",
            (lid,),
        ).fetchone()[0]
        top_artists = conn.execute(
            """
            SELECT artist_key, display_name, round(affinity_score, 1) AS affinity,
                   sp_plays, am_plays, yt_plays, platforms_count
            FROM artists
            WHERE cluster_id = ? AND is_rejected = 0
            ORDER BY affinity_score DESC
            LIMIT 12
            """,
            (lid,),
        ).fetchall()
        lanes_out.append({
            "id": lid,
            "name": lane["name"],
            "subtitle": lane["subtitle"],
            "color": lane["color"],
            "artist_count": cnt,
            "top_artists": [dict(r) for r in top_artists],
        })

    momentum_artists = conn.execute(
        """
        SELECT artist_key, display_name, cluster_id, round(recent_momentum, 1) AS momentum,
               sp_recent_plays, am_recent_plays, yt_recent_plays
        FROM artists
        WHERE is_rejected = 0 AND recent_momentum > 0
        ORDER BY recent_momentum DESC
        LIMIT 18
        """
    ).fetchall()

    rejected_artists = conn.execute(
        """
        SELECT artist_key, display_name, sp_plays, sp_skips, am_skips
        FROM artists
        WHERE is_rejected = 1
        ORDER BY (sp_skips + am_skips) DESC
        LIMIT 20
        """
    ).fetchall()

    liked_bands_cnt = conn.execute("SELECT COUNT(DISTINCT artist_key) FROM feedback WHERE vote >= 1").fetchone()[0]
    crate_cnt = conn.execute("SELECT COUNT(*) FROM feedback WHERE vote >= 1").fetchone()[0]
    conn.close()

    sonic_dna = compute_user_sonic_profile(DB_PATH)
    active_cnt = totals["active_artists"] or 0

    return {
        "needs_onboarding": active_cnt == 0,
        "is_macos": sys.platform == "darwin",
        "summary": {
            "total_artists": active_cnt,
            "total_tracks": track_cnt or 0,
            "spotify_plays": totals["sp_plays"] or 0,
            "spotify_hours": round((totals["sp_ms"] or 0) / 3_600_000.0, 1),
            "apple_plays": totals["am_plays"] or 0,
            "youtube_plays": (totals["yt_plays"] or 0) + (totals["yt_pl_hits"] or 0),
            "rejected_artists": totals["rejected_count"] or 0,
            "cached_discovery_artists": cached_ext_artists,
            "analyzed_audio_tracks": analyzed_audio_cnt,
            "liked_bands_count": liked_bands_cnt,
            "crate_count": crate_cnt,
        },
        "sonic_dna": {
            "averages": sonic_dna.get("averages", {}),
            "baseline_analyzed": sonic_dna.get("baseline_analyzed", 0),
            "liked_analyzed": sonic_dna.get("liked_analyzed", 0),
            "disliked_analyzed": sonic_dna.get("disliked_analyzed", 0),
        },
        "lanes": lanes_out,
        "momentum_artists": [dict(r) for r in momentum_artists],
        "rejected_artists": [dict(r) for r in rejected_artists],
    }


def get_crate_payload() -> dict:
    conn = get_db()
    saved_rows = conn.execute(
        """
        SELECT f.*,
               ea.nb_fan, ea.picture_url AS artist_pic, ea.itunes_genre, ea.apple_artist_url,
               af.vocal_label, af.vocal_clean_score, af.melody_label, af.melodic_score, af.tempo_bpm
        FROM feedback f
        LEFT JOIN external_artists ea ON ea.artist_key = f.artist_key
        LEFT JOIN audio_features af ON af.track_id = f.entity_key
        WHERE f.vote >= 1
        ORDER BY f.created_at DESC
        """
    ).fetchall()

    saved = [dict(r) for r in saved_rows]
    bands_map = OrderedDict()
    for row in saved:
        ak = row["artist_key"]
        artist_name = row["artist_name"] or ak.title()
        row["spotify_url"] = make_spotify_search_url(artist_name, row.get("track_name") or "")
        if ak not in bands_map:
            apple_band_url = row.get("apple_artist_url") or row.get("apple_url") or (
                f"music://music.apple.com/us/search?term={urllib.parse.quote(artist_name)}"
            )
            fbadge = row.get("fan_badge") or (fan_tier_badge(row["nb_fan"]) if row.get("nb_fan") else "Liked Discovery")
            bands_map[ak] = {
                "artist_key": ak,
                "artist_name": artist_name,
                "artwork_url": row.get("artwork_url") or row.get("artist_pic") or "",
                "genre": row.get("itunes_genre") or "",
                "fan_badge": fbadge,
                "why_text": row.get("why_text") or "",
                "lane_id": row.get("lane_id") or "",
                "apple_artist_url": apple_band_url,
                "spotify_artist_url": make_spotify_search_url(artist_name),
                "ytm_artist_url": make_ytm_search_url(artist_name),
                "max_vote": row["vote"],
                "latest_at": row["created_at"],
                "vocal_label": row.get("vocal_label") or "",
                "melody_label": row.get("melody_label") or "",
                "tempo_bpm": row.get("tempo_bpm") or 0,
                "tracks": [],
            }
        b = bands_map[ak]
        if row["vote"] > b["max_vote"]:
            b["max_vote"] = row["vote"]
        if not b["artwork_url"] and row.get("artwork_url"):
            b["artwork_url"] = row["artwork_url"]
        if not b["why_text"] and row.get("why_text"):
            b["why_text"] = row["why_text"]
        if not b["vocal_label"] and row.get("vocal_label"):
            b["vocal_label"] = row["vocal_label"]
            b["melody_label"] = row.get("melody_label") or ""
            b["tempo_bpm"] = row.get("tempo_bpm") or 0
        b["tracks"].append(row)

    negative = [
        dict(r)
        for r in conn.execute("SELECT * FROM feedback WHERE vote <= 0 ORDER BY created_at DESC LIMIT 50").fetchall()
    ]
    conn.close()

    return {
        "bands": list(bands_map.values()),
        "saved": saved,
        "negative": negative,
        "liked_bands_count": len(bands_map),
        "crate_count": len(saved),
    }


def create_local_apple_music_playlist(playlist_name: str, tracks: list[dict]) -> dict:
    exports_dir = os.path.join(BASE_DIR, "exports")
    os.makedirs(exports_dir, exist_ok=True)
    safe_name = "".join(c if c.isalnum() or c in " -_" else "_" for c in playlist_name).strip() or "Discovery_Crate"
    csv_path = os.path.join(exports_dir, f"{safe_name}.csv")

    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Title", "Artist", "Album", "Apple Music URL", "Spotify URL", "YouTube Music URL"])
        for t in tracks:
            writer.writerow([
                t.get("track_name", ""),
                t.get("artist_name", ""),
                t.get("album_name", ""),
                (t.get("apple_url", "") or "").replace("music://", "https://"),
                t.get("spotify_url") or make_spotify_search_url(t.get("artist_name", ""), t.get("track_name", "")),
                t.get("ytm_url", ""),
            ])

    added_local = 0
    if sys.platform == "darwin":
        try:
            jxa = f"""
            const Music = Application('Music');
            const plName = {json.dumps(playlist_name)};
            let pl;
            const existing = Music.userPlaylists.whose({{name: plName}})();
            if (existing.length > 0) {{
                pl = existing[0];
            }} else {{
                pl = Music.make({{new: 'userPlaylist', withProperties: {{name: plName}}}});
            }}
            const targets = {json.dumps([{"a": t.get("artist_name", ""), "t": t.get("track_name", "")} for t in tracks])};
            let added = 0;
            for (const item of targets) {{
                const matches = Music.tracks.whose({{name: item.t, artist: item.a}})();
                if (matches.length > 0) {{
                    Music.duplicate(matches[0], {{to: pl}});
                    added++;
                }}
            }}
            JSON.stringify({{added: added, playlist: plName}});
            """
            res = subprocess.run(
                ["osascript", "-l", "JavaScript", "-e", jxa],
                capture_output=True,
                text=True,
                timeout=12,
            )
            if res.returncode == 0 and res.stdout.strip():
                parsed = json.loads(res.stdout.strip())
                added_local = parsed.get("added", 0)
        except Exception:
            pass

    return {
        "ok": True,
        "csv_path": csv_path,
        "added_to_music_app": added_local,
        "total_tracks": len(tracks),
    }


def get_network_info_payload(port: int, code: str) -> dict:
    """Addresses that open CrateEngine from another device. Each one carries the access code."""
    local_name = ""
    if sys.platform == "darwin":
        try:
            res = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip():
                local_name = res.stdout.strip()
        except Exception:
            pass
    if not local_name:
        local_name = socket.gethostname().split(".")[0]

    bonjour_url = f"http://{local_name}.local:{port}/?code={code}"

    lan_ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 80))
        primary_ip = s.getsockname()[0]
        s.close()
        if primary_ip and not primary_ip.startswith("127."):
            lan_ips.append(primary_ip)
    except Exception:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in lan_ips:
                lan_ips.append(ip)
    except Exception:
        pass

    if sys.platform == "darwin":
        try:
            res_if = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=2)
            if res_if.returncode == 0:
                for ip in re.findall(r"\binet\s+((?:192\.168|10|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+)\b", res_if.stdout):
                    if ip not in lan_ips:
                        lan_ips.append(ip)
        except Exception:
            pass

    ip_urls = [f"http://{ip}:{port}/?code={code}" for ip in lan_ips]
    recommended_url = ip_urls[0] if ip_urls else bonjour_url

    return {
        "enabled": True,
        "port": port,
        "hostname": local_name,
        "bonjour_url": bonjour_url,
        "ip_urls": ip_urls,
        "recommended_url": recommended_url,
        "qr_svg": make_qr_svg(recommended_url, box_px=184),
    }


class BadRequest(Exception):
    pass


class DiscoveryRequestHandler(SimpleHTTPRequestHandler):
    """Serves the app to this computer only."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def log_message(self, fmt, *args):
        line = re.sub(r"code=[^&\s\"]*", "code=***", fmt % args)
        sys.stderr.write(f"[CrateEngine] {self.address_string()} - {line}\n")

    def refusal(self) -> tuple[int, str] | None:
        """(status, message) when this request must not be served."""
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return 403, "Open CrateEngine at its own address on this computer."
        return self._cross_site_refusal()

    def _cross_site_refusal(self) -> tuple[int, str] | None:
        """Other websites open in the same browser must not be able to act on the user's library."""
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.headers.get('Host')}":
            return 403, "Requests from other websites are not allowed."
        if self.path.startswith("/api/") and self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site"):
            return 403, "Requests from other websites are not allowed."
        return None

    def _guarded(self, handle):
        try:
            refused = self.refusal()
            if refused:
                return self._send_json({"ok": False, "error": refused[1]}, refused[0])
            return handle()
        except (BrokenPipeError, ConnectionResetError):
            return None  # the browser went away
        except BadRequest as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 400)
        except Exception:
            traceback.print_exc()
            return self._send_json({"ok": False, "error": "CrateEngine hit an unexpected error. Details are in its window."}, 500)

    def do_GET(self):
        return self._guarded(self._handle_get)

    def do_POST(self):
        return self._guarded(self._handle_post)

    def do_HEAD(self):
        return self._guarded(super().do_HEAD)

    def _int_param(self, qs: dict, name: str, default: int) -> int:
        raw = qs.get(name, [str(default)])[0]
        try:
            return int(raw)
        except ValueError:
            raise BadRequest(f"'{name}' must be a whole number.") from None

    def _send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_raw_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _read_json_body(self) -> dict:
        raw = self._read_raw_body()
        if not raw:
            return {}
        try:
            body = json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            raise BadRequest("The request wasn't valid JSON.") from None
        if not isinstance(body, dict):
            raise BadRequest("The request wasn't in the expected form.")
        return body

    def _wifi_info(self) -> dict:
        return WIFI.info()

    def _handle_get(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/profile":
            return self._send_json(get_profile_payload())

        if path == "/api/onboarding/status":
            return self._send_json(get_onboarding_status(DATA_DIR, DB_PATH))

        if path == "/api/catalog/artists":
            q = (qs.get("q", [""])[0]).strip()
            return self._send_json({"results": catalog_search_artists(q, limit=10)})

        if path == "/api/network_info":
            return self._send_json(self._wifi_info())

        if path == "/api/analytics":
            return self._send_json(build_analytics_payload(DATA_DIR, DB_PATH))

        if path == "/api/export/beta_feedback":
            md_text = build_beta_feedback_markdown(DATA_DIR, DB_PATH).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="CrateEngine_Beta_Feedback.md"')
            self.send_header("Content-Length", str(len(md_text)))
            self.end_headers()
            self.wfile.write(md_text)
            return

        if path == "/api/recommend":
            t0 = time.time()
            mode = (qs.get("mode", ["taste_and_discovery"])[0]).strip()
            lane = (qs.get("lane", ["all"])[0]).strip()
            raw_seeds = (qs.get("seeds", [""])[0]).strip()
            seeds = [s.strip() for s in raw_seeds.split(",") if s.strip()] if raw_seeds else None
            obscurity = self._int_param(qs, "obscurity", 55)
            momentum = self._int_param(qs, "momentum", 55)
            era = (qs.get("era", ["any"])[0]).strip()
            vocal = (qs.get("vocal", ["any"])[0]).strip()
            limit = min(40, max(6, self._int_param(qs, "limit", 24)))
            refresh_str = qs.get("refresh", [""])[0]
            refresh_tok = int(refresh_str) if refresh_str.isdigit() else None

            result = generate_recommendations(
                DB_PATH,
                mode=mode,
                lane=lane,
                custom_seeds=seeds,
                obscurity=obscurity,
                momentum_weight=momentum,
                era=era,
                vocal_pref=vocal,
                limit=limit,
                refresh_token=refresh_tok,
            )
            latency_ms = int(round((time.time() - t0) * 1000))
            if result.get("items"):
                log_recommendation_run(
                    DB_PATH,
                    mode=mode,
                    lane=lane,
                    obscurity=obscurity,
                    vocal_pref=vocal,
                    items=result.get("items") or [],
                    latency_ms=latency_ms,
                )
            return self._send_json(result)

        if path == "/api/artists/search":
            q = (qs.get("q", [""])[0]).strip()
            if not q:
                return self._send_json({"results": []})
            conn = get_db()
            q_key = normalize_artist_key(q)
            rows = conn.execute(
                """
                SELECT artist_key, display_name, cluster_id, round(affinity_score, 1) AS affinity,
                       (sp_plays + am_plays + yt_plays) AS plays
                FROM artists
                WHERE is_rejected = 0
                  AND (artist_key LIKE ? OR lower(display_name) LIKE ?)
                ORDER BY (artist_key = ?) DESC, affinity_score DESC
                LIMIT 8
                """,
                (f"%{q_key}%", f"%{q.lower()}%", q_key),
            ).fetchall()
            conn.close()
            local_res = [dict(r) for r in rows]
            if len(local_res) < 5:
                seen_k = {r["artist_key"] for r in local_res}
                for ext in catalog_search_artists(q, limit=6):
                    if ext["artist_key"] not in seen_k:
                        local_res.append({**ext, "plays": 0, "external": True})
            return self._send_json({"results": local_res[:10]})

        if path == "/api/yt_resolve":
            artist = (qs.get("artist", [""])[0]).strip()
            track = (qs.get("track", [""])[0]).strip()
            info = resolve_youtube_embed(DB_PATH, artist, track) if (artist and track) else {"video_id": ""}
            return self._send_json(info)

        if path == "/api/preview":
            artist = (qs.get("artist", [""])[0]).strip()
            track = (qs.get("track", [""])[0]).strip()
            info = refresh_single_preview(artist, track) if (artist and track) else {}
            return self._send_json(info)

        if path == "/api/crate":
            return self._send_json(get_crate_payload())

        return super().do_GET()

    def _handle_post(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/wifi_access":
            body = self._read_json_body()
            try:
                WIFI.switch(enabled=body.get("enabled") is True, new_code=body.get("new_code") is True)
            except OSError as exc:
                return self._send_json({"ok": False, "error": f"Could not turn on iPad access: {exc}"}, 500)
            return self._send_json(self._wifi_info())

        # -------------------- ONBOARDING & IMPORTERS --------------------
        if path == "/api/onboarding/manual_seeds":
            body = self._read_json_body()
            saved = save_manual_seeds(
                DATA_DIR,
                favorites=body.get("favorites") or [],
                disliked=body.get("disliked") or [],
            )
            stats = _rebuild_all() if body.get("rebuild", True) else {}
            return self._send_json({"ok": True, "manual_seeds": saved, "stats": stats})

        if path == "/api/onboarding/apple_local":
            res = import_local_macos_apple_music(DATA_DIR)
            if not res.get("ok"):
                return self._send_json(res, 400)
            stats = _rebuild_all()
            return self._send_json({**res, "stats": stats})

        if path == "/api/onboarding/spotify_playlist":
            body = self._read_json_body()
            res = import_spotify_playlist_url(body.get("url") or "", DATA_DIR)
            if not res.get("ok"):
                return self._send_json(res, 400)
            stats = _rebuild_all()
            return self._send_json({**res, "stats": stats})

        if path == "/api/onboarding/upload":
            source = (qs.get("source", [""])[0]).strip()
            filename = (qs.get("filename", ["upload"])[0]).strip()
            raw_bytes = self._read_raw_body()
            if not raw_bytes:
                return self._send_json({"ok": False, "error": "Uploaded file was empty."}, 400)

            if source == "apple_xml":
                res = import_apple_music_xml_bytes(raw_bytes, DATA_DIR)
            elif source == "spotify":
                res = import_spotify_bytes(filename, raw_bytes, DATA_DIR)
            elif source == "youtube":
                res = import_youtube_bytes(filename, raw_bytes, DATA_DIR)
            else:
                return self._send_json({"ok": False, "error": f"Unknown source '{source}'"}, 400)

            if not res.get("ok"):
                return self._send_json(res, 400)
            stats = _rebuild_all()
            return self._send_json({**res, "stats": stats})

        if path == "/api/lanes/rename":
            body = self._read_json_body()
            ok = rename_sonic_lane(DB_PATH, body.get("lane_id") or "", body.get("name") or "")
            return self._send_json({"ok": ok})

        # -------------------- CORE STUDIO ACTIONS --------------------
        if path == "/api/ui_event":
            body = self._read_json_body()
            log_ui_event(
                DB_PATH,
                category=body.get("category", "ui"),
                action=body.get("action", ""),
                source=body.get("source", "ui"),
                detail=body.get("detail", ""),
            )
            return self._send_json({"ok": True})

        if path == "/api/swap_track":
            body = self._read_json_body()
            log_ui_event(
                DB_PATH,
                category="triage",
                action="swap_song",
                source=body.get("_ui_source", "card"),
                detail=body.get("artist_key", ""),
            )
            replacement = swap_artist_track(DB_PATH, body)
            return self._send_json({"ok": True, "replacement": replacement})

        if path == "/api/feedback":
            body = self._read_json_body()
            entity_type = body.get("entity_type", "track")
            entity_key = body.get("entity_key", "")
            artist_name = body.get("artist_name", "")
            artist_key = body.get("artist_key") or normalize_artist_key(artist_name)
            vote = body.get("vote")
            if not entity_key and vote != "delete_band":
                return self._send_json({"ok": False, "error": "missing entity_key"}, 400)

            conn = get_db()
            if vote == "delete_band" and artist_key:
                conn.execute("DELETE FROM feedback WHERE artist_key = ? AND vote >= 1", (artist_key,))
            elif vote is None or vote == "delete":
                conn.execute(
                    "DELETE FROM feedback WHERE entity_type = ? AND entity_key = ?",
                    (entity_type, entity_key),
                )
            else:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                preview_url = body.get("preview_url", "")
                raw_lane = body.get("lane_id", "")
                true_lane = infer_external_artist_lane(conn, artist_key, fallback_lane=raw_lane or "all")
                dislike_reason = (body.get("dislike_reason") or "").strip()
                raw_like_reasons = body.get("like_reasons") or ""
                if isinstance(raw_like_reasons, list):
                    like_reasons = ",".join(str(x).strip() for x in raw_like_reasons if str(x).strip())
                else:
                    like_reasons = str(raw_like_reasons).strip()

                is_familiar = int(body.get("is_familiar") or 0)
                if not is_familiar and artist_key:
                    fam_chk = conn.execute(
                        "SELECT 1 FROM artists WHERE artist_key = ? AND is_rejected = 0",
                        (artist_key,),
                    ).fetchone()
                    if fam_chk:
                        is_familiar = 1

                listened_sec = round(float(body.get("listened_sec") or 0.0), 2)
                track_duration_sec = int(body.get("track_duration_sec") or 0)
                listen_pct = round(float(body.get("listen_pct") or 0.0), 1)
                if track_duration_sec > 0 and listen_pct <= 0.0 and listened_sec > 0.0:
                    listen_pct = round(min(100.0, 100.0 * listened_sec / track_duration_sec), 1)
                playback_source = (body.get("playback_source") or "").strip()
                playback_mode = (body.get("playback_mode") or "").strip()
                used_vocal_jump = int(body.get("used_vocal_jump") or 0)

                conn.execute(
                    """
                    INSERT OR REPLACE INTO feedback (
                        entity_type, entity_key, artist_key, artist_name, track_name,
                        album_name, preview_url, artwork_url, apple_url, ytm_url,
                        vote, created_at, lane_id, why_text, fan_badge,
                        match_pct, convergence_count, mode, dislike_reason,
                        like_reasons, is_familiar, listened_sec, track_duration_sec,
                        listen_pct, playback_source, playback_mode, used_vocal_jump
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        entity_type,
                        entity_key,
                        artist_key,
                        artist_name,
                        body.get("track_name", ""),
                        body.get("album_name", ""),
                        preview_url,
                        body.get("artwork_url", ""),
                        body.get("apple_url", ""),
                        body.get("ytm_url", ""),
                        int(vote),
                        ts,
                        true_lane,
                        body.get("why_text", ""),
                        body.get("fan_badge", ""),
                        int(body.get("match_pct") or 0),
                        int(body.get("convergence_count") or 0),
                        body.get("mode", ""),
                        dislike_reason,
                        like_reasons,
                        is_familiar,
                        listened_sec,
                        track_duration_sec,
                        listen_pct,
                        playback_source,
                        playback_mode,
                        used_vocal_jump,
                    ),
                )
                int_vote = int(vote)
                act_map = {1: "like_track", 2: "star_crate", 0: "swap_song", -1: "pass_track", -2: "block_artist"}
                if int_vote in act_map:
                    detail_str = f"{artist_key}:{dislike_reason}" if dislike_reason else artist_key
                    conn.execute(
                        "INSERT INTO ui_events (created_at, category, action, source, detail) VALUES (?,?,?,?,?)",
                        (ts, "triage", act_map[int_vote], body.get("_ui_source", "card"), detail_str),
                    )
                conn.commit()
                if entity_type == "track" and preview_url:
                    conn.close()
                    analyze_and_cache_tracks(
                        DB_PATH,
                        [(entity_key, preview_url, artist_name, body.get("track_name", ""))],
                        max_workers=1,
                    )
                    conn = get_db()

            conn.commit()
            liked_bands_cnt = conn.execute("SELECT COUNT(DISTINCT artist_key) FROM feedback WHERE vote >= 1").fetchone()[0]
            crate_cnt = conn.execute("SELECT COUNT(*) FROM feedback WHERE vote >= 1").fetchone()[0]
            conn.close()
            return self._send_json({
                "ok": True,
                "liked_bands_count": liked_bands_cnt,
                "crate_count": crate_cnt,
            })

        if path == "/api/export/apple_music":
            body = self._read_json_body()
            pl_name = body.get("playlist_name") or f"CrateEngine Crate ({datetime.now().strftime('%Y-%m-%d')})"
            tracks = body.get("tracks") or []
            res = create_local_apple_music_playlist(pl_name, tracks)
            return self._send_json(res)

        if path == "/api/rebuild":
            stats = _rebuild_all()
            return self._send_json({"ok": True, "stats": stats})

        return self._send_json({"error": "Not found"}, 404)


WIFI_COOKIE = "crate_access"
PAIRING_HELP_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Pair this device</title></head>
<body style="font-family:system-ui;background:#0b0d12;color:#e2e8f0;padding:12vh 24px;text-align:center">
<h1>Pair this device</h1><p>On the computer running CrateEngine, click <b>iPad / Wi-Fi</b> and scan the QR code.</p>
</body></html>"""


class WifiRequestHandler(DiscoveryRequestHandler):
    """Serves the app to other devices, but only ones that present the access code."""

    _just_paired = False

    def refusal(self) -> tuple[int, str] | None:
        access = self.server.gateway.access
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if self.path == "/apple-touch-icon.png":
            return None  # iOS fetches the Home Screen icon without the device's cookie
        if access.matches(query.get("code", [""])[0]):
            self._just_paired = True
        elif not access.matches(self._cookie_code()):
            return 401, "This device isn't paired. Scan the QR code on the computer again."
        if self.path.startswith("/api/wifi_access"):
            return 403, "iPad access can only be changed on the computer."
        return self._cross_site_refusal()

    def _cookie_code(self) -> str:
        try:
            morsel = SimpleCookie(self.headers.get("Cookie") or "").get(WIFI_COOKIE)
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    def _guarded(self, handle):
        if self.command == "GET" and not self.path.startswith("/api/") and self.refusal():
            return self._send_pairing_help()
        return super()._guarded(handle)

    def _send_pairing_help(self):
        body = PAIRING_HELP_HTML.encode("utf-8")
        self.send_response(401)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        if self._just_paired:
            self.send_header(
                "Set-Cookie",
                f"{WIFI_COOKIE}={self.server.gateway.access.code}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict",
            )
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def _wifi_info(self) -> dict:
        return {"enabled": True, "paired_device": True}


class WifiGateway:
    """The second, separate door for iPads and phones. It doesn't exist until the user switches it on."""

    def __init__(self, port: int, bind_host: str = "0.0.0.0"):
        self.port = port
        self.bind_host = bind_host
        self._server = None
        self._access = None
        self._lock = threading.Lock()

    @property
    def access(self) -> WifiAccess:
        if self._access is None:
            os.makedirs(DATA_DIR, exist_ok=True)
            self._access = WifiAccess(os.path.join(DATA_DIR, "wifi_access.json"))
        return self._access

    @property
    def port_in_use(self) -> int | None:
        return self._server.server_address[1] if self._server else None

    def info(self) -> dict:
        port = self.port_in_use
        return get_network_info_payload(port, self.access.code) if port else {"enabled": False}

    def switch(self, enabled: bool, new_code: bool = False):
        with self._lock:
            if new_code:
                self.access.new_code()
            if enabled:
                self._start()
            else:
                self._stop()
            self.access.enabled = enabled
            self.access.save()

    def start_if_enabled(self):
        with self._lock:
            if self.access.enabled and self.access.code:
                self._start()

    def stop(self):
        with self._lock:
            self._stop()

    def _start(self):
        if self._server:
            return
        server = ThreadingHTTPServer((self.bind_host, self.port), WifiRequestHandler)
        server.gateway = self
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server = server

    def _stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


PORT = int(os.environ.get("PORT", "8765"))
WIFI = WifiGateway(port=PORT + 1)


def make_local_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), DiscoveryRequestHandler, bind_and_activate=False)
    # On Windows this option would let two running copies silently share one address
    server.allow_reuse_address = os.name != "nt"
    try:
        server.server_bind()
        server.server_activate()
    except OSError:
        server.server_close()
        raise
    return server


def explain_address_in_use():
    print("\nCrateEngine is already running, so this copy didn't start.")
    print("  1. Find the other CrateEngine window, press Control + C in it, and close it.")
    print("  2. Start this copy again.")
    print(f"\nIf you can't find that window, restart your computer. (Another app could also be using port {PORT}.)\n")


def main():
    try:
        server = make_local_server(PORT)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        explain_address_in_use()
        sys.exit(1)
    ensure_core_schema(DB_PATH)
    local_url = f"http://127.0.0.1:{PORT}"
    try:
        WIFI.start_if_enabled()
    except OSError as exc:
        print(f"  ! iPad / Wi-Fi access could not start: {exc}")
    print("\n◉ CrateEngine — Personal Music Recommendation & Sonic DNA Studio")
    print(f"  • On this computer:    {local_url}")
    print(f"  • iPad / Home Wi-Fi:   {'on' if WIFI.port_in_use else 'off'} (change it with the iPad / Wi-Fi button in the app)")
    if "--no-open" not in sys.argv:
        webbrowser.open(local_url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down CrateEngine.")
        WIFI.stop()
        server.server_close()


if __name__ == "__main__":
    main()
