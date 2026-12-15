// Skript der Konfigurationsseite (admin.html).
// Lädt die aktuellen Einstellungen in das Formular und speichert Änderungen.
// Die Anmeldung übernimmt der Browser: Er schickt das einmal eingegebene
// Passwort automatisch bei jeder Anfrage mit.
"use strict";

const $ = id => document.getElementById(id);
// Die vier Bereiche der Besucherseite; die Checkboxen heißen "feature-<Name>".
const FEATURES = ["live", "timeline", "export", "presets"];

// Anfrage an den Server (GET ohne "data", POST mit "data"); siehe app.js.
async function request(path, data) {
  // Volle Adresse ohne evtl. in der Adresszeile eingetippte Zugangsdaten
  // (z. B. http://admin:passwort@pi/...), sonst verweigert der Browser die Anfrage.
  const url = new URL(path, location.origin);
  const response = await fetch(url, data === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
  });
  if (!response.ok) {
    let message = response.statusText;
    try { message = (await response.json()).error || message; } catch (_) {}
    throw new Error(message);
  }
  return response.json();
}

// Zustand des Nachtmodus anzeigen: aktiv?, letzte Belichtung, Sensorgrenze.
function showNight(night) {
  const parts = [night.active ? "Nacht – Langzeitbelichtung aktiv." : "Tagbetrieb."];
  if (night.last) {
    const last = night.last;
    parts.push(`Letztes Nachtbild ${new Date(last.time).toLocaleString()}: ${last.shutter_seconds} s, ` +
      `Verstärkung ${last.gain}` + (last.brightness === null ? "" : `, Helligkeit ${last.brightness}`) + ".");
  }
  if (night.sensor_limit) parts.push(`Sensor erlaubt höchstens ${night.sensor_limit} s.`);
  $("night-status").textContent = parts.join(" ");
}

// Einstellungen und Fehlermeldungen laden. "fill" = Formular neu befüllen
// (nur beim ersten Laden, damit laufende Eingaben nicht überschrieben werden).
async function load(fill) {
  try {
    const data = await request("/api/config");
    $("camera-status").textContent = data.exposure ?
      `Langzeitbelichtung läuft (${data.exposure.seconds} s), Livebild gesperrt` :
      data.camera_error ? `Kamera: ${data.camera_error}` :
      data.capture_error ? `Aufnahme: ${data.capture_error}` : "Kamera verbunden";
    showNight(data.night);
    if (!fill) return;
    const config = data.config;
    $("enabled").checked = config.enabled;
    $("interval").value = config.interval_seconds;
    $("limit").value = config.max_images;
    $("preset-fps").value = config.preset_fps;
    $("night-mode").checked = config.night_mode;
    $("night-exposure").value = config.night_max_exposure_seconds;
    $("night-gain").value = config.night_max_gain;
    $("night-threshold").value = config.night_threshold;
    for (const name of FEATURES) $(`feature-${name}`).checked = config.features[name];
  } catch (error) {
    $("camera-status").textContent = `Server nicht erreichbar: ${error.message}`;
  }
}

// Beim Klick auf "Speichern" alle Werte aus dem Formular an den Server senden.
$("config").addEventListener("submit", async event => {
  event.preventDefault();  // verhindert, dass der Browser die Seite neu lädt
  const features = {};
  for (const name of FEATURES) features[name] = $(`feature-${name}`).checked;
  try {
    await request("/api/config", {
      enabled: $("enabled").checked,
      interval_seconds: Number($("interval").value),
      max_images: Number($("limit").value),
      preset_fps: Number($("preset-fps").value),
      night_mode: $("night-mode").checked,
      night_max_exposure_seconds: Number($("night-exposure").value),
      night_max_gain: Number($("night-gain").value),
      night_threshold: Number($("night-threshold").value),
      features
    });
    $("config-status").textContent = "Einstellungen gespeichert.";
  } catch (error) { $("config-status").textContent = error.message; }
});

load(true);
setInterval(() => load(false), 5000);  // Kamerastatus alle 5 Sekunden aktualisieren
