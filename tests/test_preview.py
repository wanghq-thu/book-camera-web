"""Exercise the preview HTTP API on loopback without opening cameras."""

from contextlib import closing
import errno
from http.client import HTTPConnection
from pathlib import Path
import selectors
import sys
from threading import Thread
import unittest
from unittest.mock import DEFAULT, Mock, patch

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

    def get(self, path, **headers):
        with closing(HTTPConnection(*self.httpd.server_address, timeout=2)) as client:
            client.request("GET", path, headers=headers)
            response = client.getresponse()
            return response.status, response.headers, response.read()

    def test_loopback_accepts_localhost_but_not_an_unrelated_host(self):
        self.assertEqual(self.get("/", Host=f"localhost:{self.httpd.server_port}")[0], 200)
        self.assertEqual(self.get("/", Host="192.0.2.1")[0], 403)

    def test_wildcard_uses_actual_socket_address_for_host_and_allow_list(self):
        # Keep the test socket on loopback while simulating a wildcard listener.
        self.httpd.server_address = ("0.0.0.0", self.httpd.server_port)
        self.httpd.clients = {"192.0.2.2"}
        with closing(HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=2)) as client:
            client.request("GET", "/")
            response = client.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.read(), self.httpd.page)
        sock = Mock()
        sock.getsockname.return_value = ("192.0.2.1", 8080)
        permitted = self.httpd.verify_request
        self.assertTrue(permitted(sock, ("192.0.2.1", 1001)))
        self.assertTrue(permitted(sock, ("192.0.2.2", 1001)))
        self.assertFalse(permitted(sock, ("192.0.2.3", 1001)))
        sock.getsockname.return_value = ("127.0.0.1", 8080)
        self.assertFalse(permitted(sock, ("192.0.2.2", 1001)))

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
    def start(self, *args):
        with patch.object(sys, "argv", ["server.py", "--port", "0", *args]), \
                patch.object(server, "run_servers") as run:
            server.main()
        run.assert_called_once()
        return run.call_args.args[0]

    def test_default_is_loopback_with_only_preview_sources(self):
        httpd, = self.start()
        self.assertEqual(httpd.server_address[0], "127.0.0.1")
        self.assertEqual(httpd.clients, {"127.0.0.1"})
        self.assertEqual(set(httpd.cameras), {"/frame/d405", "/frame/ugreen", "/frame/palm"})

    def test_dual_bind_shares_capture_and_keeps_allow_list_on_lan_only(self):
        local, lan, client = "127.0.0.1", "192.0.2.1", "192.0.2.2"
        single, = self.start("--bind", lan, "--allow", client)
        listeners = self.start("--bind", local, "--bind", lan, "--bind", local, "--allow", client)
        self.assertEqual(single.server_address[0], lan)
        self.assertEqual(single.clients, {lan, client})
        self.assertEqual(len(listeners), 2)
        by_ip = {s.server_address[0]: s for s in listeners}
        self.assertIs(by_ip[local].cameras, by_ip[lan].cameras)
        self.assertEqual(by_ip[local].clients, {local})
        self.assertEqual(by_ip[lan].clients, {lan, client})

    def test_dispatches_http_requests_to_both_listeners(self):
        self.check_dispatch(delay_lan=False)

    def test_loopback_serves_requests_while_lan_bind_retries(self):
        self.check_dispatch(delay_lan=True)

    def check_dispatch(self, delay_lan):
        listeners = []
        for _ in range(2):
            httpd = server.PreviewServer(("127.0.0.1", 0), server.PreviewHandler, bind_and_activate=False)
            self.addCleanup(httpd.server_close)
            httpd.clients = {"127.0.0.1"}
            httpd.page = b"preview"
            listeners.append(httpd)

        local, lan = listeners
        if delay_lan:
            lan.server_bind = Mock(wraps=lan.server_bind, side_effect=[
                OSError(errno.EADDRNOTAVAIL, "address not ready"), DEFAULT])
        clock = Mock()
        clock.monotonic.return_value = 0
        selector = selectors.DefaultSelector()
        select_ready = selector.select

        def requests():
            # Enter each real select only after the corresponding request is pending.
            for httpd in listeners:
                with closing(HTTPConnection(*httpd.server_address, timeout=2)) as client:
                    client.request("GET", "/")
                    yield select_ready(timeout=2)
                    self.assertEqual(client.getresponse().read(), b"preview")
                if delay_lan and httpd is local:
                    lan.server_bind.assert_called_once()
                    clock.monotonic.return_value = 5
                    yield []  # Simulate the retry timeout after serving loopback.
            raise KeyboardInterrupt

        with patch.object(server, "time", clock), \
                patch.object(selectors, "DefaultSelector", return_value=selector), \
                patch.object(selector, "select", side_effect=requests()), \
                self.assertRaises(KeyboardInterrupt):
            server.run_servers(listeners)

    def test_listener_failure_releases_sockets_and_cameras(self):
        with patch.object(sys, "argv", ["server.py", "--port", "0"]), \
                patch.object(server, "run_servers", side_effect=RuntimeError("failed")) as run, \
                self.assertRaisesRegex(RuntimeError, "failed"):
            server.main()
        httpd, = run.call_args.args[0]
        self.assertEqual(httpd.fileno(), -1)
        for camera in httpd.cameras.values():
            self.assertFalse(camera.worker.is_alive())
