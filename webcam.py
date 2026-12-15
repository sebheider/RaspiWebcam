#!/usr/bin/env python3
"""RaspiWebcam – eine sparsame Webcam-Anwendung für den Raspberry Pi.

Überblick für Einsteiger
------------------------
Dieses Programm erledigt vier Aufgaben gleichzeitig ("parallel", in sogenannten
Threads – das sind unabhängig voneinander laufende Programmteile):

1. Kamera:   Liest ständig Bilder von der Raspberry-Pi-Kamera und merkt sich
             immer nur das neueste Bild (spart Arbeitsspeicher).
2. Aufnahme: Speichert in einem einstellbaren Abstand (z. B. jede Minute) das
             aktuelle Bild als Datei. Alte Bilder werden gelöscht, sobald eine
             Höchstanzahl überschritten ist. Wird es draußen dunkel, schaltet
             der Nachtmodus auf echte Langzeitbelichtungen um (siehe unten).
3. Videos:   Erstellt aus gespeicherten Bildern Zeitraffervideos – entweder auf
             Wunsch eines Besuchers (Export) oder automatisch für feste
             Zeiträume wie "Gestern" oder "Letzte 7 Tage".
4. Webserver: Stellt eine Webseite bereit, die man im Browser öffnen kann.
             Welche Bereiche Besucher sehen dürfen (Livebild, Zeitstrahl,
             Export, fertige Videos), legt der Betreiber auf der
             passwortgeschützten Konfigurationsseite "/admin" fest.

Nachtmodus (Langzeitbelichtung)
-------------------------------
Das Livebild läuft mit 5 Bildern pro Sekunde; jedes Bild kann daher höchstens
1/5 Sekunde belichtet werden – nachts viel zu kurz. Ist der Nachtmodus
eingeschaltet, misst das Programm bei jeder Aufnahme die Helligkeit. Ist es zu
dunkel, wird der Livestream kurz angehalten (die Kamera kann immer nur von
einem Programm benutzt werden) und "rpicam-still" nimmt ein Bild mit langer
Belichtungszeit (bis zu mehreren Minuten) auf. Anhand der Helligkeit jedes
Nachtbildes wird die Belichtung für das nächste Bild automatisch angepasst;
deutlich fehlbelichtete Bilder werden sofort wiederholt. Sobald es hell genug
ist, schaltet das Programm von selbst zurück auf normale Aufnahmen.

Das Programm benötigt nur Python selbst sowie die Systemprogramme
"rpicam-vid"/"rpicam-still" (Kamera) und "ffmpeg" (Videos, Helligkeitsmessung).
"""

# --- Bausteine aus der Python-Standardbibliothek ----------------------------
# "import" lädt fertige Werkzeuge, die Python bereits mitbringt.
import argparse              # liest Startoptionen wie --port 8000
import base64                # entschlüsselt die Anmeldedaten des Browsers
import datetime as dt        # rechnet mit Datum und Uhrzeit
import hmac                  # sicherer Passwortvergleich
import json                  # liest/schreibt Daten im JSON-Textformat
import os                    # Zugriff auf Betriebssystemfunktionen
from pathlib import Path     # bequemer Umgang mit Datei- und Ordnerpfaden
import re                    # "reguläre Ausdrücke" = Textmuster prüfen
import subprocess            # startet andere Programme (rpicam-vid, ffmpeg)
import tempfile              # erzeugt Hilfsdateien mit eindeutigem Namen
import threading             # lässt mehrere Programmteile gleichzeitig laufen
import time                  # Pausen ("schlafen") einlegen
from http import HTTPStatus  # Namen für HTTP-Antwortcodes (200 OK, 404 ...)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # Webserver
from urllib.parse import urlparse  # zerlegt Webadressen in ihre Bestandteile

# --- Feste Einstellungen ("Konstanten") -------------------------------------
# Ordner, in dem diese Datei liegt; dort befindet sich auch der Ordner "static"
# mit den Dateien der Webseite (HTML, JavaScript, CSS).
ROOT = Path(__file__).resolve().parent

# Muster für gültige Bilddateinamen, z. B. "20260101T120000_000000Z.jpg".
# Der Name enthält die Aufnahmezeit in Weltzeit (UTC, daher das "Z").
# Weil Jahr, Monat, Tag, Stunde ... von groß nach klein angeordnet sind,
# ergibt eine alphabetische Sortierung automatisch die zeitliche Reihenfolge.
# Das Muster schützt außerdem davor, dass jemand über die Webadresse auf
# andere Dateien (z. B. "../config.json") zugreift.
NAME = re.compile(r"^\d{8}T\d{6}_\d{6}Z\.jpg$")

# Die vier Bereiche der Besucherseite, die einzeln freigegeben werden können:
#   live     = Livebild der Kamera
#   timeline = Zeitstrahl zum Durchblättern gespeicherter Bilder
#   export   = Besucher dürfen selbst ein Video aus einem Zeitraum erstellen
#   presets  = automatisch erstellte Videos ("Gestern", "Letzte 7 Tage" ...)
FEATURES = ("live", "timeline", "export", "presets")

# Werkseinstellungen, die gelten, solange noch nichts gespeichert wurde.
DEFAULTS = {
    "enabled": True,            # automatische Aufnahmen eingeschaltet?
    "interval_seconds": 60,     # Abstand zwischen zwei Aufnahmen in Sekunden
    "max_images": 1000,         # höchstens so viele Bilder aufbewahren
    "features": {name: True for name in FEATURES},  # alle Bereiche sichtbar
    "preset_fps": 10,           # Bilder pro Sekunde in den fertigen Videos
    "night_mode": True,         # nachts automatisch Langzeitbelichtungen?
    "night_max_exposure_seconds": 120,  # längste erlaubte Belichtungszeit
    "night_max_gain": 8,        # höchste Signalverstärkung (mehr = heller, aber mehr Rauschen)
    "night_threshold": 40,      # Helligkeit (0–255), unter der es als Nacht gilt
}

# --- Einstellungen der Belichtungsautomatik im Nachtmodus -------------------
# Die Belichtung wird als "Belichtungsmenge" = Belichtungszeit (µs) × Verstärkung
# gerechnet. Doppelte Menge = doppelt so viel Licht auf dem Sensor.
NIGHT_TARGET_LUMA = 110        # angestrebte mittlere Bildhelligkeit (0–255)
NIGHT_START_EXPOSURE = 4_000_000  # erste Nachtbelichtung: 4 s bei Verstärkung 1
DAY_EXPOSURE = 500_000         # braucht es weniger als 0,5 s, ist wieder Tag
NIGHT_ATTEMPTS = 3             # Aufnahmen pro Intervall, bis die Belichtung passt
NIGHT_TOLERANCE = (0.6, 1.7)   # akzeptierte Abweichung von der idealen Belichtung
# Längste Belichtungszeit (Sekunden) der bekannten Kamerasensoren laut
# Raspberry-Pi-Dokumentation. Wird automatisch erkannt und begrenzt den
# eingestellten Höchstwert, damit rpicam-still nicht mit Fehler abbricht.
SENSOR_MAX_EXPOSURE = {"ov5647": 6, "imx219": 11, "imx708": 112, "imx477": 670, "imx296": 15}

# Die vorgefertigten Videos: (interner Name, Anzeigename, Anzahl Tage).
# Jedes Video umfasst vollständige Kalendertage, die heute um Mitternacht
# (Ortszeit des Pi) enden. "Gestern" ist also der komplette gestrige Tag.
PRESETS = (("yesterday", "Gestern", 1), ("last_7_days", "Letzte 7 Tage", 7),
           ("last_30_days", "Letzte 30 Tage", 30))

# Obergrenzen für die Bildanzahl pro Video. Liegen mehr Bilder im Zeitraum,
# wird gleichmäßig ausgedünnt (z. B. nur jedes zweite Bild verwendet), damit
# der kleine Raspberry Pi nicht stundenlang rechnet.
MAX_EXPORT_FRAMES = 10000
MAX_PRESET_FRAMES = 1800


# --- Hilfsfunktionen --------------------------------------------------------

def validate_config(value):
    """Prüft eine Konfiguration auf Vollständigkeit und erlaubte Werte.

    Ist etwas falsch, wird ein Fehler ("ValueError") mit verständlicher
    Meldung ausgelöst, die später auf der Webseite angezeigt wird. Nur
    geprüfte Einstellungen werden übernommen – so kann eine fehlerhafte
    Eingabe das Programm nicht durcheinanderbringen.
    """
    # Es müssen genau die erwarteten Einträge vorhanden sein – nicht mehr, nicht weniger.
    if not isinstance(value, dict) or set(value) != set(DEFAULTS):
        raise ValueError("Ungültige Konfiguration")
    # Schalter müssen wirklich Ja/Nein (True/False) sein.
    for key in ("enabled", "night_mode"):
        if type(value[key]) is not bool:
            raise ValueError(f"{key} muss ein Boolean sein")
    # Zahlen müssen ganze Zahlen innerhalb sinnvoller Grenzen sein.
    for key, low, high in (("interval_seconds", 5, 86400), ("max_images", 1, 100000),
                           ("preset_fps", 1, 60), ("night_max_exposure_seconds", 1, 1000),
                           ("night_max_gain", 1, 16), ("night_threshold", 1, 254)):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError(f"{key} muss zwischen {low} und {high} liegen")
    # Die Freigaben müssen für jeden der vier Bereiche ein Ja/Nein enthalten.
    features = value["features"]
    if (not isinstance(features, dict) or set(features) != set(FEATURES)
            or any(type(v) is not bool for v in features.values())):
        raise ValueError("Ungültige Freigaben")
    # Eine Kopie zurückgeben, damit spätere Änderungen am Original nichts verändern.
    return {**value, "features": features.copy()}


def load_config(path):
    """Liest die gespeicherte Konfigurationsdatei (data/config.json).

    Ältere Versionen des Programms kannten noch keine Freigaben. Fehlende
    Einträge werden deshalb mit den Werkseinstellungen ergänzt, damit eine
    vorhandene Installation nach einem Update ohne Zutun weiterläuft.
    """
    stored = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(stored, dict):
        raise ValueError("Ungültige Konfiguration")
    features = stored.get("features", {})
    if not isinstance(features, dict):
        raise ValueError("Ungültige Freigaben")
    # "{**A, **B}" bedeutet: nimm alles aus A und überschreibe es mit dem aus B.
    return validate_config({**DEFAULTS, **stored, "features": {**DEFAULTS["features"], **features}})


def image_name(moment):
    """Wandelt einen Zeitpunkt in den passenden Bilddateinamen (UTC) um.

    Dadurch lassen sich Zeiträume einfach über Dateinamen-Vergleiche finden.
    """
    return moment.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ.jpg")


def parse_time(value):
    """Liest einen Zeitpunkt, den der Browser als Text schickt.

    Beispiel: "2026-01-01T12:00:00.000Z". Die Zeitzone muss enthalten sein,
    sonst wäre unklar, welche Uhrzeit gemeint ist.
    """
    if not isinstance(value, str):
        raise ValueError("Ungültiger Zeitpunkt")
    try:
        # Ältere Python-Versionen verstehen das "Z" (= UTC) nicht, daher ersetzen.
        moment = dt.datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        raise ValueError("Ungültiger Zeitpunkt") from None
    if moment.tzinfo is None:
        raise ValueError("Zeitpunkt benötigt eine Zeitzone")
    return moment


def sample(items, limit):
    """Dünnt eine Liste gleichmäßig auf höchstens "limit" Einträge aus.

    Erstes und letztes Element bleiben immer erhalten; dazwischen wird in
    gleichen Abständen ausgewählt. Beispiel: 10 Bilder, limit 4 -> Bild
    1, 4, 7 und 10.
    """
    if len(items) <= limit:
        return list(items)
    return [items[round(i * (len(items) - 1) / (limit - 1))] for i in range(limit)]


def exposure_factor(luma):
    """Um welchen Faktor muss die Belichtung wachsen, damit das Bild gut wird?

    "luma" ist die gemessene mittlere Helligkeit (0 = schwarz, 255 = weiß).
    JPEG-Helligkeiten sind nicht linear (Gammakurve ≈ 2,2): Ein halb so
    helles Bild hat nicht halb so viel Licht bekommen. Deshalb wird über die
    Gammakurve zurückgerechnet. Der Faktor ist auf 1/16 … 16 begrenzt, weil
    bei ganz schwarzen oder ganz weißen Bildern keine genaue Aussage möglich ist.
    """
    if luma >= 250:
        return 1 / 16  # überbelichtet: wie stark, lässt sich nicht messen
    luma = max(luma, 1)
    return min(max((NIGHT_TARGET_LUMA / luma) ** 2.2, 1 / 16), 16)


def split_exposure(amount, max_shutter, max_gain):
    """Teilt eine Belichtungsmenge in Belichtungszeit (µs) und Verstärkung auf.

    Bevorzugt wird eine längere Belichtungszeit, weil Verstärkung das Bild
    stärker rauschen lässt. Erst wenn die Höchstzeit erreicht ist, wird
    zusätzlich verstärkt (höchstens bis max_gain).
    """
    shutter = int(max(1, min(amount, max_shutter)))
    gain = round(min(max(amount / shutter, 1.0), max_gain), 2)
    return shutter, gain


def preset_ranges(now=None):
    """Berechnet für jedes vorgefertigte Video Beginn und Ende.

    Ergebnis: Liste aus (interner Name, Anzeigename, Beginn, Ende). Alle
    Zeiträume enden heute um 0:00 Uhr Ortszeit. "now" kann in Tests gesetzt
    werden, um ein bestimmtes Datum zu simulieren.
    """
    today = (now or dt.datetime.now().astimezone()).date()
    # combine(..., dt.time()) = Mitternacht; astimezone() ergänzt die Ortszeitzone
    # (berücksichtigt auch Sommer-/Winterzeit).
    end = dt.datetime.combine(today, dt.time()).astimezone()
    return [(key, label, dt.datetime.combine(today - dt.timedelta(days=days), dt.time()).astimezone(), end)
            for key, label, days in PRESETS]


def load_password(path):
    """Liest Benutzername und Passwort für die Konfigurationsseite.

    Die Datei (Standard: data/admin.json) sieht so aus:
        {"username": "admin", "password": "mein-geheimes-passwort"}
    "username" ist optional (Standard: "admin"). Die Datei wird bei jeder
    Anmeldung neu gelesen – ein geändertes Passwort gilt also sofort, ohne
    Neustart. Fehlt die Datei oder ist sie fehlerhaft, wird None ("nichts")
    zurückgegeben; die Konfigurationsseite bleibt dann gesperrt.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    password, username = data.get("password"), data.get("username", "admin")
    # Ein leeres Passwort zählt als "nicht eingerichtet".
    if not isinstance(password, str) or not password or not isinstance(username, str):
        return None
    return username, password


# --- Kamera -----------------------------------------------------------------

class Camera:
    """Liest fortlaufend Bilder der Kamera und hält nur das neueste bereit.

    Alle Besucher des Livebilds und die Aufnahmefunktion teilen sich dieses
    eine Bild. So läuft die Kamera nur einmal, egal wie viele Leute zusehen.
    """

    def __init__(self):
        # Eine "Condition" ist eine Art Klingel mit Schloss: Das Schloss
        # verhindert, dass zwei Programmteile gleichzeitig am Bild ändern;
        # die Klingel weckt wartende Livebild-Zuschauer, sobald ein neues
        # Bild da ist.
        self.condition = threading.Condition()
        self.frame = None        # das neueste JPEG-Bild (oder None = keins)
        self.sequence = 0        # Zähler, der bei jedem neuen Bild steigt
        self.error = "Kamera wird gestartet"  # Fehlermeldung für die Anzeige
        # Während einer Langzeitbelichtung angehalten? Dann steht hier ein
        # Dictionary mit Dauer und voraussichtlichem Ende, sonst None.
        self.paused = None
        self.process = None      # das laufende rpicam-vid (oder None)
        self.pauses = 0          # Anzahl bisheriger Pausen (Webseite verbindet danach neu)

    def pause(self, info):
        """Hält den Livestream an und gibt die Kamera frei.

        Kehrt erst zurück, wenn rpicam-vid beendet ist – danach kann ein
        anderes Programm (rpicam-still) die Kamera benutzen.
        """
        with self.condition:
            self.paused = info
            self.pauses += 1
            self.frame = None
            self.error = None
            if self.process:
                self.process.terminate()
            self.condition.notify_all()  # Zuschauer wecken, damit sie aufhören
            self.condition.wait_for(lambda: self.process is None, timeout=10)

    def resume(self):
        """Startet den Livestream nach einer Langzeitbelichtung wieder."""
        with self.condition:
            self.paused = None
            self.error = "Kamera wird gestartet"
            self.condition.notify_all()

    def run(self):
        """Endlosschleife: Kameraprogramm starten und Bilder auslesen.

        Stürzt die Kamera ab oder ist sie nicht angeschlossen, wird nach
        5 Sekunden ein neuer Versuch gestartet. Während einer Pause
        (Langzeitbelichtung) wird gewartet.
        """
        while True:
            try:
                with self.condition:
                    # Nicht starten, solange eine Langzeitbelichtung läuft.
                    self.condition.wait_for(lambda: self.paused is None)
                    # rpicam-vid liefert einen Strom aus aneinandergereihten
                    # JPEG-Bildern (MJPEG) mit 1280×720 Pixeln und 5 Bildern/s.
                    process = subprocess.Popen(
                        ["rpicam-vid", "--nopreview", "--timeout", "0", "--codec", "mjpeg",
                         "--width", "1280", "--height", "720", "--framerate", "5", "--output", "-"],
                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    )
                    self.process = process
                buffer = bytearray()  # Zwischenspeicher für noch unvollständige Bilder
                try:
                    while True:
                        # Bis zu 64 KB Daten von der Kamera lesen.
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if not chunk:
                            if self.paused is not None:
                                break  # absichtlich für eine Langzeitbelichtung beendet
                            raise RuntimeError("Kameraprozess beendet")
                        buffer.extend(chunk)
                        # Einzelne Bilder heraustrennen: Jedes JPEG beginnt mit den
                        # Bytes FF D8 und endet mit FF D9.
                        while True:
                            start = buffer.find(b"\xff\xd8")
                            if start < 0:
                                # Kein Bildanfang gefunden: alles bis auf das letzte
                                # Byte verwerfen (es könnte die Hälfte von FF D8 sein).
                                buffer[:] = buffer[-1:]
                                break
                            end = buffer.find(b"\xff\xd9", start + 2)
                            if end < 0:
                                # Bild noch nicht vollständig – auf weitere Daten warten.
                                # Schutz: Wächst der Speicher über 10 MB, stimmt etwas
                                # nicht, also leeren.
                                if len(buffer) > 10 * 1024 * 1024:
                                    buffer.clear()
                                elif start:
                                    del buffer[:start]
                                break
                            # Vollständiges Bild ausschneiden und als neuestes merken.
                            frame = bytes(buffer[start:end + 2])
                            del buffer[:end + 2]
                            with self.condition:
                                if self.paused is None:
                                    self.frame = frame
                                    self.sequence += 1
                                    self.error = None
                                    self.condition.notify_all()  # Zuschauer "anklingeln"
                finally:
                    # Egal was passiert: das Kameraprogramm sauber beenden.
                    process.terminate()
                    process.wait()
                    process.stdout.close()
                    with self.condition:
                        self.process = None
                        self.condition.notify_all()  # wartende pause() wecken
            except (OSError, RuntimeError) as exc:
                # Fehler merken (wird auf der Webseite angezeigt) und kurz warten.
                with self.condition:
                    if self.paused is None:
                        self.frame = None
                        self.error = str(exc)
                    self.condition.notify_all()
                time.sleep(5)


# --- Speicherung, Aufnahmen und Videos --------------------------------------

class Service:
    """Das "Herz" der Anwendung: Einstellungen, Bilder und Videos.

    Ordnerstruktur im Datenordner (Standard: "data/"):
        config.json      gespeicherte Einstellungen
        admin.json       Passwort für die Konfigurationsseite (selbst anlegen)
        images/          aufgenommene Einzelbilder
        presets/         automatisch erstellte Videos (Gestern, ...)
        timelapse.mp4    zuletzt von einem Besucher exportiertes Video
    """

    def __init__(self, data_dir, camera, admin_file=None):
        # Ordner anlegen, falls sie noch nicht existieren.
        self.directory = Path(data_dir).resolve()
        self.images = self.directory / "images"
        self.images.mkdir(parents=True, exist_ok=True)
        self.presets = self.directory / "presets"
        self.presets.mkdir(exist_ok=True)
        self.config_path = self.directory / "config.json"
        self.admin_file = Path(admin_file) if admin_file else self.directory / "admin.json"
        self.camera = camera
        # "Locks" (Schlösser) sorgen dafür, dass gleichzeitig laufende
        # Programmteile sich nicht gegenseitig stören:
        self.lock = threading.Lock()         # schützt die Einstellungen
        self.video_lock = threading.Lock()   # nur ein Besucher-Export gleichzeitig
        self.render_lock = threading.Lock()  # nur ein ffmpeg-Lauf gleichzeitig
        self.video_status = "Noch kein Video erstellt"
        self.preset_status = {}              # Zustand der vorgefertigten Videos
        self.capture_error = None            # letzte Fehlermeldung beim Speichern
        # Zustand des Nachtmodus: läuft er gerade, welche Belichtungsmenge
        # (µs × Verstärkung) ist für das nächste Bild geplant, und wie wurde
        # das letzte Nachtbild belichtet (für die Anzeige)?
        self.night = False
        self.night_exposure = NIGHT_START_EXPOSURE
        self.last_night = None
        self.sensor_limit = None             # erkannte Höchstbelichtung des Sensors (s)
        # "Events" sind Signale, mit denen ein wartender Programmteil vorzeitig
        # geweckt werden kann (z. B. wenn sich Einstellungen ändern).
        self.changed = threading.Event()
        self.presets_changed = threading.Event()
        # Gespeicherte Einstellungen laden. Ist die Datei beschädigt, bricht der
        # Start bewusst ab, damit keine unerwarteten Aufnahmen stattfinden.
        if self.config_path.exists():
            self.config = load_config(self.config_path)
        else:
            self.config = validate_config(DEFAULTS)

    def get_config(self):
        """Gibt eine Kopie der aktuellen Einstellungen zurück."""
        with self.lock:
            return {**self.config, "features": self.config["features"].copy()}

    def feature(self, name):
        """Ist der Bereich "name" (z. B. "live") für Besucher freigegeben?"""
        with self.lock:
            return self.config["features"][name]

    def set_config(self, value):
        """Prüft neue Einstellungen und speichert sie dauerhaft."""
        config = validate_config(value)
        with self.lock:
            # Erst in eine Hilfsdatei schreiben und dann umbenennen: So entsteht
            # bei Stromausfall nie eine halb geschriebene config.json.
            temporary = self.config_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.config_path)
            previous, self.config = self.config, config
        # Nur wenn sich Aufnahme-Einstellungen geändert haben, den Aufnahme-Teil
        # wecken (er macht dann sofort ein Bild und nutzt das neue Intervall).
        if any(previous[k] != config[k] for k in ("enabled", "interval_seconds", "max_images",
                                                   "night_mode", "night_max_exposure_seconds",
                                                   "night_max_gain", "night_threshold")):
            self.changed.set()
        # Der Video-Teil prüft, ob z. B. neu freigegebene Videos erstellt werden müssen.
        self.presets_changed.set()

    def list_images(self):
        """Alle gespeicherten Bilder, neueste zuerst."""
        return sorted((p.name for p in self.images.iterdir()
                       if NAME.fullmatch(p.name) and p.is_file()), reverse=True)

    def images_between(self, start, end):
        """Bilder von "start" (einschließlich) bis "end" (ausschließlich), älteste zuerst."""
        low, high = image_name(start), image_name(end)
        return [n for n in reversed(self.list_images()) if low <= n < high]

    def capture(self, frame=None):
        """Speichert das aktuelle Kamerabild. Gibt False zurück, wenn es keins gibt."""
        if frame is None:
            with self.camera.condition:
                frame = self.camera.frame
        if frame is None:
            return False
        name = image_name(dt.datetime.now(dt.timezone.utc))
        # Wieder erst als Hilfsdatei schreiben, dann umbenennen (keine halben Bilder).
        temporary = self.images / (name + ".tmp")
        try:
            temporary.write_bytes(frame)
            temporary.replace(self.images / name)
        finally:
            temporary.unlink(missing_ok=True)
        self.prune()
        return True

    def prune(self):
        """Löscht die ältesten Bilder, wenn die Höchstanzahl überschritten ist."""
        with self.lock:
            limit = self.config["max_images"]
        for old in self.list_images()[limit:]:
            (self.images / old).unlink(missing_ok=True)

    def capture_cycle(self, config):
        """Eine planmäßige Aufnahme – tagsüber vom Livebild, nachts lang belichtet.

        Ohne Nachtmodus wird einfach das aktuelle Livebild gespeichert. Mit
        Nachtmodus wird tagsüber vorher die Helligkeit gemessen; ist das
        Livebild zu dunkel, beginnt die Nacht und es wird sofort eine
        Langzeitbelichtung gemacht.
        """
        if not config["night_mode"]:
            self.night = False
            return self.capture()
        if not self.night:
            with self.camera.condition:
                frame = self.camera.frame
            if frame is None:
                return False
            luma = self.brightness(frame)
            if luma is None or luma >= config["night_threshold"]:
                return self.capture(frame)
            self.night = True
        return self.night_capture(config)

    def night_capture(self, config):
        """Nimmt ein lang belichtetes Nachtbild auf und regelt die Belichtung nach.

        Ist das Bild deutlich zu hell oder zu dunkel, wird es verworfen und
        sofort mit korrigierter Belichtung wiederholt (höchstens
        NIGHT_ATTEMPTS Versuche). Braucht es nur noch eine kurze Belichtung,
        ist es wieder Tag und der Nachtmodus endet.
        """
        max_seconds = min(config["night_max_exposure_seconds"], self.detect_sensor_limit())
        max_shutter, max_gain = max_seconds * 1_000_000, config["night_max_gain"]
        for attempt in range(1, NIGHT_ATTEMPTS + 1):
            shutter, gain = split_exposure(self.night_exposure, max_shutter, max_gain)
            path = self.long_exposure(shutter, gain)
            luma = self.brightness(path.read_bytes())
            self.last_night = {"time": dt.datetime.now(dt.timezone.utc).isoformat(),
                               "shutter_seconds": shutter / 1_000_000, "gain": gain,
                               "brightness": None if luma is None else round(luma)}
            if luma is None:
                return True  # Messung fehlgeschlagen: Bild behalten, Belichtung beibehalten
            used = shutter * gain
            wanted = used * exposure_factor(luma)
            if wanted < DAY_EXPOSURE:
                # So hell, dass das Livebild wieder genügt: zurück zum Tagbetrieb.
                # Ein völlig überbelichtetes Bild ist unbrauchbar und wird verworfen.
                if luma >= 250:
                    path.unlink(missing_ok=True)
                self.night = False
                self.night_exposure = NIGHT_START_EXPOSURE
                return True
            # Nicht mehr planen, als Kamera und Einstellungen erlauben.
            self.night_exposure = min(wanted, max_shutter * max_gain)
            low, high = NIGHT_TOLERANCE
            if attempt == NIGHT_ATTEMPTS or low <= self.night_exposure / used <= high:
                return True
            path.unlink(missing_ok=True)  # deutlich fehlbelichtet -> wiederholen
        return True

    def long_exposure(self, shutter, gain):
        """Macht mit rpicam-still eine Langzeitbelichtung und speichert sie.

        Der Livestream wird dafür angehalten (Hinweis auf der Webseite) und
        danach wieder gestartet. Gibt den Pfad des neuen Bildes zurück.
        """
        start = dt.datetime.now(dt.timezone.utc)
        seconds = shutter / 1_000_000
        name = image_name(start)
        temporary = self.images / (name + ".tmp")
        self.camera.pause({"seconds": round(seconds, 1),
                           "until": (start + dt.timedelta(seconds=seconds)).isoformat()})
        try:
            # --immediate: sofort aufnehmen, ohne Vorschau und ohne automatische
            # Belichtungsmessung; Belichtungszeit und Verstärkung sind fest vorgegeben.
            # Lange Belichtungen brauchen intern mehrere Sensorbilder, daher großzügiger Zeitrahmen.
            subprocess.run(["rpicam-still", "--nopreview", "--immediate", "--width", "1280",
                            "--height", "720", "--shutter", str(shutter), "--gain", f"{gain:.2f}",
                            "--denoise", "cdn_hq", "--encoding", "jpg", "--quality", "90",
                            "--output", str(temporary)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=seconds * 5 + 60)
            temporary.replace(self.images / name)
        finally:
            temporary.unlink(missing_ok=True)
            self.camera.resume()
        self.prune()
        return self.images / name

    def brightness(self, jpeg):
        """Mittlere Helligkeit (0–255) eines JPEG-Bildes; None bei Fehler.

        ffmpeg verkleinert das Bild auf 64×36 Graustufen-Pixel; deren
        Durchschnitt ist die Helligkeit. So braucht Python keine Bildbibliothek.
        """
        try:
            result = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-vf",
                                     "scale=64:36,format=gray", "-frames:v", "1", "-f", "rawvideo",
                                     "pipe:1"], input=jpeg, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, check=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        return sum(result.stdout) / len(result.stdout) if result.stdout else None

    def detect_sensor_limit(self):
        """Ermittelt einmalig die längste Belichtungszeit des Kamerasensors.

        "rpicam-still --list-cameras" nennt den Sensor (z. B. "imx708" =
        Camera Module 3). Bei unbekanntem Sensor gilt nur die Einstellung.
        """
        if self.sensor_limit is None:
            self.sensor_limit = float("inf")
            try:
                output = subprocess.run(["rpicam-still", "--list-cameras"], capture_output=True,
                                        text=True, timeout=30).stdout
            except (OSError, subprocess.SubprocessError):
                output = ""
            for sensor, limit in SENSOR_MAX_EXPOSURE.items():
                if sensor in output:
                    self.sensor_limit = limit
                    break
        return self.sensor_limit

    def night_status(self):
        """Zustand des Nachtmodus für die Konfigurationsseite."""
        return {"active": self.night, "last": self.last_night,
                "sensor_limit": None if self.sensor_limit in (None, float("inf")) else self.sensor_limit}

    def schedule(self):
        """Endlosschleife für automatische Aufnahmen im eingestellten Abstand."""
        while True:
            with self.lock:
                config = self.config.copy()
            started = time.monotonic()
            if config["enabled"]:
                try:
                    self.capture_cycle(config)
                    self.capture_error = None
                except (OSError, subprocess.SubprocessError) as exc:
                    # z. B. Speicher voll: Fehler merken, im nächsten Intervall erneut versuchen.
                    self.capture_error = str(exc)
            # Warten bis zum nächsten Intervall – oder früher, wenn sich die
            # Einstellungen ändern. Die Dauer einer Langzeitbelichtung zählt mit.
            self.changed.wait(max(0, config["interval_seconds"] - (time.monotonic() - started)))
            self.changed.clear()

    def make_video(self, start, end, fps):
        """Startet einen Besucher-Export für den Zeitraum start bis end.

        Die Prüfungen laufen sofort (damit Fehler direkt gemeldet werden), die
        eigentliche Videoerstellung im Hintergrund, weil sie lange dauern kann.
        """
        start, end = parse_time(start), parse_time(end)
        if start >= end:
            raise ValueError("Der Beginn muss vor dem Ende liegen")
        if type(fps) is not int or not 1 <= fps <= 60:
            raise ValueError("fps muss zwischen 1 und 60 liegen")
        names = self.images_between(start, end)
        if not names:
            raise ValueError("Im gewählten Zeitraum gibt es keine Bilder")
        # acquire(blocking=False) = "Schloss nehmen, aber nicht warten":
        # Läuft bereits ein Export, wird sofort abgelehnt.
        if not self.video_lock.acquire(blocking=False):
            raise ValueError("Ein Video wird bereits erstellt")
        self.video_status = "Video wird erstellt"
        threading.Thread(target=self._render_video, args=(sample(names, MAX_EXPORT_FRAMES), fps),
                         daemon=True).start()

    def _render_video(self, names, fps):
        """Hintergrundteil des Besucher-Exports (siehe make_video)."""
        try:
            self.render(names, fps, self.directory / "timelapse.mp4")
            self.video_status = "Video fertig"
        except (OSError, subprocess.SubprocessError):
            self.video_status = "Videoerstellung fehlgeschlagen (ffmpeg und Bilder prüfen)"
        finally:
            self.video_lock.release()  # Schloss wieder freigeben für den nächsten Export

    def render(self, names, fps, target):
        """Erstellt mit ffmpeg aus den Bildern "names" ein MP4-Video "target".

        Es läuft immer nur ein ffmpeg gleichzeitig (render_lock), um den
        Raspberry Pi nicht zu überlasten. Wer später kommt, wartet.
        """
        manifest = None
        # Video zunächst unter einem Hilfsnamen erstellen, damit Besucher nie
        # ein halb fertiges Video herunterladen.
        output = target.with_name(target.stem + ".tmp.mp4")
        try:
            with self.render_lock:
                # ffmpeg bekommt eine Textdatei ("Manifest") mit der Bildliste und
                # der Anzeigedauer jedes Bildes (1/fps Sekunden).
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".txt",
                                                 dir=self.directory, delete=False) as file:
                    manifest = Path(file.name)
                    for name in names:
                        # Paths are generated internally; escape apostrophes for ffmpeg's concat parser.
                        path = str(self.images / name).replace("'", "'\\''")
                        file.write(f"file '{path}'\nduration {1 / fps:.9f}\n")
                    # ffmpeg-Eigenheit: Das letzte Bild muss nochmals genannt
                    # werden, damit seine Anzeigedauer berücksichtigt wird.
                    file.write(f"file '{path}'\n")
                subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "concat",
                                "-safe", "0", "-i", str(manifest), "-vf", f"fps={fps},format=yuv420p",
                                "-movflags", "+faststart", str(output)],
                               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                output.replace(target)  # fertiges Video an seinen Platz schieben
        finally:
            # Aufräumen: Hilfsdateien in jedem Fall löschen.
            if manifest:
                manifest.unlink(missing_ok=True)
            output.unlink(missing_ok=True)

    def update_presets(self, now=None):
        """Erstellt die vorgefertigten Videos neu, wenn sie veraltet sind.

        Zu jedem Video wird eine kleine Infodatei (z. B. presets/yesterday.json)
        gespeichert, die Zeitraum, Bildrate und Bildanzahl festhält. Stimmt sie
        mit dem aktuellen Zeitraum überein, ist das Video aktuell und wird nicht
        erneut berechnet. Neu erstellt wird also nur einmal pro Tag (nach
        Mitternacht) oder wenn sich die Bildrate ändert.
        """
        config = self.get_config()
        if not config["features"]["presets"]:
            return  # Bereich ausgeblendet -> keine Rechenzeit verschwenden
        for key, label, start, end in preset_ranges(now):
            meta_path = self.presets / f"{key}.json"
            video = self.presets / f"{key}.mp4"
            stamp = {"start": start.isoformat(), "end": end.isoformat(), "fps": config["preset_fps"]}
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = None  # Infodatei fehlt oder ist beschädigt -> neu erstellen
            # Bereits aktuell? Dann nichts tun. (frames == 0 bedeutet: es gab
            # keine Bilder im Zeitraum, daher existiert absichtlich kein Video.)
            if isinstance(meta, dict) and all(meta.get(k) == v for k, v in stamp.items()) \
                    and (meta.get("frames") == 0 or video.is_file()):
                self.preset_status[key] = meta
                continue
            names = sample(self.images_between(start, end), MAX_PRESET_FRAMES)
            self.preset_status[key] = {**stamp, "frames": None}  # None = "wird erstellt"
            try:
                if names:
                    self.render(names, config["preset_fps"], video)
                else:
                    video.unlink(missing_ok=True)  # altes Video eines früheren Tages entfernen
                meta = {**stamp, "frames": len(names)}
                meta_path.write_text(json.dumps(meta) + "\n", encoding="utf-8")
                self.preset_status[key] = meta
            except (OSError, subprocess.SubprocessError):
                self.preset_status[key] = {**stamp, "frames": None, "error": True}

    def preset_list(self):
        """Übersicht der vorgefertigten Videos für die Besucherseite.

        Zustand ("state"): ready = Video verfügbar, empty = keine Bilder im
        Zeitraum, pending = wird gerade erstellt, error = Erstellung fehlgeschlagen.
        """
        result = []
        for key, label, start, end in preset_ranges():
            meta = self.preset_status.get(key) or {}
            current = meta.get("start") == start.isoformat() and meta.get("end") == end.isoformat()
            if meta.get("error"):
                state = "error"
            elif not current or meta.get("frames") is None:
                state = "pending"
            else:
                state = "ready" if meta["frames"] else "empty"
            result.append({"id": key, "label": label, "start": start.isoformat(),
                           "end": end.isoformat(), "state": state})
        return result

    def preset_worker(self):
        """Endlosschleife: jede Minute (oder nach Einstellungsänderung) prüfen."""
        while True:
            self.update_presets()
            self.presets_changed.wait(60)
            self.presets_changed.clear()


# --- Webserver --------------------------------------------------------------

# Webadressen der vorgefertigten Videos, z. B. "/videos/yesterday.mp4".
PRESET_PATH = re.compile(r"^/videos/(%s)\.mp4$" % "|".join(key for key, _, _ in PRESETS))
# Dateien der Webseite: Webadresse -> (Dateiname im Ordner static, Dateityp).
STATIC = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css"), "/admin": ("admin.html", "text/html"),
          "/admin.js": ("admin.js", "text/javascript")}
# Diese Adressen gehören zur Konfiguration und verlangen eine Anmeldung.
ADMIN_PATHS = ("/admin", "/admin.js", "/api/config")


def handler_for(service):
    """Baut die "Bedienungsanleitung" des Webservers für jede Anfrage.

    Der Browser fragt Adressen an (z. B. "/stream.mjpg"); die Methoden
    do_GET (Daten abrufen) und do_POST (Daten senden) entscheiden, was
    zurückgeschickt wird.
    """
    class Handler(BaseHTTPRequestHandler):
        def authorized(self):
            """Prüft die Anmeldung für die Konfiguration (HTTP-Basic-Auth).

            Der Browser zeigt dafür ein eigenes Anmeldefenster und schickt
            Benutzername und Passwort bei jeder weiteren Anfrage mit.
            Gibt True zurück, wenn alles stimmt; andernfalls wird direkt eine
            Fehlerantwort gesendet und False zurückgegeben.
            """
            credentials = load_password(service.admin_file)
            if credentials is None:
                # Ohne hinterlegtes Passwort bleibt die Konfiguration komplett gesperrt.
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE,
                                "Kein Admin-Passwort konfiguriert (siehe README)")
                return False
            # Der Browser sendet "Basic <Base64-kodiert benutzer:passwort>".
            header = self.headers.get("Authorization", "")
            supplied = b""
            if header[:6].lower() == "basic ":
                try:
                    supplied = base64.b64decode(header[6:].strip(), validate=True)
                except ValueError:
                    pass
            expected = f"{credentials[0]}:{credentials[1]}".encode("utf-8")
            # compare_digest vergleicht in immer gleicher Zeit – so kann ein
            # Angreifer nicht an der Antwortzeit ablesen, wie viele Zeichen stimmen.
            if hmac.compare_digest(supplied, expected):
                return True
            if header:
                # Falsches Passwort: 1 Sekunde Pause bremst massenhaftes Durchprobieren.
                time.sleep(1)
            # Antwort 401 lässt den Browser das Anmeldefenster anzeigen.
            self.send_response(HTTPStatus.UNAUTHORIZED)
            self.send_header("WWW-Authenticate", 'Basic realm="RaspiWebcam Konfiguration", charset="UTF-8"')
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return False

        def send_bytes(self, status, content_type, data, headers=None):
            """Schickt eine kleine, fertige Antwort an den Browser."""
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")  # nicht zwischenspeichern
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def json_response(self, value, status=HTTPStatus.OK):
            """Schickt Daten im JSON-Format (wird vom JavaScript der Seite gelesen)."""
            self.send_bytes(status, "application/json; charset=utf-8",
                            json.dumps(value).encode("utf-8"))

        def do_GET(self):
            """Beantwortet Abrufe. Gesperrte Bereiche antworten mit 404 (nicht gefunden).

            Wichtig: Die Freigaben werden hier auf dem Server geprüft und nicht
            nur auf der Webseite ausgeblendet. Auch wer die Adressen kennt,
            kommt also nicht an ausgeblendete Inhalte.
            """
            path = urlparse(self.path).path
            if path in ADMIN_PATHS and not self.authorized():
                return
            features = service.get_config()["features"]
            preset = PRESET_PATH.fullmatch(path)
            if path == "/api/status":
                # Öffentlicher Status: verrät nur, was zu den freigegebenen Bereichen gehört.
                result = {"features": features}
                with service.camera.condition:
                    camera_error, paused = service.camera.error, service.camera.paused
                    pauses = service.camera.pauses
                if features["live"]:
                    result["camera_error"] = camera_error
                    # Läuft eine Langzeitbelichtung, ist das Livebild bis "until" gesperrt.
                    # "exposures" zählt die Belichtungen, damit die Seite auch nach
                    # einer kurzen, zwischen zwei Abfragen verpassten Pause neu verbindet.
                    result["exposure"] = paused
                    result["exposures"] = pauses
                    result["night"] = service.night
                if features["export"]:
                    result["video_status"] = service.video_status
                if features["presets"]:
                    result["presets"] = service.preset_list()
                self.json_response(result)
            elif path == "/api/config":
                # Vollständige Einstellungen und Fehlerdetails – nur nach Anmeldung.
                with service.camera.condition:
                    camera_error, paused = service.camera.error, service.camera.paused
                self.json_response({"config": service.get_config(), "camera_error": camera_error,
                                    "capture_error": service.capture_error, "exposure": paused,
                                    "night": service.night_status()})
            elif path == "/api/images" and features["timeline"]:
                self.json_response(service.list_images())
            elif path == "/stream.mjpg" and features["live"]:
                self.stream()
            elif path.startswith("/images/") and NAME.fullmatch(path[8:]) and features["timeline"]:
                self.send_file(service.images / path[8:], "image/jpeg")
            elif path == "/timelapse.mp4" and features["export"]:
                self.send_file(service.directory / "timelapse.mp4", "video/mp4")
            elif preset and features["presets"]:
                self.send_file(service.presets / f"{preset.group(1)}.mp4", "video/mp4")
            elif path in STATIC:
                name, content_type = STATIC[path]
                self.send_file(ROOT / "static" / name, content_type + "; charset=utf-8")
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def send_file(self, path, content_type):
            """Schickt eine Datei in Stücken (auch große Videos ohne viel Speicher)."""
            try:
                # Stream files rather than buffering potentially large videos.
                with path.open("rb") as file:
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(os.fstat(file.fileno()).st_size))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    if path.suffix == ".html":
                        # Seiten immer frisch laden (wichtig nach Freigabe-Änderungen).
                        self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    while chunk := file.read(65536):
                        self.wfile.write(chunk)
            except FileNotFoundError:
                self.send_error(HTTPStatus.NOT_FOUND)

        def stream(self):
            """Livebild: schickt fortlaufend jedes neue Kamerabild (MJPEG-Stream).

            Der Browser ersetzt das angezeigte Bild jeweils durch das nächste;
            so entsteht ein flüssiges Bewegtbild.
            """
            with service.camera.condition:
                if service.camera.paused is not None:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE,
                                    "Langzeitbelichtung läuft, Livebild vorübergehend gesperrt")
                    return
                if service.camera.frame is None:
                    self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, "Kamera nicht verfügbar")
                    return
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            sequence = -1  # Nummer des zuletzt gesendeten Bildes
            try:
                while True:
                    # Warten, bis die Kamera "klingelt" (neues Bild oder Beginn einer
                    # Langzeitbelichtung), höchstens 15 s.
                    with service.camera.condition:
                        service.camera.condition.wait_for(
                            lambda: service.camera.paused is not None or (
                                service.camera.sequence != sequence and service.camera.frame is not None),
                            timeout=15)
                        frame = service.camera.frame
                        current = service.camera.sequence
                    # Kein neues Bild in 15 s (Kamera ausgefallen) oder Langzeitbelichtung
                    # (Bild ist dann None) -> Verbindung beenden.
                    if frame is None or current == sequence:
                        break
                    # Auch wenn das Livebild später ausgeblendet wird: laufende
                    # Übertragungen beenden.
                    if not service.feature("live"):
                        break
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                     + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                    sequence = current
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass  # Zuschauer hat die Seite geschlossen – kein Fehler.

        def do_POST(self):
            """Nimmt Daten vom Browser entgegen (Einstellungen speichern, Export starten)."""
            # Schutz vor fremden Webseiten, die im Hintergrund Anfragen an den Pi
            # schicken wollen: Die Herkunft ("Origin") muss diese Seite selbst sein.
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host"):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                return
            path = urlparse(self.path).path
            if path == "/api/config" and not self.authorized():
                return
            if path == "/api/timelapse" and not service.feature("export"):
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            try:
                # Größe begrenzen (max. 1 MB), damit niemand den Speicher füllt.
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1024 * 1024:
                    raise ValueError("Ungültige Anfragegröße")
                data = json.loads(self.rfile.read(length))
                if path == "/api/config":
                    service.set_config(data)
                elif path == "/api/timelapse":
                    if not isinstance(data, dict):
                        raise ValueError("Ungültige Anfrage")
                    service.make_video(data.get("start"), data.get("end"), data.get("fps"))
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
                    return
                self.json_response({"ok": True})
            except (ValueError, UnicodeDecodeError) as exc:
                # Verständliche Fehlermeldung an die Webseite zurückgeben.
                self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    return Handler


# --- Programmstart ----------------------------------------------------------

def main():
    """Liest die Startoptionen, startet alle Programmteile und den Webserver."""
    parser = argparse.ArgumentParser(description="Raspberry Pi Webcam")
    parser.add_argument("--host", default="127.0.0.1",
                        help="Netzwerkadresse (0.0.0.0 = aus dem ganzen Netz erreichbar)")
    parser.add_argument("--port", type=int, default=8000, help="Port des Webservers")
    parser.add_argument("--data-dir", default="data", help="Ordner für Bilder, Videos und Einstellungen")
    parser.add_argument("--admin-file", help="JSON-Datei mit dem Admin-Passwort "
                        "(Standard: <data-dir>/admin.json)")
    args = parser.parse_args()
    camera = Camera()
    service = Service(args.data_dir, camera, args.admin_file)
    server = ThreadingHTTPServer((args.host, args.port), handler_for(service))
    server.daemon_threads = True
    # Die drei Hintergrund-Programmteile starten ("daemon" = enden mit dem Programm).
    threading.Thread(target=camera.run, daemon=True).start()
    threading.Thread(target=service.schedule, daemon=True).start()
    threading.Thread(target=service.preset_worker, daemon=True).start()
    if load_password(service.admin_file) is None:
        print(f"Hinweis: Konfiguration gesperrt, bis ein Passwort in {service.admin_file} "
              "hinterlegt ist.", flush=True)
    print(f"Webcam: http://{args.host}:{args.port}/", flush=True)
    try:
        server.serve_forever()  # Anfragen beantworten, bis Strg+C gedrückt wird
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# Nur wenn diese Datei direkt gestartet wird (python3 webcam.py), main() ausführen.
if __name__ == "__main__":
    main()
