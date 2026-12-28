"""A refused Apple lookup must not leave an artist without a genre forever."""
import sqlite3

import engine.providers as providers
from engine.clusters import assign_sonic_lanes
from engine.ingest import build_taste_database, ensure_core_schema
from engine.onboarding import save_manual_seeds
from engine.providers import hydrate_candidate_tracks

from .helpers import CrateTestCase

DEEZER_TOP = {"data": [{"title": "Song", "preview": "http://x/p.mp3", "duration": 200, "album": {"id": 1, "title": "LP"}}]}


def albums(genre_id):
    return {"data": [{"id": 1, "title": "LP", "genre_id": genre_id, "release_date": "2001-01-01", "record_type": "album"}]}


def itunes(name, genre):
    return {"results": [{"artistName": name, "trackName": f"S{i}", "previewUrl": "http://x/p.m4a",
                         "primaryGenreName": genre} for i in range(4)]}


class Genres(CrateTestCase):
    def setUp(self):
        super().setUp()
        ensure_core_schema(self.db_path)
        limiter = getattr(providers, "ITUNES_LIMITER", None)
        if limiter:
            limiter.reset()

    def genre(self, key="band"):
        return self.query("SELECT itunes_genre FROM external_artists WHERE artist_key = ?", key)[0][0]

    def test_genre_comes_from_deezer_when_apple_refuses(self):
        self.use_web({"itunes": 403, "/top": DEEZER_TOP, "/albums": albums(129)})
        hydrate_candidate_tracks(self.db_path, [("band", "Band", 5)])
        self.assertEqual(self.genre(), "Jazz")

    def test_blank_genre_saved_by_an_older_version_is_repaired(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("INSERT INTO external_artists (artist_key, display_name, deezer_id, fetched_tracks) VALUES ('band','Band',5,1)")
        conn.commit()
        conn.close()
        self.use_web({"itunes": 403, "/albums": albums(116)})
        hydrate_candidate_tracks(self.db_path, [("band", "Band", 5)])
        self.assertEqual(self.genre(), "Hip-Hop/Rap")

    def test_blank_genre_is_retried_when_every_service_was_down(self):
        self.use_web({"itunes": 403, "/top": DEEZER_TOP})
        hydrate_candidate_tracks(self.db_path, [("band", "Band", 5)])
        self.assertEqual(self.genre(), "")
        self.use_web({"itunes": 403, "/albums": albums(464)})
        hydrate_candidate_tracks(self.db_path, [("band", "Band", 5)])
        self.assertEqual(self.genre(), "Metal")

    def test_artist_with_truly_no_genre_is_not_looked_up_forever(self):
        web = self.use_web({"itunes": {"results": []}, "/top": DEEZER_TOP, "/albums": albums(-1)})
        hydrate_candidate_tracks(self.db_path, [("band", "Band", 5)])
        before = len(web.calls)
        hydrate_candidate_tracks(self.db_path, [("band", "Band", 5)])
        self.assertEqual(len(web.calls), before)

    def test_a_big_crate_stays_under_apples_limit(self):
        web = self.use_web({"itunes": itunes("x", "Rock"), "/top": DEEZER_TOP, "/albums": albums(152)})
        hydrate_candidate_tracks(self.db_path, [(f"b{i}", f"B{i}", i + 1) for i in range(42)])
        self.assertLessEqual(web.count("itunes"), 20)
        self.assertEqual(self.query("SELECT COUNT(*) FROM external_artists WHERE itunes_genre = ''")[0][0], 0)

    def test_no_more_apple_calls_right_after_a_refusal(self):
        web = self.use_web({"itunes": 403, "/top": DEEZER_TOP, "/albums": albums(152)})
        hydrate_candidate_tracks(self.db_path, [(f"b{i}", f"B{i}", i + 1) for i in range(20)], max_workers=1)
        self.assertEqual(web.count("itunes"), 1)

    def test_new_users_artists_get_separate_lanes_when_apple_refuses(self):
        ids = {"Metallica": (1, 464), "Miles Davis": (2, 129), "Outkast": (3, 116)}

        def search(url):
            for name, (dz, _) in ids.items():
                if name.split()[0] in url:
                    return {"data": [{"id": dz, "name": name, "nb_fan": 1000}]}
            return {"data": []}
        self.use_web({"itunes": 403, "search/artist": search, "/top": DEEZER_TOP, "/related": {"data": []},
                      "artist/1/albums": albums(464), "artist/2/albums": albums(129), "artist/3/albums": albums(116)})
        save_manual_seeds(self.data_dir, [{"display_name": n} for n in ids], [])
        build_taste_database(self.data_dir, self.db_path)
        assign_sonic_lanes(self.db_path)
        lanes = dict(self.query("SELECT display_name, cluster_id FROM artists"))
        self.assertEqual(lanes, {"Metallica": "metal_punk_heavy", "Miles Davis": "jazz_blues_inst", "Outkast": "hiphop_rap"})

    def test_every_deezer_genre_lands_in_some_lane_or_is_deliberately_unmapped(self):
        from engine.clusters import _match_world_id
        unmapped = {g for g in providers.DEEZER_GENRES.values() if not _match_world_id(g)}
        self.assertEqual(unmapped, {"Christian", "Children's Music"})
