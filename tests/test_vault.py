"""Forgotten Vault must only play and analyze the song named on the card."""
import json
import sqlite3
from unittest import mock

from engine.audio_dna import ensure_audio_schema
from engine.ingest import build_taste_database, ensure_core_schema
from engine.onboarding import import_spotify_bytes
from engine.providers import ITUNES_LIMITER, deezer_fetch_mp3_preview, refresh_single_preview
from engine.recommender import ensure_feedback_columns, generate_recommendations

from .helpers import CrateTestCase


def apple(track, artist="Band"):
    slug = track.lower().replace(" ", "-")
    return {"artistName": artist, "trackName": track, "previewUrl": f"http://x/{slug}.m4a", "trackTimeMillis": 200000,
            "artworkUrl100": f"http://x/{slug}/100x100bb.jpg", "primaryGenreName": "Rock", "collectionName": "LP"}


class Vault(CrateTestCase):
    def setUp(self):
        super().setUp()
        ITUNES_LIMITER.reset()
        rows = [{"ts": f"2019-03-{d:02d}T10:00:00Z", "ms_played": 200000, "master_metadata_track_name": "Deep Cut",
                 "master_metadata_album_artist_name": "Band", "reason_end": "trackdone", "platform": "ios"} for d in (1, 2)]
        import_spotify_bytes("a.json", json.dumps(rows).encode(), self.data_dir)
        build_taste_database(self.data_dir, self.db_path)

    def vault(self):
        """The Vault card, plus the audio addresses that were analyzed."""
        heard = []

        def decode(url, **kw):
            heard.append(url)
        with mock.patch("engine.audio_dna.decode_preview_to_pcm", decode):
            items = generate_recommendations(self.db_path, mode="vault_rediscovery")["items"]
        self.assertEqual([i["track_name"] for i in items], ["Deep Cut"])
        return items[0], heard

    def test_song_outside_the_artists_hits_is_found_by_name(self):
        def search(url):
            hits = [apple("Big Hit"), apple("Other Hit"), apple("Third Hit")]
            return {"results": hits + [apple("Deep Cut")] if "Deep" in url else hits}
        self.use_web({"itunes": search})
        card, heard = self.vault()
        self.assertEqual(card["preview_url"], "http://x/deep-cut.m4a")
        self.assertIn("deep-cut", card["artwork_url"])
        self.assertEqual(heard, ["http://x/deep-cut.m4a"])

    def test_no_audio_rather_than_the_wrong_song(self):
        self.use_web({"itunes": {"results": [apple("Big Hit")]}, "deezer": {"data": []}})
        card, heard = self.vault()
        self.assertEqual((card["preview_url"], card["artwork_url"], heard), ("", "", []))

    def test_found_song_is_remembered(self):
        web = self.use_web({"itunes": {"results": [apple("Big Hit"), apple("Second Hit"), apple("Third Hit"), apple("Deep Cut")]}})
        self.vault()
        before = len(web.calls)
        self.assertEqual(self.vault()[0]["preview_url"], "http://x/deep-cut.m4a")
        self.assertEqual(len(web.calls), before)


class PreviewLookup(CrateTestCase):
    def setUp(self):
        super().setUp()
        ITUNES_LIMITER.reset()

    def test_apple_result_must_be_the_same_song(self):
        self.use_web({"itunes": {"results": [apple("Big Hit"), apple("Deep Cut (Remastered 2009)")]}})
        self.assertIn("deep-cut", refresh_single_preview("Band", "Deep Cut")["preview_url"])

    def test_deezer_result_must_be_the_same_song(self):
        self.use_web({"itunes": 403, "deezer": {"data": [
            {"title": "Big Hit", "preview": "http://x/big.mp3", "artist": {"name": "Band"}},
            {"title": "Deep Cut", "preview": "http://x/deep.mp3", "artist": {"name": "Band"}}]}})
        self.assertEqual(refresh_single_preview("Band", "Deep Cut")["preview_url"], "http://x/deep.mp3")

    def test_windows_analysis_must_use_the_same_song(self):
        big = {"title": "Big Hit", "preview": "http://x/big.mp3", "artist": {"name": "Band"}}
        self.use_web({"deezer": {"data": [big]}})
        self.assertEqual(deezer_fetch_mp3_preview("Band", "Deep Cut"), "")
        self.use_web({"deezer": {"data": [big, {**big, "title": "Deep Cut", "preview": "http://x/deep.mp3"}]}})
        self.assertEqual(deezer_fetch_mp3_preview("Band", "Deep Cut"), "http://x/deep.mp3")

    def test_nothing_found_returns_nothing(self):
        self.use_web({"itunes": {"results": [apple("Big Hit")]}, "deezer": {"data": []}})
        self.assertEqual(refresh_single_preview("Band", "Deep Cut"), {})


class CleanupOfOlderData(CrateTestCase):
    def test_wrong_song_leftovers_are_cleared_once_and_votes_kept(self):
        ensure_core_schema(self.db_path)
        conn = sqlite3.connect(self.db_path)
        ensure_audio_schema(conn)
        ensure_feedback_columns(conn)
        conn.execute("PRAGMA user_version = 0")
        conn.execute("INSERT INTO external_tracks (ext_track_id, artist_key, artist_name, track_key, track_name) VALUES ('b::known','b','B','known','Known')")

        def add(key):
            conn.execute("INSERT INTO audio_features (track_id, embedding_json) VALUES (?, '[]')", (key,))
            conn.execute("INSERT INTO feedback (entity_type, entity_key, artist_key, artist_name, preview_url, vote, created_at) "
                         "VALUES ('track', ?, 'b', 'B', 'http://x/p', 1, '2026')", (key,))
        add("b::known")
        add("b::vault")
        conn.commit()
        ensure_core_schema(self.db_path)
        self.assertEqual(self.query("SELECT track_id FROM audio_features"), [("b::known",)])
        self.assertEqual(self.query("SELECT entity_key, preview_url, vote FROM feedback ORDER BY entity_key"),
                         [("b::known", "http://x/p", 1), ("b::vault", "", 1)])
        add("b::later")
        conn.commit()
        conn.close()
        ensure_core_schema(self.db_path)
        self.assertIn(("b::later",), self.query("SELECT track_id FROM audio_features"))
