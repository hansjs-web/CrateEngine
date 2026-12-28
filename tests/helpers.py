"""Shared test tools: a fake internet, a throwaway data folder, and a real local server."""
import http.client
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
from unittest import mock

import app


class FakeResponse(io.BytesIO):
    status = 200


class FakeWeb:
    """Stands in for the internet. `routes` maps a piece of a URL to a reply (dict, HTTP error code, or function)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def urlopen(self, req, timeout=None, context=None):
        url = req if isinstance(req, str) else req.full_url
        self.calls.append(url)
        for piece, reply in self.routes.items():
            if piece in url:
                if callable(reply):
                    reply = reply(url)
                if isinstance(reply, int):
                    raise urllib.error.HTTPError(url, reply, "refused", {}, None)
                return FakeResponse(json.dumps(reply).encode())
        raise urllib.error.URLError(f"no fake route for {url}")

    def count(self, piece):
        return sum(piece in c for c in self.calls)


class CrateTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = tmp.name
        self.db_path = os.path.join(tmp.name, "taste.db")
        for name, value in (("DATA_DIR", self.data_dir), ("DB_PATH", self.db_path)):
            p = mock.patch.object(app, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.web = self.use_web({})

    def use_web(self, routes):
        web = FakeWeb(routes)
        p = mock.patch("urllib.request.urlopen", web.urlopen)
        p.start()
        self.addCleanup(p.stop)
        return web

    def query(self, sql, *args):
        conn = sqlite3.connect(self.db_path)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def start_server(self, handler=None):
        server = app.ThreadingHTTPServer(("127.0.0.1", 0), handler or app.DiscoveryRequestHandler)
        quiet = mock.patch.object(app.DiscoveryRequestHandler, "log_message", lambda *a: None)
        quiet.start()
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(quiet.stop)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def request(self, port, method, path, body=None, headers=None):
        """Returns (status, parsed JSON or raw text, response headers)."""
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
            conn.request(method, path, data, headers or {})
            res = conn.getresponse()
            raw = res.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = raw
            return res.status, parsed, dict(res.getheaders())
        finally:
            conn.close()


def vote(key, value=-1, **extra):
    return {"entity_type": "track", "entity_key": key, "artist_key": key.split("::")[0],
            "artist_name": key.split("::")[0].title(), "track_name": key, "vote": value, "lane_id": "all", **extra}
