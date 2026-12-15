"""Automatische Tests für webcam.py.

Kamera und ffmpeg werden dabei nur simuliert ("patch" ersetzt sie durch
Attrappen), damit die Tests auch ohne Raspberry Pi laufen. Start mit:
    python3 -m unittest discover -s tests -v
"""
import base64
import datetime as dt
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import webcam


class ServiceTests(unittest.TestCase):
    """Tests für Einstellungen, Aufnahmen und Videoerstellung (ohne Webserver)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.camera = webcam.Camera()
        self.service = webcam.Service(self.tmp.name, self.camera)

    # Hilfsfunktion: vollständige Konfiguration mit einzelnen geänderten Werten.
    def config(self, **changes):
        return {**webcam.DEFAULTS, "features": dict(webcam.DEFAULTS["features"]), **changes}

    def test_configuration_persists_and_rejects_invalid_values(self):
        config = self.config(enabled=False, interval_seconds=5, max_images=2,
                             features={"live": False, "timeline": True, "export": False, "presets": True})
        self.service.set_config(config)
        self.assertEqual(webcam.Service(self.tmp.name, self.camera).config, config)
        for invalid in ({**config, "interval_seconds": True},
                        {**config, "max_images": 0}, {**config, "extra": 1},
                        {**config, "night_mode": 1}, {**config, "night_max_exposure_seconds": 0},
                        {**config, "night_max_gain": 17},
                        {**config, "features": {"live": True}},
                        {**config, "features": {**config["features"], "live": 1}}):
            with self.assertRaises(ValueError):
                self.service.set_config(invalid)
        self.assertEqual(self.service.config, config)

    def test_old_configuration_gets_default_features(self):
        (Path(self.tmp.name) / "config.json").write_text(
            json.dumps({"enabled": False, "interval_seconds": 30, "max_images": 5}))
        config = webcam.Service(self.tmp.name, self.camera).config
        self.assertFalse(config["enabled"])
        self.assertEqual(config["features"], webcam.DEFAULTS["features"])

    def test_capture_requires_frame_and_retains_newest(self):
        self.assertFalse(self.service.capture())
        self.service.set_config(self.config(interval_seconds=5, max_images=2))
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

        with patch.object(self.service, "capture_cycle", side_effect=[OSError("disk error"), True]), \
                patch.object(self.service.changed, "wait", side_effect=wait):
            with self.assertRaises(StopIteration):
                self.service.schedule()
        self.assertEqual(errors, ["disk error", None])

    def test_exposure_helpers(self):
        self.assertAlmostEqual(webcam.exposure_factor(webcam.NIGHT_TARGET_LUMA), 1)
        self.assertEqual(webcam.exposure_factor(0), 16)
        self.assertEqual(webcam.exposure_factor(255), 1 / 16)
        # Erst die Belichtungszeit verlängern, dann (begrenzt) verstärken.
        self.assertEqual(webcam.split_exposure(5_000_000, 10_000_000, 8), (5_000_000, 1.0))
        self.assertEqual(webcam.split_exposure(40_000_000, 10_000_000, 8), (10_000_000, 4.0))
        self.assertEqual(webcam.split_exposure(10 ** 9, 10_000_000, 8), (10_000_000, 8))

    def fake_camera_tools(self, lumas, sensor="imx219"):
        """Simuliert rpicam-still und ffmpeg; "lumas" = gemessene Helligkeiten der Reihe nach."""
        calls = []

        def run(command, **kwargs):
            if command[:2] == ["rpicam-still", "--list-cameras"]:
                return webcam.subprocess.CompletedProcess(command, 0, f"0 : {sensor} [3280x2464]")
            if command[0] == "rpicam-still":
                # Während der Belichtung muss der Livestream angehalten sein.
                self.assertIsNotNone(self.camera.paused)
                self.assertIsNone(self.camera.frame)
                calls.append((int(command[command.index("--shutter") + 1]),
                              float(command[command.index("--gain") + 1])))
                Path(command[-1]).write_bytes(b"night")
                return webcam.subprocess.CompletedProcess(command, 0)
            return webcam.subprocess.CompletedProcess(command, 0, bytes([lumas.pop(0)]) * 10)

        return calls, patch("webcam.subprocess.run", side_effect=run)

    def test_night_mode_uses_adaptive_long_exposures(self):
        config = self.service.get_config()
        self.camera.frame = b"day"
        # Hell genug: normales Livebild speichern, keine Langzeitbelichtung.
        calls, fake = self.fake_camera_tools([200])
        with fake:
            self.assertTrue(self.service.capture_cycle(config))
        self.assertEqual(calls, [])
        self.assertFalse(self.service.night)
        # Dunkel: Nacht beginnt. Erste Aufnahme (4 s) viel zu dunkel -> verworfen
        # und wiederholt, begrenzt durch den Sensor (imx219: 11 s). Die zweite ist
        # auch noch dunkel, wird aber behalten; das nächste Bild nutzt das Maximum.
        calls, fake = self.fake_camera_tools([10, 2, 30])
        with fake:
            self.assertTrue(self.service.capture_cycle(config))
        self.assertTrue(self.service.night)
        self.assertEqual(calls, [(4_000_000, 1.0), (11_000_000, 5.82)])
        self.assertEqual(self.service.night_exposure, 11_000_000 * 8)
        self.assertEqual(len(self.service.list_images()), 2)  # Tagbild + bestes Nachtbild
        self.assertIsNone(self.camera.paused)
        self.assertEqual(self.service.night_status()["sensor_limit"], 11)
        # Morgendämmerung: überbelichtet -> kürzer wiederholen; reicht eine kurze
        # Belichtung, endet die Nacht (überbelichtete Bilder werden verworfen).
        calls, fake = self.fake_camera_tools([255, 255])
        with fake:
            self.assertTrue(self.service.capture_cycle(config))
        self.assertFalse(self.service.night)
        self.assertEqual(calls, [(11_000_000, 8.0), (5_500_000, 1.0)])
        self.assertEqual(len(self.service.list_images()), 2)

    def test_video_validates_range_and_generates_chronological_manifest(self):
        names = ["20260101T000002_000000Z.jpg", "20260101T000001_000000Z.jpg"]
        for name in names + ["20260101T000005_000000Z.jpg"]:
            (self.service.images / name).write_bytes(b"jpeg")
        for start, end in (("x", "2026-01-01T00:00:03Z"), ("2026-01-01T00:00:03", "2026-01-01T00:00:04Z"),
                           ("2026-01-01T00:00:03Z", "2026-01-01T00:00:00Z"),
                           ("2026-01-01T00:00:03Z", "2026-01-01T00:00:04Z")):
            with self.assertRaises(ValueError):
                self.service.make_video(start, end, 10)
        self.assertEqual(self.service.images_between(webcam.parse_time("2026-01-01T00:00:00Z"),
                                                     webcam.parse_time("2026-01-01T00:00:05Z")),
                         sorted(names))
        self.assertEqual(webcam.sample(list(range(10)), 4), [0, 3, 6, 9])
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

    def test_presets_render_once_per_period(self):
        now = dt.datetime(2026, 3, 10, 12).astimezone()
        ranges = {key: (start, end) for key, _, start, end in webcam.preset_ranges(now)}
        start, end = ranges["yesterday"]
        self.assertEqual(end - start, dt.timedelta(days=1))
        inside = webcam.image_name(start + dt.timedelta(hours=1))
        (self.service.images / inside).write_bytes(b"jpeg")
        (self.service.images / webcam.image_name(end + dt.timedelta(hours=1))).write_bytes(b"jpeg")
        calls = []

        def run(command, **kwargs):
            calls.append(Path(command[command.index("-i") + 1]).read_text())
            Path(command[-1]).write_bytes(b"video")

        with patch("webcam.subprocess.run", side_effect=run):
            self.service.update_presets(now)
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(inside in manifest and manifest.count("file") == 2 for manifest in calls))
            self.service.update_presets(now)
            self.assertEqual(len(calls), 3)
            self.service.set_config(self.config(preset_fps=20))
            self.service.update_presets(now)
            self.assertEqual(len(calls), 6)
        self.assertEqual((self.service.presets / "yesterday.mp4").read_bytes(), b"video")


class HTTPTests(unittest.TestCase):
    """Tests über echte HTTP-Anfragen an einen Testserver auf einem freien Port."""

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

    # Erzeugt die Anmeldedaten, die ein Browser nach der Passworteingabe mitschickt.
    def auth(self, password="geheim"):
        token = base64.b64encode(f"admin:{password}".encode()).decode()
        return {"Authorization": f"Basic {token}"}

    def test_http_routes_and_origin_protection(self):
        (self.service.directory / "admin.json").write_text(json.dumps({"password": "geheim"}))
        self.assertEqual(self.request("GET", "/")[0], 200)
        self.assertEqual(self.request("GET", "/stream.mjpg")[0], 503)
        self.assertEqual(self.request("GET", "/images/../config.json")[0], 404)
        config = {**webcam.DEFAULTS, "enabled": False, "interval_seconds": 30, "max_images": 3}
        headers = {"Content-Type": "application/json", "Origin": "https://evil.example", **self.auth()}
        self.assertEqual(self.request("POST", "/api/config", json.dumps(config), headers)[0], 403)
        headers.pop("Origin")
        self.assertEqual(self.request("POST", "/api/config", json.dumps(config), headers)[0], 200)
        status, body = self.request("GET", "/api/config", headers=self.auth())
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["config"]["enabled"])
        self.assertNotIn("config", json.loads(self.request("GET", "/api/status")[1]))

    def test_admin_requires_configured_password(self):
        self.assertEqual(self.request("GET", "/admin")[0], 503)
        (self.service.directory / "admin.json").write_text(json.dumps({"password": "geheim"}))
        self.assertEqual(self.request("GET", "/admin")[0], 401)
        self.assertEqual(self.request("GET", "/api/config")[0], 401)
        with patch("webcam.time.sleep"):
            self.assertEqual(self.request("GET", "/admin", headers=self.auth("falsch"))[0], 401)
            body = json.dumps(webcam.DEFAULTS)
            self.assertEqual(self.request("POST", "/api/config", body, {
                "Content-Type": "application/json", **self.auth("falsch")})[0], 401)
        self.assertEqual(self.request("GET", "/admin", headers=self.auth())[0], 200)

    def test_stream_is_locked_during_long_exposure(self):
        self.service.camera.frame = b"jpeg"
        self.service.camera.pause({"seconds": 30, "until": "2026-01-01T00:00:30+00:00"})
        status = json.loads(self.request("GET", "/api/status")[1])
        self.assertEqual(status["exposure"]["seconds"], 30)
        self.assertEqual(self.request("GET", "/stream.mjpg")[0], 503)
        self.service.camera.resume()
        status = json.loads(self.request("GET", "/api/status")[1])
        self.assertIsNone(status["exposure"])
        self.assertEqual(status["exposures"], 1)  # Seite erkennt auch verpasste Belichtungen

    def test_disabled_features_are_hidden(self):
        name = "20260101T000001_000000Z.jpg"
        (self.service.images / name).write_bytes(b"jpeg")
        (self.service.directory / "timelapse.mp4").write_bytes(b"video")
        (self.service.presets / "yesterday.mp4").write_bytes(b"video")
        paths = ["/api/images", f"/images/{name}", "/timelapse.mp4", "/videos/yesterday.mp4"]
        for path in paths:
            self.assertEqual(self.request("GET", path)[0], 200, path)
        self.service.set_config({**webcam.DEFAULTS, "features": dict.fromkeys(webcam.FEATURES, False)})
        for path in paths + ["/stream.mjpg"]:
            self.assertEqual(self.request("GET", path)[0], 404, path)
        export = json.dumps({"start": "2026-01-01T00:00:00Z", "end": "2026-01-02T00:00:00Z", "fps": 5})
        self.assertEqual(self.request("POST", "/api/timelapse", export,
                                      {"Content-Type": "application/json"})[0], 404)
        status = json.loads(self.request("GET", "/api/status")[1])
        self.assertEqual(status, {"features": dict.fromkeys(webcam.FEATURES, False)})


if __name__ == "__main__":
    unittest.main()
