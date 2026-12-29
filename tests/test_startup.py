"""Starting a second copy must explain itself and leave its data alone."""
import contextlib
import io
import os
import socket
from unittest import mock

import app

from .helpers import CrateTestCase


class AlreadyRunning(CrateTestCase):
    def start_with_port_taken(self):
        with socket.socket() as other:
            other.bind(("127.0.0.1", 0))
            other.listen()
            out = io.StringIO()
            with mock.patch.object(app, "PORT", other.getsockname()[1]), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out), self.assertRaises(SystemExit) as stopped:
                app.main()
        return out.getvalue(), stopped.exception.code

    def test_second_copy_gets_a_plain_message(self):
        text, code = self.start_with_port_taken()
        self.assertIn("already running", text)
        self.assertNotIn("Traceback", text)
        self.assertEqual(code, 1)

    def test_second_copy_does_not_touch_its_data(self):
        self.start_with_port_taken()
        self.assertFalse(os.path.exists(self.db_path))

    def test_windows_does_not_let_two_copies_share_the_address(self):
        with mock.patch.object(app.os, "name", "nt"):
            server = app.make_local_server(0)
        self.addCleanup(server.server_close)
        self.assertFalse(server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR))
