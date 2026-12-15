# RaspiWebcam

Eine schlanke Webcam für Raspberry Pi OS mit Livebild, zeitgesteuerten
Einzelbildern, Zeitstrahl, Zeitraffer-Export und automatisch erstellten Videos
(Gestern, Letzte 7 Tage, Letzte 30 Tage). Nachts entstehen automatisch echte
Langzeitbelichtungen (bis zu mehreren Minuten). Welche Bereiche Besucher sehen, wird
auf einer passwortgeschützten Konfigurationsseite festgelegt. Der Kameraprozess
liefert einen gemeinsamen MJPEG-Stream; im Arbeitsspeicher wird nur das neueste
Bild vorgehalten. Python benötigt keine zusätzlichen Pakete.

## Ansichten

**Besucherseite während einer nächtlichen Langzeitbelichtung** – das Livebild
ist gesperrt, ein Hinweis nennt Dauer und voraussichtliches Ende:

![Besucherseite im Nachtmodus](docs/screenshots/nachtmodus.png)

**Konfiguration** mit Nachtmodus-Einstellungen und Zustand der letzten
Nachtaufnahme:

![Konfigurationsseite](docs/screenshots/konfiguration.png)

Weitere Ansichten: [Besucherseite tagsüber](docs/screenshots/desktop.png)
(simulierte Kamera) · [Mobil](docs/screenshots/mobil.png) (ältere Version ohne Kamera).

## Voraussetzungen

- Raspberry Pi mit angeschlossenem Kameramodul und aktuellem Raspberry Pi OS
- Python 3.8 oder neuer, `rpicam-vid` und `rpicam-still` (Raspberry Pi OS
  Bookworm oder neuer) sowie `ffmpeg`
- Ausreichend freier Speicherplatz für Bilder und Video

Installation der Systempakete und Kameraprüfung:

```sh
sudo apt update
sudo apt install python3 rpicam-apps ffmpeg
rpicam-hello --list-cameras
```

Je nach Raspberry-Pi-OS-Version kann das Paket mit den `rpicam-*`-Programmen
anders heißen. Die Anwendung benötigt ausdrücklich `rpicam-vid`/`rpicam-still`; ältere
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

## Konfigurationsseite und Passwort

Die Einstellungen liegen unter `http://<pi>:8000/admin` (Link „Konfiguration“
unten auf der Besucherseite). Die Seite ist erst nutzbar, wenn ein Passwort in
der Datei `data/admin.json` hinterlegt ist:

```json
{"username": "admin", "password": "ein-langes-geheimes-passwort"}
```

`username` ist optional (Standard `admin`). Ein anderer Speicherort lässt sich
mit `--admin-file /pfad/admin.json` angeben. Die Datei wird bei jeder Anmeldung
neu gelesen; Passwortänderungen gelten sofort. Ohne gültige Datei bleibt die
Konfiguration gesperrt. Die Datei sollte nur für den Benutzer lesbar sein, unter
dem die Anwendung läuft (`chmod 600 data/admin.json`).

Auf der Konfigurationsseite lässt sich festlegen, welche Bereiche Besucher sehen:

1. **Livebild** – laufender Kamerastrom
2. **Zeitstrahl** – per Schieberegler durch gespeicherte Bilder blättern
3. **Videoexport** – Besucher erstellen ein Zeitraffervideo aus einem
   selbst gewählten Zeitraum
4. **Fertige Videos** – automatisch erstellte Zeitraffer für „Gestern“,
   „Letzte 7 Tage“ und „Letzte 30 Tage“ (Bildrate einstellbar)

Ausgeblendete Bereiche sind auch serverseitig gesperrt (HTTP 404), nicht nur
unsichtbar. Standardmäßig sind alle Bereiche sichtbar; bestehende
Konfigurationen älterer Versionen werden automatisch ergänzt.

**Sicherheit:** Die Anmeldung nutzt HTTP-Basic-Auth ohne Verschlüsselung (kein
TLS); das Passwort wird im lokalen Netz daher lesbar übertragen. Nur lokal oder
in einem vertrauenswürdigen, durch Firewall geschützten Netz betreiben; nicht
direkt im Internet veröffentlichen. Für externen Zugriff einen abgesicherten
Zugang mit TLS (z. B. Reverse-Proxy oder VPN) vorschalten. Freigegebene Bereiche
der Besucherseite sind ohne Anmeldung für jeden im Netz erreichbar.

## Nachtmodus (Langzeitbelichtung)

Das Livebild läuft mit 5 Bildern/s; jedes Bild kann daher höchstens 1/5 s
belichtet werden – nachts viel zu wenig. Ist der Nachtmodus eingeschaltet
(Standard), passiert Folgendes automatisch:

1. **Nacht erkennen:** Vor jeder planmäßigen Aufnahme misst `ffmpeg` die
   mittlere Helligkeit (0–255) des Livebilds. Liegt sie unter dem Schwellwert
   „Nacht unter Helligkeit“ (Standard 40), beginnt der Nachtbetrieb.
2. **Lang belichten:** Der Livestream wird angehalten (die Kamera kann nur von
   einem Programm gleichzeitig genutzt werden) und `rpicam-still` nimmt ein
   Bild mit fester, langer Belichtungszeit auf. Besucher sehen währenddessen
   statt des Livebilds einen Hinweis mit Dauer und voraussichtlichem Ende;
   `/stream.mjpg` antwortet mit HTTP 503. Danach läuft das Livebild bis zur
   nächsten Aufnahme wieder.
3. **Belichtung regeln:** Die Helligkeit jedes Nachtbildes wird gemessen und
   die Belichtung für das nächste Bild so angepasst, dass eine mittlere
   Helligkeit von etwa 110 erreicht wird. Zuerst wird die Belichtungszeit
   verlängert (bis „Längste Belichtung“), erst danach verstärkt (bis „Höchste
   Verstärkung“), weil Verstärkung mehr Bildrauschen erzeugt. Deutlich zu
   dunkle oder zu helle Bilder werden verworfen und sofort mit korrigierter
   Belichtung wiederholt (höchstens 3 Versuche pro Intervall). Die erste
   Nachtaufnahme beginnt mit 4 s.
4. **Tag erkennen:** Reicht rechnerisch eine Belichtung unter 0,5 s, endet der
   Nachtbetrieb und es werden wieder Bilder aus dem Livebild gespeichert.

Die längste mögliche Belichtungszeit hängt vom Kameramodul ab. Der Sensor
wird mit `rpicam-still --list-cameras` erkannt und begrenzt die Einstellung
automatisch:

| Kameramodul | Sensor | max. Belichtung |
|---|---|---|
| Camera Module v1 | ov5647 | 6 s |
| Camera Module v2 | imx219 | 11 s |
| Camera Module 3 | imx708 | 112 s |
| HQ Camera | imx477 | 670 s |
| Global Shutter Camera | imx296 | 15 s |

Hinweise: Eine Langzeitbelichtung dauert in der Praxis etwas länger als die
Belichtungszeit selbst. Das Aufnahmeintervall wird ab Beginn einer Aufnahme
gerechnet; ist eine Belichtung länger als das Intervall, folgen die Nachtbilder
direkt aufeinander. Die Kamera sollte nachts ruhig montiert sein, sonst
verwackeln die Bilder. Für Schwellwert und Höchstwerte ggf. etwas
experimentieren – der Zustand der letzten Nachtaufnahme (Belichtungszeit,
Verstärkung, Helligkeit) wird auf der Konfigurationsseite angezeigt.

## Bedienung

1. Auf der Konfigurationsseite automatische Aufnahmen aktivieren und Intervall
   (5–86400 Sekunden) sowie maximale Bildanzahl einstellen. Das erste Bild wird
   beim Start bzw. nach einer Einstellungsänderung aufgenommen, sofern die
   Kamera bereits ein Bild liefert; danach gilt das eingestellte Intervall.
2. Im „Zeitstrahl“ mit Regler oder Pfeiltasten durch die Bilder blättern. Ein
   Klick öffnet das Original; mit „Aktualisieren“ werden neue Aufnahmen geladen.
   Die Anzeige verwendet die lokale Zeitzone des Browsers.
3. Unter „Video exportieren“ Beginn und Ende (einschließlich) sowie die Bildrate
   (1–60 Bilder/s) wählen und „Zeitraffer erstellen“ klicken. Mit „Als Beginn/
   Ende für Export“ lässt sich das Zeitstrahl-Bild übernehmen. Liegen mehr als
   10 000 Bilder im Zeitraum, wird gleichmäßig ausgedünnt. Es wird jeweils nur
   ein Export gleichzeitig erstellt; ein erfolgreicher Export ersetzt den vorherigen.
4. „Fertige Zeitraffer“ werden einmal täglich nach Mitternacht (Ortszeit des Pi)
   für vollständige Kalendertage neu erstellt (höchstens 1800 Bilder je Video).
   Alle Videos werden nacheinander berechnet, um den Pi nicht zu überlasten.

Standardmäßig liegen Konfiguration, Passwortdatei, JPEG-Dateien (`images/`),
`timelapse.mp4` und die fertigen Videos (`presets/`) im Ordner `data/`. Die Bilddateinamen enthalten die Aufnahmezeit in UTC. Nach jeder
Aufnahme werden die ältesten Bilder über der eingestellten Grenze gelöscht.
Ein niedrigeres Limit wird daher bei der nächsten erfolgreichen Aufnahme
wirksam. Es gibt keine automatische Größenbegrenzung für das Video oder
Speicherplatzüberwachung; freien Speicher regelmäßig prüfen und den Datenordner
bei Bedarf sichern.

Der Kameradienst startet `rpicam-vid` mit 1280 × 720 Pixeln und 5 Bildern/s
und versucht bei einem Fehler erneut zu starten. Nachtbilder werden mit
`rpicam-still` in derselben Auflösung aufgenommen, damit Zeitraffer einheitlich
bleiben. Die Statusanzeige meldet
Kamera-, Aufnahme- und Exportfehler; bei Speicherfehlern wird die Aufnahme im
nächsten Intervall erneut versucht. Eine beschädigte Konfigurationsdatei
verhindert den Start, damit keine unerwarteten Aufnahmen aktiviert werden.
Prüfe bei Problemen Kameraverbindung, Berechtigungen,
`rpicam-hello --list-cameras`, `ffmpeg` und den freien Speicherplatz.

## Entwicklung und Tests

`webcam.py` enthält den austauschbaren Kameradienst, die Speicherung und die
HTTP-API; `static/` enthält Besucherseite (`index.html`, `app.js`) und
Konfigurationsseite (`admin.html`, `admin.js`). Die API stellt `/api/status`,
`/api/images`, `/api/config` (nur mit Anmeldung) und `/api/timelapse` bereit;
fertige Videos liegen unter `/videos/<name>.mp4`. Der Code ist ausführlich auf
Deutsch kommentiert. Neue Kameraquellen
können ein aktuelles JPEG über die `Camera`-Schnittstelle bereitstellen.

```sh
python3 -m unittest discover -s tests -v
```

Die Tests simulieren Kamera und Videoencoder und ersetzen keinen Praxistest auf
einem Raspberry Pi mit angeschlossener Kamera und installiertem ffmpeg.

## Änderungshistorie

- Nachtmodus: automatische Langzeitbelichtungen mit `rpicam-still`,
  Belichtungsregelung anhand der Bildhelligkeit, Sensorerkennung, gesperrtes
  Livebild mit Hinweis während der Belichtung.
- Sichtbarkeit von Livebild, Zeitstrahl, Export und fertigen Videos
  konfigurierbar; passwortgeschützte Konfigurationsseite (`data/admin.json`);
  Export über Zeitraum statt Einzelauswahl; automatische Videos für Gestern,
  letzte 7 und 30 Tage; ausführliche Code-Kommentare.
- Erste Version: gemeinsamer Live-MJPEG-Stream, konfigurierbare Aufnahmen mit
  Aufbewahrungsgrenze, Historie, Zeitraffer-Export und Weboberfläche.
