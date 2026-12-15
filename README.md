# RaspiWebcam

Eine schlanke Webcam für Raspberry Pi OS mit Livebild, zeitgesteuerten
Einzelbildern, chronologischer Historie und Zeitraffer-Export. Der Kameraprozess
liefert einen gemeinsamen MJPEG-Stream; im Arbeitsspeicher wird nur das neueste
Bild vorgehalten. Python benötigt keine zusätzlichen Pakete.

## Ansichten

Die Screenshots zeigen die Anwendung ohne angeschlossene Kamera:
[Desktop](docs/screenshots/desktop.png) · [Mobil](docs/screenshots/mobil.png).

## Voraussetzungen

- Raspberry Pi mit angeschlossenem Kameramodul und aktuellem Raspberry Pi OS
- Python 3.8 oder neuer, `rpicam-vid` (Raspberry Pi OS Bookworm oder neuer) und
  `ffmpeg`
- Ausreichend freier Speicherplatz für Bilder und Video

Installation der Systempakete und Kameraprüfung:

```sh
sudo apt update
sudo apt install python3 rpicam-apps ffmpeg
rpicam-hello --list-cameras
```

Je nach Raspberry-Pi-OS-Version kann das Paket mit den `rpicam-*`-Programmen
anders heißen. Die Anwendung benötigt ausdrücklich `rpicam-vid`; ältere
`libcamera-vid`-Installationen werden nicht automatisch verwendet.

## Start

Im Projektverzeichnis:

```sh
python3 webcam.py
```

Anschließend `http://127.0.0.1:8000/` auf dem Pi öffnen. Der Stream ist unter
`http://127.0.0.1:8000/stream.mjpg` erreichbar. Für den Zugriff aus einem
vertrauenswürdigen lokalen Netz:

```sh
python3 webcam.py --host 0.0.0.0 --port 8000 --data-dir /pfad/zum/datenspeicher
```

Auf anderen Geräten die IP-Adresse des Pi statt `0.0.0.0` verwenden. Der
Prozess muss den Datenspeicher beschreiben können. Beenden mit `Strg+C`.

**Sicherheit:** Die Anwendung bietet weder Anmeldung noch TLS. Nur lokal oder
in einem vertrauenswürdigen, durch Firewall geschützten Netz betreiben; nicht
direkt im Internet veröffentlichen. Für externen Zugriff einen entsprechend
abgesicherten Zugang mit Authentifizierung und TLS vorschalten. Jeder berechtigte
Netzwerknutzer kann sonst Bilder ansehen und Einstellungen ändern.

## Bedienung

1. Auf der Weboberfläche automatische Aufnahmen aktivieren und Intervall
   (5–86400 Sekunden) sowie maximale Bildanzahl einstellen. Das erste Bild wird
   beim Start bzw. nach einer Einstellungsänderung aufgenommen, sofern die
   Kamera bereits ein Bild liefert; danach gilt das eingestellte Intervall.
2. Unter „Historie“ erscheinen die Bilder absteigend nach Aufnahmezeit. Ein
   Klick öffnet das Original; mit „Aktualisieren“ werden neue Aufnahmen geladen.
   Die Anzeige verwendet die lokale Zeitzone des Browsers.
3. Gewünschte Bilder markieren, Bildrate (1–60 Bilder/s) eingeben und
   „Zeitraffer erstellen“ wählen. Das Ergebnis wird chronologisch sortiert und
   kann nach Abschluss über den angezeigten Link geöffnet werden. Es wird jeweils
   nur ein Video gleichzeitig erstellt; ein erfolgreicher Export ersetzt den
   vorherigen. Bei laufender Aufnahme kann die Aufbewahrungsgrenze ältere Bilder
   löschen; fehlen ausgewählte Bilder beim Export, muss die Auswahl erneuert werden.

Standardmäßig liegen Konfiguration, JPEG-Dateien und `timelapse.mp4` im Ordner
`data/`. Die Bilddateinamen enthalten die Aufnahmezeit in UTC. Nach jeder
Aufnahme werden die ältesten Bilder über der eingestellten Grenze gelöscht.
Ein niedrigeres Limit wird daher bei der nächsten erfolgreichen Aufnahme
wirksam. Es gibt keine automatische Größenbegrenzung für das Video oder
Speicherplatzüberwachung; freien Speicher regelmäßig prüfen und den Datenordner
bei Bedarf sichern.

Der Kameradienst startet `rpicam-vid` mit 1280 × 720 Pixeln und 5 Bildern/s
und versucht bei einem Fehler erneut zu starten. Die Statusanzeige meldet
Kamera-, Aufnahme- und Exportfehler; bei Speicherfehlern wird die Aufnahme im
nächsten Intervall erneut versucht. Eine beschädigte Konfigurationsdatei
verhindert den Start, damit keine unerwarteten Aufnahmen aktiviert werden.
Prüfe bei Problemen Kameraverbindung, Berechtigungen,
`rpicam-hello --list-cameras`, `ffmpeg` und den freien Speicherplatz.

## Entwicklung und Tests

`webcam.py` enthält den austauschbaren Kameradienst, die Speicherung und die
HTTP-API; `static/` enthält die Oberfläche. Die API stellt `/api/status`,
`/api/images`, `/api/config` und `/api/timelapse` bereit. Neue Kameraquellen
können ein aktuelles JPEG über die `Camera`-Schnittstelle bereitstellen.

```sh
python3 -m unittest discover -s tests -v
```

Die Tests simulieren Kamera und Videoencoder und ersetzen keinen Praxistest auf
einem Raspberry Pi mit angeschlossener Kamera und installiertem ffmpeg.

## Änderungshistorie

- Erste Version: gemeinsamer Live-MJPEG-Stream, konfigurierbare Aufnahmen mit
  Aufbewahrungsgrenze, Historie, Zeitraffer-Export und Weboberfläche.
