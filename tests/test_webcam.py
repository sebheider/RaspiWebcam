import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import webcam


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.camera = webcam.Camera()
        self.service = webcam.Service(self.tmp.name, self.camera)

    def test_configuration_persists_and_rejects_invalid_values(self):
        config = {"enabled": False, "interval_seconds": 5, "max_images": 2}
        self.service.set_config(config)
        self.assertEqual(webcam.Service(self.tmp.name, self.camera).config, config)
        for invalid in ({**config, "interval_seconds": True},
                        {**config, "max_images": 0}, {**config, "extra": 1}):
            with self.assertRaises(ValueError):
                self.service.set_config(invalid)
        self.assertEqual(self.service.config, config)

    def test_capture_requires_frame_and_retains_newest(self):
        self.assertFalse(self.service.capture())
        self.service.set_config({"enabled": True, "interval_seconds": 5, "max_images": 2})
        self.camera.frame = b"\xff\xd8test\xff\xd9"
        for _ in range(3):
            self.assertTrue(self.service.capture())
        names = self.service.list_images()
        self.assertEqual(len(names), 2)
        self.assertEqual((self.service.images / names[0]).read_bytes(), self.camera.frame)

    def test_failed_capture_does_not_publish_partial_file(self):
        self.camera.frame = b"jpeg"
        with patch.object(Path, "replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.service.capture()
        self.assertEqual(list(self.service.images.iterdir()), [])

    def test_scheduler_retries_after_storage_error(self):
        errors = []

        def wait(_):
            errors.append(self.service.capture_error)
            if len(errors) == 2:
                raise StopIteration

        with patch.object(self.service, "capture", side_effect=[OSError("disk error"), True]), \
                patch.object(self.service.changed, "wait", side_effect=wait):
            with self.assertRaises(StopIteration):
                self.service.schedule()
        self.assertEqual(errors, ["disk error", None])

    def test_video_validates_selection_and_generates_chronological_manifest(self):
        names = ["20260101T000002_000000Z.jpg", "20260101T000001_000000Z.jpg"]
        for name in names:
            (self.service.images / name).write_bytes(b"jpeg")
        for invalid in (["../config.json"], [], [names[0], names[0]]):
            with self.assertRaises(ValueError):
                self.service.make_video(invalid, 10)
        self.service.video_lock.acquire()
        manifests = []

        def run(command, **kwargs):
            manifests.append(Path(command[command.index("-i") + 1]).read_text())
            Path(command[-1]).write_bytes(b"video")

        with patch("webcam.subprocess.run", side_effect=run):
            self.service._render_video(sorted(names), 10)
        self.assertLess(manifests[0].index(names[1]), manifests[0].index(names[0]))
        self.assertEqual((self.service.directory / "timelapse.mp4").read_bytes(), b"video")
        self.assertEqual(self.service.video_status, "Video fertig")


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.service = webcam.Service(self.tmp.name, webcam.Camera())
        self.server = webcam.ThreadingHTTPServer(("127.0.0.1", 0), webcam.handler_for(self.service))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=2)
        self.addCleanup(conn.close)
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        return response.status, response.read()

    def test_http_routes_and_origin_protection(self):
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("GET", "/stream.mjpg")[0], 503)
        self.assertEqual(self.request("GET", "/images/../config.json")[0], 404)
        config = json.dumps({"enabled": False, "interval_seconds": 30, "max_images": 3})
        headers = {"Content-Type": "application/json", "Origin": "https://evil.example"}
        self.assertEqual(self.request("POST", "/api/config", config, headers)[0], 403)
        headers.pop("Origin")
        self.assertEqual(self.request("POST", "/api/config", config, headers)[0], 200)
        status, body = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["config"]["enabled"])


if __name__ == "__main__":
    unittest.main()
