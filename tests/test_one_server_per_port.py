"""Checks that a second server on the same port refuses to start with a plain message."""
import tempfile
import unittest
from pathlib import Path

from alnoe.agent_door import _DoorHTTPServer
from alnoe.app_core import AppController
from alnoe.one_port import ALREADY_RUNNING_LINE
from alnoe.server import AlnoeServer
from http.server import BaseHTTPRequestHandler


class TestOneServerPerPort(unittest.TestCase):
    def test_second_phone_server_on_the_same_port_refuses(self):
        first = AlnoeServer(host="127.0.0.1", port=0)
        try:
            port = first.server_address[1]
            with self.assertRaises(OSError):
                second = AlnoeServer(host="127.0.0.1", port=port)
                second.server_close()
        finally:
            first.server_close()

    def test_second_agent_door_on_the_same_port_refuses(self):
        first = _DoorHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        try:
            port = first.server_address[1]
            with self.assertRaises(OSError):
                second = _DoorHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
                second.server_close()
        finally:
            first.server_close()

    def test_the_port_is_free_again_once_the_first_closes(self):
        first = AlnoeServer(host="127.0.0.1", port=0)
        port = first.server_address[1]
        first.server_close()
        again = AlnoeServer(host="127.0.0.1", port=port)
        again.server_close()

    def test_start_says_already_running_in_plain_words(self):
        first = AlnoeServer(host="127.0.0.1", port=0)
        try:
            port = first.server_address[1]
            c = AppController(Path(tempfile.mkdtemp(prefix="ohm1_oneport_")), port=port)
            c.set_permissions({"reach": "this_pc"})
            with self.assertRaises(OSError) as caught:   # OSError so `python -m alnoe` still sees a port conflict
                c.start()
            self.assertEqual(str(caught.exception), ALREADY_RUNNING_LINE)
            from alnoe.__main__ import _is_port_conflict
            self.assertTrue(_is_port_conflict(caught.exception))
            self.assertIsNone(c._server)
        finally:
            first.server_close()


if __name__ == "__main__":
    unittest.main()
