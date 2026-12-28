"""Importing twice must not count twice, and YouTube playlists must really import."""
import io
import json
import zipfile

import app
from engine.analytics import _compute_raw_temporal_history
from engine.ingest import build_taste_database
from engine.onboarding import import_spotify_bytes, import_youtube_bytes

from .helpers import CrateTestCase


def play(ts, ms=200000, **extra):
    return {"ts": ts, "ms_played": ms, "master_metadata_track_name": "Song", "platform": "ios",
            "master_metadata_album_artist_name": "Band", "reason_end": "trackdone", **extra}


TEN = [play(f"2025-03-{d:02d}T10:00:07Z") for d in range(1, 11)]


def zipped(**files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name.replace("__", "/") + ".json", json.dumps(content))
    return buf.getvalue()


class SpotifyTwice(CrateTestCase):
    def plays(self):
        build_taste_database(self.data_dir, self.db_path)
        return self.query("SELECT sp_plays FROM artists WHERE artist_key = 'band'")[0][0]

    def test_same_file_twice_counts_once(self):
        for _ in range(2):
            import_spotify_bytes("a.zip", zipped(x__Streaming_History_Audio_2025=TEN), self.data_dir)
        self.assertEqual(self.plays(), 10)

    def test_newer_export_adds_only_the_new_plays(self):
        import_spotify_bytes("a.json", json.dumps(TEN).encode(), self.data_dir)
        import_spotify_bytes("b.json", json.dumps(TEN + [play("2025-04-01T10:00:00Z")]).encode(), self.data_dir)
        self.assertEqual(self.plays(), 11)

    def test_quick_export_and_full_export_of_the_same_plays_count_once(self):
        quick = [{"endTime": r["ts"][:16].replace("T", " "), "artistName": "Band", "trackName": "Song", "msPlayed": 200000} for r in TEN]
        import_spotify_bytes("quick.json", json.dumps(quick).encode(), self.data_dir)
        import_spotify_bytes("full.json", json.dumps(TEN).encode(), self.data_dir)
        self.assertEqual(self.plays(), 10)

    def test_genuine_repeats_inside_one_export_are_kept(self):
        import_spotify_bytes("a.json", json.dumps([TEN[0], TEN[0]]).encode(), self.data_dir)
        self.assertEqual(self.plays(), 2)

    def test_saved_songs_and_playlists_imported_twice_count_once(self):
        export = zipped(YourLibrary={"tracks": [{"artist": "Band", "track": "Song", "uri": "u"}]},
                        Playlist1={"playlists": [{"name": "Mix", "items": [{"track": {"artistName": "Band", "trackName": "Song"}}]}]})
        import_spotify_bytes("a.zip", export, self.data_dir)
        once = self.plays()
        import_spotify_bytes("a.zip", export, self.data_dir)
        self.assertEqual(self.plays(), once)

    def test_analytics_timeline_does_not_double_either(self):
        for _ in range(2):
            import_spotify_bytes("a.json", json.dumps(TEN).encode(), self.data_dir)
        self.assertEqual(_compute_raw_temporal_history(self.data_dir)["timeline"][0]["spotify_plays"], 10)


TAKEOUT = b"Video ID,Playlist Video Creation Timestamp\nTopicVid001,2024-01-01T00:00:00+00:00\nVideoClip02,2024-01-01T00:00:00+00:00\nCookingVid3,2024-01-01T00:00:00+00:00\n"


def oembed(url):
    for vid, title, channel in (("TopicVid001", "Creep", "Radiohead - Topic"),
                                ("VideoClip02", "Metallica - One (Official Video)", "Metallica"),
                                ("CookingVid3", "Pasta - the easy way", "Chef Bob")):
        if vid in url:
            return {"title": title, "author_name": channel}
    return 404


class YouTubePlaylists(CrateTestCase):
    def upload(self, name, data):
        port = self.start_server()
        return self.request(port, "POST", f"/api/onboarding/upload?source=youtube&filename={name}", data)

    def test_real_takeout_playlist_adds_its_music_and_reports_honestly(self):
        self.use_web({"youtube.com/oembed": oembed})
        status, body, _ = self.upload("Mix-videos.csv", TAKEOUT)
        self.assertEqual(status, 200)
        names = {r[0] for r in self.query("SELECT track_name FROM tracks")}
        self.assertEqual(names, {"Creep", "One (Official Video)"})
        self.assertEqual(body["stats"]["youtube_playlist_videos"], 3)
        self.assertEqual(body["stats"]["youtube_playlist_rows"], 2)

    def test_titles_are_looked_up_once(self):
        web = self.use_web({"youtube.com/oembed": oembed})
        import_youtube_bytes("Mix-videos.csv", TAKEOUT, self.data_dir)
        app._rebuild_all()
        app._rebuild_all()
        self.assertEqual(web.count("oembed"), 3)

    def test_titles_already_in_watch_history_need_no_lookup(self):
        web = self.use_web({"youtube.com/oembed": oembed})
        import_youtube_bytes("watch-history.json", json.dumps([{
            "header": "YouTube Music", "title": "Watched Creep", "titleUrl": "https://music.youtube.com/watch?v=TopicVid001",
            "subtitles": [{"name": "Radiohead - Topic"}], "time": "2025-01-05T00:00:00Z"}]).encode(), self.data_dir)
        import_youtube_bytes("Mix-videos.csv", TAKEOUT, self.data_dir)
        app._rebuild_all()
        self.assertEqual(web.count("TopicVid001"), 0)
        self.assertEqual(self.query("SELECT yt_playlist_hits FROM artists WHERE artist_key='radiohead'"), [(1,)])

    def test_offline_lookup_is_retried_later(self):
        import_youtube_bytes("Mix-videos.csv", TAKEOUT, self.data_dir)
        app._rebuild_all()
        self.use_web({"youtube.com/oembed": oembed})
        app._rebuild_all()
        self.assertEqual(self.query("SELECT COUNT(*) FROM tracks")[0][0], 2)

    def test_headers_in_another_language_still_work(self):
        self.use_web({"youtube.com/oembed": oembed})
        import_youtube_bytes("Mix.csv", "影片 ID,時間\nTopicVid001,2024-01-01\n".encode(), self.data_dir)
        app._rebuild_all()
        self.assertEqual(self.query("SELECT track_name FROM tracks"), [("Creep",)])

    def test_music_library_file_uses_its_own_names(self):
        web = self.use_web({"youtube.com/oembed": oembed})
        import_youtube_bytes("music library songs.csv",
                             b"Video ID,Song Title,Album Title,Artist Name 1,Artist Name 2\nabcdefghijk,Creep,Pablo Honey,Radiohead,\n", self.data_dir)
        app._rebuild_all()
        self.assertEqual(self.query("SELECT artist_name, track_name FROM tracks"), [("Radiohead", "Creep")])
        self.assertEqual(web.count("oembed"), 0)

    def test_comments_file_is_not_mistaken_for_a_playlist(self):
        web = self.use_web({"youtube.com/oembed": oembed})
        import_youtube_bytes("comments.csv", b"Comment ID,Video ID,Comment Text\nxyz,TopicVid001,nice\n", self.data_dir)
        app._rebuild_all()
        self.assertEqual(web.count("oembed"), 0)
