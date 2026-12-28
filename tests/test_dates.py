"""'Recent' has to keep meaning recent after New Year."""
import json
from datetime import date
from unittest import mock

import engine.recency as recency
from engine.ingest import build_taste_database
from engine.onboarding import import_spotify_bytes, import_youtube_bytes
from engine.recommender import generate_recommendations

from .helpers import CrateTestCase


def play(day, track="Song"):
    return {"ts": f"{day}T10:00:00Z", "ms_played": 200000, "master_metadata_track_name": track,
            "master_metadata_album_artist_name": "Band", "reason_end": "trackdone", "platform": "ios"}


class Dates(CrateTestCase):
    def on(self, day):
        p = mock.patch.object(recency, "today", lambda: day)
        p.start()
        self.addCleanup(p.stop)

    def test_plays_in_2027_count_as_recent(self):
        self.on(date(2027, 2, 1))
        import_spotify_bytes("a.json", json.dumps([play(f"2027-01-{d:02d}") for d in range(1, 11)]).encode(), self.data_dir)
        import_youtube_bytes("watch-history.json", json.dumps([{
            "header": "YouTube Music", "title": "Watched Song", "titleUrl": "https://music.youtube.com/watch?v=abcdefghijk",
            "subtitles": [{"name": "Band - Topic"}], "time": "2027-01-05T00:00:00Z"}]).encode(), self.data_dir)
        build_taste_database(self.data_dir, self.db_path)
        self.assertEqual(self.query("SELECT sp_recent_plays, yt_recent_plays FROM artists"), [(10, 1)])

    def test_plays_older_than_three_years_are_not_recent(self):
        self.on(date(2027, 2, 1))
        import_spotify_bytes("a.json", json.dumps([play("2024-01-01")]).encode(), self.data_dir)
        build_taste_database(self.data_dir, self.db_path)
        self.assertEqual(self.query("SELECT sp_plays, sp_recent_plays FROM artists"), [(1, 0)])

    def test_vault_offers_songs_unplayed_for_three_years(self):
        self.on(date(2028, 6, 1))
        rows = [play("2025-03-01", "Old Favorite"), play("2025-03-02", "Old Favorite"),
                play("2028-05-01", "Current"), play("2028-05-02", "Current")]
        import_spotify_bytes("a.json", json.dumps(rows).encode(), self.data_dir)
        build_taste_database(self.data_dir, self.db_path)
        items = generate_recommendations(self.db_path, mode="vault_rediscovery")["items"]
        self.assertEqual([i["track_name"] for i in items], ["Old Favorite"])

    def test_fresh_release_window_moves_with_the_year(self):
        self.on(date(2026, 12, 28))
        self.assertEqual(recency.fresh_release_year(), 2023)
        self.on(date(2027, 1, 1))
        self.assertEqual(recency.fresh_release_year(), 2024)

    def test_timeline_includes_years_after_2027(self):
        from engine.analytics import _compute_raw_temporal_history
        self.on(date(2029, 2, 1))
        import_spotify_bytes("a.json", json.dumps([play("2029-01-05")]).encode(), self.data_dir)
        self.assertEqual([y["year"] for y in _compute_raw_temporal_history(self.data_dir)["timeline"]], ["2029"])
