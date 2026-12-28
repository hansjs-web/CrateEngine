"""
Google Takeout playlist files list only video IDs. This module finds each video's title and channel
(from the imported watch history, else YouTube's public oEmbed lookup) and works out which are songs.
"""
import csv
import glob
import html as html_lib
import io
import json
import os
import re
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from .normalize import clean_artist_display, normalize_artist_key
from .providers import http_get_json_checked

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
HISTORY_LINK_RE = re.compile(
    r'<a href="https://(?:www|music)\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})[^"]*">(.*?)</a>'
    r'(?:<br>\s*<a href="[^"]*/(?:channel/|@)[^"]*">(.*?)</a>)?',
    re.DOTALL,
)
LOOKUP_TIME_BUDGET_SEC = 45


def parse_playlist_csv(text: str) -> list[dict]:
    """Rows of {artist, song, channel, title, video_id}, or [] when the file isn't a playlist."""
    table = [[c.strip() for c in row] for row in csv.reader(io.StringIO(text.lstrip("\ufeff"))) if any(c.strip() for c in row)]
    if not table:
        return []
    # Older exports put a few lines about the playlist above the real header row
    head_at = next((i for i, row in enumerate(table) if "video id" in [c.lower() for c in row]), 0)
    header = [c.lower() for c in table[head_at]]
    body = table[head_at + 1:]

    def find(*names):
        return next((header.index(n) for n in names if n in header), None)

    artist_col = find("artist", "artist name", "artist name 1", "artist names")
    song_col = find("song", "song title")
    channel_col = find("channel")
    title_col = find("raw video title")
    id_col = find("video id")
    if id_col is None and body and VIDEO_ID_RE.match(body[0][0]):
        id_col = 0  # header is in another language
    has_names = song_col is not None and artist_col is not None
    if not has_names and channel_col is None and (id_col != 0 or len(header) > 3):
        return []

    def cell(row, col):
        return row[col] if col is not None and col < len(row) else ""

    rows = []
    for row in body:
        vid = cell(row, id_col)
        rows.append({
            "artist": cell(row, artist_col),
            "song": cell(row, song_col),
            "channel": cell(row, channel_col),
            "title": cell(row, title_col),
            "video_id": vid if VIDEO_ID_RE.match(vid) else "",
        })
    return rows


def load_playlists(data_dir: str) -> list[list[dict]]:
    out = []
    for path in sorted(glob.glob(os.path.join(data_dir, "youtube", "playlists", "*.csv"))):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            out.append(parse_playlist_csv(fh.read()))
    return out


def _titles_path(data_dir: str) -> str:
    return os.path.join(data_dir, "youtube", "video_titles.json")


def load_video_titles(data_dir: str) -> dict[str, dict]:
    try:
        with open(_titles_path(data_dir), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _titles_from_watch_history(data_dir: str) -> dict[str, dict]:
    hist_dir = os.path.join(data_dir, "youtube", "history")
    out = {}
    try:
        with open(os.path.join(hist_dir, "watch-history.html"), "r", encoding="utf-8", errors="replace") as fh:
            for vid, title, channel in HISTORY_LINK_RE.findall(fh.read()):
                if channel and not title.startswith("http"):
                    out[vid] = {"title": html_lib.unescape(title), "channel": html_lib.unescape(channel)}
    except OSError:
        pass
    try:
        with open(os.path.join(hist_dir, "watch-history.json"), "r", encoding="utf-8", errors="replace") as fh:
            entries = json.load(fh)
    except (OSError, ValueError):
        entries = []
    for e in entries:
        subs = e.get("subtitles") if isinstance(e, dict) else None
        m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})", (e.get("titleUrl") or "")) if subs else None
        if m and isinstance(subs[0], dict):
            out[m.group(1)] = {
                "title": re.sub(r"^Watched\s+", "", (e.get("title") or "").strip()),
                "channel": subs[0].get("name") or "",
            }
    return out


def _look_up_title(video_id: str) -> dict | None:
    """Title and channel; {} when YouTube says the video is gone or private; None when the lookup itself failed."""
    watch = urllib.parse.quote(f"https://www.youtube.com/watch?v={video_id}", safe="")
    data, status = http_get_json_checked(f"https://www.youtube.com/oembed?url={watch}&format=json", timeout=5.0)
    if status == 200 and data.get("title"):
        return {"title": data["title"], "channel": data.get("author_name") or ""}
    return {} if status in (400, 401, 403, 404) else None


def resolve_video_titles(data_dir: str) -> None:
    """Fill the title cache for playlist videos that need it. Safe to repeat; unfinished lookups resume next time."""
    needed = {
        r["video_id"] for rows in load_playlists(data_dir) for r in rows
        if r["video_id"] and not (r["artist"] and r["song"]) and not r["channel"]
    }
    titles = load_video_titles(data_dir)
    missing = needed - titles.keys()
    if not missing:
        return
    history = _titles_from_watch_history(data_dir)
    titles.update({v: history[v] for v in missing & history.keys()})
    to_look_up = sorted(missing - history.keys())

    deadline = time.monotonic() + LOOKUP_TIME_BUDGET_SEC

    def work(vid):
        return vid, (_look_up_title(vid) if time.monotonic() < deadline else None)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for fut in as_completed([pool.submit(work, v) for v in to_look_up]):
            vid, info = fut.result()
            if info is not None:
                titles[vid] = info

    with open(_titles_path(data_dir), "w", encoding="utf-8") as fh:
        json.dump(titles, fh, ensure_ascii=False)


def song_from_video(title: str, channel: str, known_artists: set[str]) -> tuple[str, str]:
    """(artist, song), or ("", "") when nothing shows that the video is music."""
    if channel.endswith(" - Topic"):
        return clean_artist_display(channel), title.strip()
    if " - " in title:
        left, right = title.split(" - ", 1)
        key = normalize_artist_key(left)
        squashed = key.replace(" ", "")
        own_channel = len(squashed) >= 3 and squashed in normalize_artist_key(channel).replace(" ", "")
        if key and (key in known_artists or own_channel):
            return clean_artist_display(left), right.strip()
    return "", ""
