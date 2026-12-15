#!/usr/bin/env python3
"""Resource-conscious Raspberry Pi camera service."""

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
NAME = re.compile(r"^\d{8}T\d{6}_\d{6}Z\.jpg$")
DEFAULTS = {"enabled": True, "interval_seconds": 60, "max_images": 1000}


def validate_config(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULTS):
        raise ValueError("Ungültige Konfiguration")
    if type(value["enabled"]) is not bool:
        raise ValueError("enabled muss ein Boolean sein")
    for key, low, high in (("interval_seconds", 5, 86400), ("max_images", 1, 100000)):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError(f"{key} muss zwischen {low} und {high} liegen")
    return value.copy()


class Camera:
    """Keep only the most recent JPEG in memory for all consumers."""

    def __init__(self):
        self.condition = threading.Condition()
        self.frame = None
        self.sequence = 0
        self.error = "Kamera wird gestartet"

    def run(self):
        while True:
            try:
                process = subprocess.Popen(
                    ["rpicam-vid", "--nopreview", "--timeout", "0", "--codec", "mjpeg",
                     "--width", "1280", "--height", "720", "--framerate", "5", "--output", "-"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
                buffer = bytearray()
                try:
                    while True:
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if not chunk:
                            raise RuntimeError("Kameraprozess beendet")
                        buffer.extend(chunk)
                        while True:
                            start = buffer.find(b"\xff\xd8")
                            if start < 0:
                                buffer[:] = buffer[-1:]
                                break
                            end = buffer.find(b"\xff\xd9", start + 2)
                            if end < 0:
                                if len(buffer) > 10 * 1024 * 1024:
                                    buffer.clear()
                                elif start:
                                    del buffer[:start]
                                break
                            frame = bytes(buffer[start:end + 2])
                            del buffer[:end + 2]
                            with self.condition:
                                self.frame = frame
                                self.sequence += 1
                                self.error = None
                                self.condition.notify_all()
                finally:
                    process.terminate()
                    process.wait()
                    process.stdout.close()
            except (OSError, RuntimeError) as exc:
                with self.condition:
                    self.frame = None
                    self.error = str(exc)
                    self.condition.notify_all()
                time.sleep(5)


class Service:
    def __init__(self, data_dir, camera):
        self.directory = Path(data_dir).resolve()
        self.images = self.directory / "images"
        self.images.mkdir(parents=True, exist_ok=True)
        self.config_path = self.directory / "config.json"
        self.camera = camera
        self.lock = threading.Lock()
        self.video_lock = threading.Lock()
        self.video_status = "Noch kein Video erstellt"
        self.capture_error = None
        self.changed = threading.Event()
        if self.config_path.exists():
            self.config = validate_config(json.loads(self.config_path.read_text(encoding="utf-8")))
        else:
            self.config = DEFAULTS.copy()

    def set_config(self, value):
        config = validate_config(value)
        with self.lock:
            temporary = self.config_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.config_path)
            self.config = config
        self.changed.set()

    def list_images(self):
        return sorted((p.name for p in self.images.iterdir()
                       if NAME.fullmatch(p.name) and p.is_file()), reverse=True)

    def capture(self):
        with self.camera.condition:
            frame = self.camera.frame
        if frame is None:
            return False
        name = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ.jpg")
        temporary = self.images / (name + ".tmp")
        try:
            temporary.write_bytes(frame)
            temporary.replace(self.images / name)
        finally:
            temporary.unlink(missing_ok=True)
        with self.lock:
            limit = self.config["max_images"]
        for old in self.list_images()[limit:]:
            (self.images / old).unlink(missing_ok=True)
        return True

    def schedule(self):
        while True:
            with self.lock:
                config = self.config.copy()
            if config["enabled"]:
                try:
                    self.capture()
                    self.capture_error = None
                except OSError as exc:
                    self.capture_error = str(exc)
            self.changed.wait(config["interval_seconds"])
            self.changed.clear()

    def make_video(self, names, fps):
        if not self.video_lock.acquire(blocking=False):
            raise ValueError("Ein Video wird bereits erstellt")
        try:
            if (not isinstance(names, list) or not names or len(names) > 10000
                    or any(not isinstance(n, str) or not NAME.fullmatch(n) for n in names)
                    or len(set(names)) != len(names)):
                raise ValueError("Ungültige Bildauswahl")
            if type(fps) is not int or not 1 <= fps <= 60:
                raise ValueError("fps muss zwischen 1 und 60 liegen")
            if any(not (self.images / n).is_file() for n in names):
                raise ValueError("Ein Bild existiert nicht mehr")
            self.video_status = "Video wird erstellt"
            threading.Thread(target=self._render_video, args=(sorted(names), fps), daemon=True).start()
        except Exception:
            self.video_lock.release()
            raise

    def _render_video(self, names, fps):
        manifest = None
        output = self.directory / "timelapse.tmp.mp4"
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt",
                                             dir=self.directory, delete=False) as file:
                manifest = Path(file.name)
                for name in names:
                    # Paths are generated internally; escape apostrophes for ffmpeg's concat parser.
                    path = str(self.images / name).replace("'", "'\\''")
                    file.write(f"file '{path}'\nduration {1 / fps:.9f}\n")
                file.write(f"file '{path}'\n")
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "concat",
                            "-safe", "0", "-i", str(manifest), "-vf", f"fps={fps},format=yuv420p",
                            "-movflags", "+faststart", str(output)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            output.replace(self.directory / "timelapse.mp4")
            self.video_status = "Video fertig"
        except (OSError, subprocess.SubprocessError):
            self.video_status = "Videoerstellung fehlgeschlagen (ffmpeg und Bilder prüfen)"
        finally:
            if manifest:
                manifest.unlink(missing_ok=True)
            output.unlink(missing_ok=True)
            self.video_lock.release()


def handler_for(service):
    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, status, content_type, data, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def json_response(self, value, status=HTTPStatus.OK):
            self.send_bytes(status, "application/json; charset=utf-8",
                            json.dumps(value).encode("utf-8"))

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/api/status":
                with service.lock, service.camera.condition:
                    result = {"config": service.config.copy(), "camera_error": service.camera.error,
                              "capture_error": service.capture_error, "video_status": service.video_status}
                self.json_response(result)
            elif path == "/api/images":
                self.json_response(service.list_images())
            elif path == "/stream.mjpg":
                self.stream()
            elif path.startswith("/images/") and NAME.fullmatch(path[8:]):
                self.send_file(service.images / path[8:], "image/jpeg")
            elif path == "/timelapse.mp4":
                self.send_file(service.directory / "timelapse.mp4", "video/mp4")
            elif path in ("/", "/app.js", "/style.css"):
                name = "index.html" if path == "/" else path[1:]
                content_type = {"index.html": "text/html", "app.js": "text/javascript",
                                "style.css": "text/css"}[name]
                self.send_file(ROOT / "static" / name, content_type + "; charset=utf-8")
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def send_file(self, path, content_type):
            try:
                # Stream files rather than buffering potentially large videos.
                with path.open("rb") as file:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(os.fstat(file.fileno()).st_size))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    while chunk := file.read(65536):
                        self.wfile.write(chunk)
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND)

        def stream(self):
            with service.camera.condition:
                if service.camera.frame is None:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "Kamera nicht verfügbar")
                    return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            sequence = -1
            try:
                while True:
                    with service.camera.condition:
                        service.camera.condition.wait_for(
                            lambda: service.camera.sequence != sequence and service.camera.frame is not None,
                            timeout=15)
                        frame = service.camera.frame
                        current = service.camera.sequence
                    if frame is None or current == sequence:
                        break
                    if frame is not None and current != sequence:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                        sequence = current
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

        def do_POST(self):
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024 * 1024:
                    raise ValueError("Ungültige Anfragegröße")
                data = json.loads(self.rfile.read(length))
                if self.path == "/api/config":
                    service.set_config(data)
                elif self.path == "/api/timelapse":
                    if not isinstance(data, dict):
                        raise ValueError("Ungültige Anfrage")
                    service.make_video(data.get("images"), data.get("fps"))
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self.json_response({"ok": True})
            except (ValueError, UnicodeDecodeError) as exc:
                self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Raspberry Pi Webcam")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", default="data")
    args = parser.parse_args()
    camera = Camera()
    service = Service(args.data_dir, camera)
    server = ThreadingHTTPServer((args.host, args.port), handler_for(service))
    server.daemon_threads = True
    threading.Thread(target=camera.run, daemon=True).start()
    threading.Thread(target=service.schedule, daemon=True).start()
    print(f"Webcam: http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
