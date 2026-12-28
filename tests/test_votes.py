"""Votes must never be lost while the app is waiting on the internet."""
import threading
import time

from engine.audio_dna import analyze_and_cache_tracks
from engine.ingest import build_taste_database, ensure_core_schema
from engine.providers import expand_seed_artists, hydrate_candidate_tracks

from .helpers import CrateTestCase, vote


class VotesDuringSlowLookups(CrateTestCase):
    def vote_while(self, job, first_done):
        """Start a job whose first lookup is quick and second hangs; vote while it hangs."""
        ensure_core_schema(self.db_path)
        port = self.start_server()
        t = threading.Thread(target=job)
        t.start()
        first_done.wait(5)
        time.sleep(0.5)
        started = time.time()
        try:
            status, body, _ = self.request(port, "POST", "/api/feedback", vote("band::song"))
        except Exception as exc:
            status, body = 0, repr(exc)
        waited = time.time() - started
        self.release.set()
        t.join()
        self.assertEqual(status, 200, body)
        self.assertLess(waited, 2)
        self.assertEqual(self.query("SELECT COUNT(*) FROM feedback")[0][0], 1)

    def slow_second(self, reply):
        self.release = threading.Event()
        first = threading.Event()
        lock, seen = threading.Lock(), []

        def answer(url):
            with lock:
                seen.append(url)
                n = len(seen)
            if n > 1:
                self.release.wait(9)
            first.set()
            return reply
        return answer, first

    def test_vote_saved_while_related_artists_load(self):
        answer, first = self.slow_second({"data": [{"id": 9, "name": "Neighbor", "nb_fan": 5}]})
        self.use_web({"/related": answer})
        ensure_core_schema(self.db_path)
        import sqlite3
        conn = sqlite3.connect(self.db_path)
        conn.executemany("INSERT INTO external_artists (artist_key, display_name, deezer_id) VALUES (?,?,?)",
                         [("a", "A", 1), ("b", "B", 2)])
        conn.commit()
        conn.close()
        self.vote_while(lambda: expand_seed_artists(self.db_path, [("a", "A"), ("b", "B")]), first)

    def test_vote_saved_while_songs_load(self):
        def reply(name):
            return {"results": [{"artistName": name, "trackName": f"S{i}", "previewUrl": "http://x/p.m4a",
                                 "primaryGenreName": "Rock"} for i in range(4)]}
        self.release = threading.Event()
        first = threading.Event()

        def answer(url):
            if "Slow" in url:
                self.release.wait(9)
                return reply("Slow")
            first.set()
            return reply("Quick")
        self.use_web({"itunes.apple.com": answer})
        self.vote_while(lambda: hydrate_candidate_tracks(self.db_path, [("quick", "Quick", 0), ("slow", "Slow", 0)]), first)

    def test_vote_saved_while_audio_is_analyzed(self):
        from unittest import mock
        import numpy as np
        self.release = threading.Event()
        first = threading.Event()

        def decode(url, **kw):
            if "slow" in url:
                self.release.wait(9)
            else:
                first.set()
            return np.random.default_rng(0).standard_normal(22050 * 4).astype("float32")
        with mock.patch("engine.audio_dna.decode_preview_to_pcm", decode):
            self.vote_while(lambda: analyze_and_cache_tracks(
                self.db_path, [("q::1", "quick", "Q", "1"), ("s::1", "slow", "S", "1")]), first)

    def test_vote_saved_while_library_is_rebuilt(self):
        from unittest import mock
        import engine.ingest as ingest
        self.release = threading.Event()
        first = threading.Event()

        def slow_seeds(_):
            first.set()
            self.release.wait(9)
            return {"favorites": [], "disliked": []}
        with mock.patch.object(ingest, "load_manual_seeds", slow_seeds):
            self.vote_while(lambda: build_taste_database(self.data_dir, self.db_path), first)


class ErrorsAreReported(CrateTestCase):
    def test_bad_number_gets_a_clear_reply_instead_of_a_dropped_connection(self):
        port = self.start_server()
        status, body, _ = self.request(port, "GET", "/api/recommend?obscurity=abc")
        self.assertEqual(status, 400)
        self.assertFalse(body["ok"])

    def test_server_failure_gets_an_error_reply(self):
        from unittest import mock
        import app
        port = self.start_server()
        with mock.patch.object(app, "get_db", side_effect=RuntimeError("boom")), mock.patch("traceback.print_exc"):
            status, body, _ = self.request(port, "POST", "/api/feedback", vote("band::song"))
        self.assertEqual(status, 500)
        self.assertFalse(body["ok"])
