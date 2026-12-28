"""Private to this computer unless iPad access is switched on, and then only with the code."""
import contextlib
import io
import os
import stat
import sys
import unittest
import urllib.parse
from unittest import mock

import app

from .helpers import CrateTestCase, vote


class ThisComputer(CrateTestCase):
    def setUp(self):
        super().setUp()
        self.port = self.start_server()

    def test_main_server_only_listens_on_this_computer(self):
        server = app.make_local_server(0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")

    def test_own_page_can_vote(self):
        origin = {"Origin": f"http://127.0.0.1:{self.port}"}
        self.assertEqual(self.request(self.port, "POST", "/api/feedback", vote("a::b"), origin)[0], 200)

    def test_other_website_cannot_vote(self):
        for origin in ("https://evil.example", "null", f"http://127.0.0.1:{self.port + 1}"):
            status, _, _ = self.request(self.port, "POST", "/api/feedback", vote("a::b"), {"Origin": origin})
            self.assertEqual(status, 403, origin)

    def test_other_website_cannot_trigger_lookups(self):
        status, _, _ = self.request(self.port, "GET", "/api/recommend", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)

    def test_disguised_hostname_is_refused(self):
        self.assertEqual(self.request(self.port, "GET", "/api/crate", headers={"Host": "evil.example"})[0], 403)

    def test_localhost_name_works(self):
        self.assertEqual(self.request(self.port, "GET", "/api/crate", headers={"Host": f"localhost:{self.port}"})[0], 200)


class WifiAccess(CrateTestCase):
    def setUp(self):
        super().setUp()
        self.gate = app.WifiGateway(port=0, bind_host="127.0.0.1")
        self.addCleanup(self.gate.stop)
        p = mock.patch.object(app, "WIFI", self.gate)
        p.start()
        self.addCleanup(p.stop)
        self.port = self.start_server()

    def switch(self, **body):
        status, info, _ = self.request(self.port, "POST", "/api/wifi_access", body)
        self.assertEqual(status, 200, info)
        return info

    def code(self, info):
        return urllib.parse.parse_qs(urllib.parse.urlparse(info["recommended_url"]).query)["code"][0]

    def test_off_until_switched_on(self):
        _, info, _ = self.request(self.port, "GET", "/api/network_info")
        self.assertFalse(info["enabled"])
        self.assertNotIn("qr_svg", info)
        self.assertIsNone(self.gate.port_in_use)

    def test_without_the_code_everything_is_refused(self):
        self.switch(enabled=True)
        lan = self.gate.port_in_use
        for method, path in (("GET", "/"), ("GET", "/app.js"), ("GET", "/api/crate"), ("HEAD", "/"), ("POST", "/api/feedback"),
                             ("GET", "/?code=wrong"), ("GET", "/?code=")):
            status, _, _ = self.request(lan, method, path, vote("a::b") if method == "POST" else None)
            self.assertEqual(status, 401, (method, path))

    def test_scanning_pairs_the_device_so_later_requests_work(self):
        lan_code = self.code(self.switch(enabled=True))
        lan = self.gate.port_in_use
        status, page, headers = self.request(lan, "GET", f"/?code={lan_code}")
        self.assertEqual(status, 200)
        self.assertIn("CrateEngine", page)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        paired = {"Cookie": "other=1; " + cookie.split(";")[0]}
        self.assertEqual(self.request(lan, "GET", "/api/crate", headers=paired)[0], 200)
        self.assertEqual(self.request(lan, "POST", "/api/feedback", vote("a::b"), paired)[0], 200)

    def test_paired_device_cannot_change_or_read_the_access_code(self):
        lan_code = self.code(self.switch(enabled=True))
        paired = {"Cookie": f"crate_access={lan_code}"}
        lan = self.gate.port_in_use
        self.assertEqual(self.request(lan, "POST", "/api/wifi_access", {"enabled": False}, paired)[0], 403)
        _, info, _ = self.request(lan, "GET", "/api/network_info", headers=paired)
        self.assertNotIn(lan_code, str(info))

    def test_new_code_signs_out_old_devices(self):
        old = self.code(self.switch(enabled=True))
        new = self.code(self.switch(enabled=True, new_code=True))
        self.assertNotEqual(old, new)
        lan = self.gate.port_in_use
        self.assertEqual(self.request(lan, "GET", "/api/crate", headers={"Cookie": f"crate_access={old}"})[0], 401)
        self.assertEqual(self.request(lan, "GET", "/api/crate", headers={"Cookie": f"crate_access={new}"})[0], 200)

    def test_switching_off_closes_the_door(self):
        self.switch(enabled=True)
        lan = self.gate.port_in_use
        self.switch(enabled=False)
        with self.assertRaises(OSError):
            self.request(lan, "GET", "/")

    def test_choice_and_code_survive_a_restart(self):
        first = self.code(self.switch(enabled=True))
        self.gate.stop()
        again = app.WifiGateway(port=0, bind_host="127.0.0.1")
        self.addCleanup(again.stop)
        again.start_if_enabled()
        self.assertEqual(self.request(again.port_in_use, "GET", "/api/crate", headers={"Cookie": f"crate_access={first}"})[0], 200)

    @unittest.skipIf(sys.platform == "win32", "file permissions differ on Windows")
    def test_code_file_is_readable_only_by_the_owner(self):
        self.switch(enabled=True)
        mode = stat.S_IMODE(os.stat(os.path.join(self.data_dir, "wifi_access.json")).st_mode)
        self.assertEqual(mode, 0o600)

    def test_home_screen_icon_loads_without_the_code(self):
        self.switch(enabled=True)  # iOS fetches the icon separately, without the device's cookie
        self.assertEqual(self.request(self.gate.port_in_use, "GET", "/apple-touch-icon.png")[0], 200)


class Log(unittest.TestCase):
    def test_code_never_reaches_the_log(self):
        log = io.StringIO()
        handler = app.WifiRequestHandler.__new__(app.WifiRequestHandler)
        handler.address_string = lambda: "ipad"
        with contextlib.redirect_stderr(log):
            handler.log_message('"%s" %s', "GET /?code=SECRET123 HTTP/1.1", "200")
        self.assertIn("GET /", log.getvalue())
        self.assertNotIn("SECRET123", log.getvalue())
