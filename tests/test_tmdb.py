"""TMDB episode lookup, with the network faked: auth styles, caching, exact-match rule, file names, failures."""
import urllib.request
import io, json, os, shutil, tempfile, unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
from _support import load  # noqa: E402

SEARCH = {"results": [{"id": 4498, "name": "InuYasha", "first_air_date": "2000-10-16", "overview": "A half-demon..."},
                      {"id": 9999, "name": "InuYasha: The Final Act", "first_air_date": "2009-10-03"}]}
SEASON = {"episodes": [{"episode_number": n, "name": f"Episode {n} Title"} for n in range(1, 27)]}

class FakeResp(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False

class Tmdb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.tmp)
        self.A, _ = load("[general]\nlog_file = autorip.log\n[tmdb]\nenabled = true\n", self.tmp)
        self.requests = []

    def fake_urlopen(self, req, timeout=None):
        self.requests.append(req)
        url = req.full_url
        body = SEARCH if "/search/tv" in url else SEASON if "/season/" in url else {}
        return FakeResp(json.dumps(body).encode())

    def patched(self, cred):
        return mock.patch.multiple(self.A.config, keychain=mock.MagicMock(return_value=cred)), \
               mock.patch.object(urllib.request, "urlopen", self.fake_urlopen)

    def test_bearer_token_and_cache(self):
        kc, uo = self.patched("eyJhbGciOiJIUzI1NiJ9.x.y")
        with kc, uo:
            self.assertEqual(self.A.tmdb.tmdb_search_tv("InuYasha")[0]["id"], 4498)
            self.A.tmdb.tmdb_search_tv("InuYasha")                      # second time comes from the cache
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].get_header("Authorization"), "Bearer eyJhbGciOiJIUzI1NiJ9.x.y")
        self.assertNotIn("api_key", self.requests[0].full_url)

    def test_v3_api_key_goes_in_the_query(self):
        kc, uo = self.patched("abc123v3key")
        with kc, uo: self.A.tmdb.tmdb_season(4498, 1)
        self.assertIn("api_key=abc123v3key", self.requests[0].full_url)
        self.assertIsNone(self.requests[0].get_header("Authorization"))

    def test_exact_name_only(self):
        kc, uo = self.patched("k")
        with kc, uo:
            self.assertEqual(self.A.tmdb.tmdb_show_id("InuYasha (2000)"), 4498)
            self.assertEqual(self.A.tmdb.tmdb_show_id("Inuyasha"), 4498)
            self.assertIsNone(self.A.tmdb.tmdb_show_id("Inu"))          # no guessing between similar names
            self.assertEqual(self.A.tmdb.tmdb_show_id("anything", given=77), 77)

    def test_titles_in_file_names(self):
        kc, uo = self.patched("k")
        with kc, uo: titles = self.A.tmdb.episode_titles_for("InuYasha", 1, 4498)
        self.assertEqual(self.A.tv.episode_file_base("InuYasha", 1, 9, 0, 1, titles), "InuYasha - S01E09 - Episode 9 Title")
        self.assertEqual(self.A.tv.episode_file_base("InuYasha", 1, 9, 0, 2, titles), "InuYasha - S01E09-E10")
        self.A.config.CFG.set("tmdb", "episode_titles", "false")
        self.assertEqual(self.A.tv.episode_file_base("InuYasha", 1, 9, 0, 1, titles), "InuYasha - S01E09")

    def test_titles_are_made_safe_for_file_names(self):
        self.assertEqual(self.A.tv.episode_file_base("Show", 1, 1, 0, 1, {1: 'Part 1: "Who?" / Why'}), "Show - S01E01 - Part 1 Who  Why")

    def test_failure_never_blocks_the_rip(self):
        with mock.patch.object(self.A.config, "keychain", return_value=""):
            self.assertEqual(self.A.tmdb.episode_titles_for("InuYasha", 1, 4498), {})
        self.A.config.CFG.set("tmdb", "enabled", "false")
        self.assertEqual(self.A.tmdb.episode_titles_for("InuYasha", 1, 4498), {})

if __name__ == "__main__":
    unittest.main()
