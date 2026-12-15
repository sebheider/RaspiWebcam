// Skript der Besucherseite (index.html).
// Es fragt regelmäßig beim Server nach dem Status, blendet freigegebene
// Bereiche ein und reagiert auf Klicks der Besucher.
"use strict";  // strengere Fehlerprüfung durch den Browser

// Kurzschreibweise: $("live") liefert das Seitenelement mit id="live".
const $ = id => document.getElementById(id);

// Zustände, die sich das Skript zwischen den Abfragen merkt:
let videoPending = false;      // läuft gerade ein vom Besucher gestarteter Export?
let cameraUnavailable = false; // war die Kamera bei der letzten Abfrage gestört?
let images = [];               // Bildnamen für den Zeitstrahl, älteste zuerst
let features = null;           // zuletzt bekannte Freigaben
let exposures = null;          // Anzahl Langzeitbelichtungen bei der letzten Abfrage

$("stream-url").textContent = new URL("/stream.mjpg", location.href).href;

// Schickt eine Anfrage an den Server. Ohne "data" wird abgerufen (GET),
// mit "data" werden die Daten im JSON-Format gesendet (POST).
// Bei einem Fehler wird die Meldung des Servers weitergegeben.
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

// Wandelt einen Bilddateinamen (UTC-Zeit) in ein Date-Objekt um.
// Beispiel: "20260101T120000_123456Z.jpg" -> 1. Januar 2026, 12:00:00 UTC
function imageDate(name) {
  const match = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})_(\d{6})Z\.jpg$/.exec(name);
  return new Date(`${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${match[6]}.${match[7].slice(0, 3)}Z`);
}

// Formatiert ein Datum für Eingabefelder vom Typ "datetime-local"
// (Format JJJJ-MM-TTTHH:MM:SS in der lokalen Zeitzone des Browsers).
function localInput(date) {
  const pad = number => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

// Blendet die Bereiche passend zu den Freigaben ein oder aus. Beim ersten
// Einblenden eines Bereichs werden seine Inhalte geladen.
function applyFeatures(next) {
  const before = features || {};
  features = next;
  $("live-section").hidden = !next.live;
  $("timeline-section").hidden = !next.timeline;
  $("export-section").hidden = !next.export;
  $("presets-section").hidden = !next.presets;
  // Die Schaltflächen "Als Beginn/Ende" ergeben nur Sinn, wenn Export erlaubt ist.
  $("timeline-export").hidden = !(next.timeline && next.export);
  $("nothing").textContent = "Derzeit sind keine Inhalte freigegeben.";
  $("nothing").hidden = Object.values(next).some(Boolean);
  // Livebild nur verbinden, solange es freigegeben ist (spart Bandbreite).
  if (next.live && !before.live) $("live").src = `/stream.mjpg?t=${Date.now()}`;
  if (!next.live) $("live").removeAttribute("src");
  if (next.timeline && !before.timeline) loadTimeline();
}

// Fragt den aktuellen Status beim Server ab und aktualisiert die Anzeige.
// Wird beim Laden und danach alle 5 Sekunden aufgerufen.
async function status() {
  try {
    const data = await request("/api/status");
    applyFeatures(data.features);
    if (data.features.live) showLive(data);
    if (data.features.export) showVideoStatus(data.video_status);
    if (data.features.presets) showPresets(data.presets);
  } catch (error) {
    $("nothing").hidden = false;
    $("nothing").textContent = `Server nicht erreichbar: ${error.message}`;
  }
}

// Aktualisiert Livebild und Kamerastatus. Während einer Langzeitbelichtung
// (nachts) ist die Kamera belegt: Das Livebild wird getrennt und ein Hinweis
// mit der voraussichtlichen Restdauer angezeigt.
function showLive(data) {
  const exposure = data.exposure;
  $("live").hidden = Boolean(exposure);
  $("exposure-notice").hidden = !exposure;
  if (exposure) {
    $("live").removeAttribute("src");
    $("exposure-notice").textContent = `Nachtaufnahme: Langzeitbelichtung läuft (${exposure.seconds} s). ` +
      `Das Livebild ist bis ca. ${new Date(exposure.until).toLocaleTimeString()} gesperrt.`;
    $("camera-status").textContent = "Nachtmodus aktiv";
    cameraUnavailable = true;  // nach der Belichtung Livebild neu verbinden
    return;
  }
  $("camera-status").textContent = data.camera_error ? `Kamera: ${data.camera_error}` :
    data.night ? "Kamera verbunden – Nachtmodus aktiv, Aufnahmen werden lang belichtet" : "Kamera verbunden";
  // Kamera wieder da oder seit der letzten Abfrage eine (evtl. kurze, verpasste)
  // Langzeitbelichtung gelaufen? Dann Livebild neu verbinden.
  const missedExposure = exposures !== null && data.exposures !== exposures;
  exposures = data.exposures;
  if ((cameraUnavailable || missedExposure) && !data.camera_error) $("live").src = `/stream.mjpg?t=${Date.now()}`;
  cameraUnavailable = Boolean(data.camera_error);
}

// Zeigt den Fortschritt des Besucher-Exports und ggf. den Link zum Video.
function showVideoStatus(text) {
  $("video-status").textContent = text;
  if (videoPending && text !== "Video wird erstellt") {
    videoPending = false;
    $("create").disabled = false;
  }
  if (text === "Video fertig") {
    $("video-link").hidden = false;
    // "?t=..." verhindert, dass der Browser ein älteres Video aus dem Zwischenspeicher zeigt.
    $("video-link").href = `/timelapse.mp4?t=${Date.now()}`;
  }
}

// Baut die Liste der vorgefertigten Videos auf. Damit ein gerade laufendes
// Video nicht alle 5 Sekunden neu geladen wird, wird nur bei Änderungen neu gezeichnet.
let presetSignature = "";
function showPresets(presets) {
  const signature = JSON.stringify(presets);
  if (signature === presetSignature) return;
  presetSignature = signature;
  const container = $("presets");
  container.replaceChildren();  // alte Einträge entfernen
  const texts = {pending: "Wird erstellt …", empty: "Keine Aufnahmen in diesem Zeitraum.",
    error: "Erstellung fehlgeschlagen."};
  for (const preset of presets) {
    const card = document.createElement("div");
    const title = document.createElement("h3");
    const range = document.createElement("p");
    title.textContent = preset.label;
    // Das Ende liegt genau um Mitternacht; als letzter Tag wird der Vortag angezeigt.
    const lastDay = new Date(new Date(preset.end).getTime() - 1);
    range.textContent = preset.label === "Gestern" ? lastDay.toLocaleDateString() :
      `${new Date(preset.start).toLocaleDateString()} – ${lastDay.toLocaleDateString()}`;
    card.append(title, range);
    if (preset.state === "ready") {
      // Videoplayer direkt auf der Seite plus Download-Link.
      const src = `/videos/${preset.id}.mp4?v=${encodeURIComponent(preset.end)}`;
      const video = document.createElement("video");
      const link = document.createElement("a");
      video.src = src;
      video.controls = true;
      video.preload = "metadata";  // nur Vorschaudaten laden, nicht das ganze Video
      link.href = src;
      link.textContent = "Herunterladen / ansehen";
      card.append(video, link);
    } else {
      const note = document.createElement("p");
      note.textContent = texts[preset.state];
      card.append(note);
    }
    container.append(card);
  }
}

// Lädt die Bildliste für den Zeitstrahl und springt zum neuesten Bild.
async function loadTimeline() {
  try {
    images = (await request("/api/images")).reverse();  // Server liefert neueste zuerst
  } catch (error) {
    images = [];
    $("timeline-empty").textContent = `Zeitstrahl nicht verfügbar: ${error.message}`;
  }
  $("slider").max = Math.max(images.length - 1, 0);
  $("slider").value = $("slider").max;
  showTimelineImage();
}

// Zeigt das Bild an der aktuellen Reglerposition an.
function showTimelineImage() {
  const empty = images.length === 0;
  $("timeline-empty").hidden = !empty;
  $("timeline-link").hidden = empty;
  ["slider", "previous", "next", "use-start", "use-end"].forEach(id => { $(id).disabled = empty; });
  if (empty) { $("timeline-time").textContent = ""; return; }
  const name = images[Number($("slider").value)];
  $("timeline-link").href = `/images/${name}`;
  $("timeline-image").src = `/images/${name}`;
  $("timeline-time").textContent = imageDate(name).toLocaleString();
  $("timeline-time").dateTime = imageDate(name).toISOString();
}

// Regler eine Position weiter oder zurück bewegen.
function step(delta) {
  const slider = $("slider");
  slider.value = Math.min(Math.max(Number(slider.value) + delta, 0), Number(slider.max));
  showTimelineImage();
}

// --- Reaktionen auf Benutzeraktionen ---------------------------------------
$("slider").addEventListener("input", showTimelineImage);
$("previous").addEventListener("click", () => step(-1));
$("next").addEventListener("click", () => step(1));
$("refresh").addEventListener("click", loadTimeline);
// Aktuelles Zeitstrahl-Bild als Beginn bzw. Ende in das Exportformular übernehmen.
$("use-start").addEventListener("click", () => {
  $("start").value = localInput(imageDate(images[Number($("slider").value)]));
});
$("use-end").addEventListener("click", () => {
  $("end").value = localInput(imageDate(images[Number($("slider").value)]));
});

// Export starten. Das Ende wird um 1 Sekunde verlängert, damit Bilder in der
// gewählten letzten Sekunde noch enthalten sind ("einschließlich").
$("export").addEventListener("submit", async event => {
  event.preventDefault();  // verhindert, dass der Browser die Seite neu lädt
  try {
    const start = new Date($("start").value);
    const end = new Date(new Date($("end").value).getTime() + 1000);
    await request("/api/timelapse", {
      start: start.toISOString(), end: end.toISOString(), fps: Number($("fps").value)
    });
    videoPending = true;
    $("create").disabled = true;
    $("video-link").hidden = true;
    await status();
  } catch (error) { $("video-status").textContent = error.message; }
});

// Startwerte für den Export: die letzten 24 Stunden.
$("end").value = localInput(new Date());
$("start").value = localInput(new Date(Date.now() - 24 * 3600 * 1000));

status();
setInterval(status, 5000);  // alle 5 Sekunden aktualisieren
