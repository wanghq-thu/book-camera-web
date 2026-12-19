"""Exercise the preview HTTP API on loopback without opening cameras."""

from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
import sys
from threading import Thread
import unittest
from unittest.mock import Mock, patch

import server


class PreviewTests(unittest.TestCase):
    def setUp(self):
        httpd = server.PreviewServer(("127.0.0.1", 0), server.PreviewHandler)
        self.addCleanup(httpd.server_close)
        httpd.clients = {"127.0.0.1"}
        httpd.page = Path(server.__file__).with_name("index.html").read_bytes()
        httpd.cameras = {}
        for name, data in (("d405", (b"rgb", b"depth")), ("ugreen", b"4k"), ("palm", b"palm")):
            camera = Mock(spec=["read"])
            camera.read.return_value = (42, data)
            httpd.cameras["/frame/" + name] = camera
        self.httpd = httpd
        worker = Thread(target=httpd.serve_forever, args=(0.01,))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)

    def get(self, path):
        with closing(HTTPConnection(*self.httpd.server_address, timeout=2)) as client:
            client.request("GET", path)
            response = client.getresponse()
            return response.status, response.headers, response.read()

    def test_four_channels(self):
        channels = {"d405": b"rgb", "depth": b"depth", "ugreen": b"4k", "palm": b"palm"}
        for channel, data in channels.items():
            with self.subTest(channel=channel):
                status, headers, body = self.get("/frame/" + channel)
                self.assertEqual((status, body), (200, data))
                self.assertEqual(headers["Content-Type"], "image/jpeg")
                self.assertEqual(headers["X-Frame-Id"], "42")

    def test_pair_uses_one_read_after_requested_frame(self):
        status, headers, body = self.get("/frame/d405-pair?after=41")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/octet-stream")
        self.assertEqual(headers["X-Frame-Id"], "42")
        split = int(headers["X-Color-Length"])
        self.assertEqual((body[:split], body[split:]), (b"rgb", b"depth"))
        read = self.httpd.cameras["/frame/d405"].read
        read.assert_called_once()
        self.assertEqual(read.call_args.args[0], 41)

    def test_invalid_frame_id_does_not_open_camera(self):
        self.assertEqual(self.get("/frame/depth?after=bad")[0], 400)
        self.httpd.cameras["/frame/d405"].read.assert_not_called()

    def test_camera_failure_is_isolated(self):
        self.httpd.cameras["/frame/ugreen"].read.side_effect = server.CameraError("offline")
        self.assertEqual(self.get("/frame/ugreen")[0], 503)
        self.assertEqual(self.get("/frame/palm")[0], 200)

    def test_preview_only(self):
        status, _, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"/books", page)
        for path in ("/books", "/frame/books", "/frame/single"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 404)


class StartupTests(unittest.TestCase):
    def test_main_configures_only_preview_sources(self):
        with patch.object(sys, "argv", ["server.py", "--port", "0"]), \
                patch.object(server.PreviewServer, "serve_forever", autospec=True) as serve:
            server.main()
        serve.assert_called_once()
        httpd = serve.call_args.args[0]
        self.assertEqual(set(httpd.cameras), {"/frame/d405", "/frame/ugreen", "/frame/palm"})
