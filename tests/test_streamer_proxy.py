import http.server
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from backend.server import start_http_server


class StreamerProxyTests(unittest.TestCase):
    def test_proxy_relays_mjpeg_from_local_mcp_and_sanitizes_options(self):
        requests = []

        class CameraHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\nJPEG\r\n")

        camera = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CameraHandler)
        camera_thread = threading.Thread(target=camera.serve_forever, daemon=True)
        camera_thread.start()
        with tempfile.TemporaryDirectory() as tmp:
            dashboard = start_http_server("127.0.0.1", 0, Path(tmp), mjpeg_port=camera.server_port)
            try:
                with urlopen(
                    f"http://127.0.0.1:{dashboard.server_port}/stream/streamer.mjpg"
                    "?source=other&fps=999&quality=1&max_width=640&url=http://evil.invalid",
                    timeout=3,
                ) as response:
                    self.assertEqual(response.headers.get_content_type(), "multipart/x-mixed-replace")
                    self.assertIn(b"JPEG", response.read())
                self.assertEqual(len(requests), 1)
                self.assertIn("source=processed", requests[0])
                self.assertIn("fps=60", requests[0])
                self.assertIn("quality=30", requests[0])
                self.assertIn("max_width=640", requests[0])
                self.assertNotIn("evil.invalid", requests[0])
            finally:
                dashboard.shutdown()
                dashboard.server_close()
        camera.shutdown()
        camera.server_close()

    def test_proxy_preserves_allowed_frame_source(self):
        requests = []

        class CameraHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.end_headers()
                self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\nJPEG\r\n")

        camera = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CameraHandler)
        camera_thread = threading.Thread(target=camera.serve_forever, daemon=True)
        camera_thread.start()
        with tempfile.TemporaryDirectory() as tmp:
            dashboard = start_http_server("127.0.0.1", 0, Path(tmp), mjpeg_port=camera.server_port)
            try:
                with urlopen(
                    f"http://127.0.0.1:{dashboard.server_port}/stream/streamer.mjpg?source=latest",
                    timeout=3,
                ) as response:
                    self.assertEqual(response.headers.get_content_type(), "multipart/x-mixed-replace")
                    self.assertIn(b"JPEG", response.read())
                self.assertEqual(len(requests), 1)
                self.assertIn("source=latest", requests[0])
            finally:
                dashboard.shutdown()
                dashboard.server_close()
        camera.shutdown()
        camera.server_close()

    def test_unavailable_camera_returns_502(self):
        with tempfile.TemporaryDirectory() as tmp:
            dashboard = start_http_server("127.0.0.1", 0, Path(tmp), mjpeg_port=1)
            try:
                with self.assertRaises(HTTPError) as error:
                    urlopen(f"http://127.0.0.1:{dashboard.server_port}/stream/streamer.mjpg", timeout=3)
                self.assertEqual(error.exception.code, 502)
            finally:
                dashboard.shutdown()
                dashboard.server_close()
