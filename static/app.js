"use strict";

const $ = id => document.getElementById(id);
let videoPending = false;
let cameraUnavailable = false;
$("stream-url").textContent = new URL("/stream.mjpg", location.href).href;

async function request(path, data) {
  const response = await fetch(path, data === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
  });
  if (!response.ok) {
    let message = response.statusText;
    try { message = (await response.json()).error || message; } catch (_) {}
    throw new Error(message);
  }
  return response.json();
}

async function status() {
  try {
    const data = await request("/api/status");
    $("camera-status").textContent = data.camera_error ? `Kamera: ${data.camera_error}` :
      data.capture_error ? `Aufnahme: ${data.capture_error}` : "Kamera verbunden";
    if (cameraUnavailable && !data.camera_error) $("live").src = `/stream.mjpg?t=${Date.now()}`;
    cameraUnavailable = Boolean(data.camera_error);
    $("video-status").textContent = data.video_status;
    if (videoPending && data.video_status !== "Video wird erstellt") {
      videoPending = false;
      $("create").disabled = false;
    }
    if (data.video_status === "Video fertig") {
      $("video-link").hidden = false;
      $("video-link").href = `/timelapse.mp4?t=${Date.now()}`;
    }
    return data;
  } catch (error) {
    $("camera-status").textContent = `Server nicht erreichbar: ${error.message}`;
  }
}

function displayTime(name) {
  const match = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})_(\d{6})Z\.jpg$/.exec(name);
  return new Date(`${match[1]}-${match[2]}-${match[3]}T${match[4]}:${match[5]}:${match[6]}.${match[7].slice(0, 3)}Z`).toLocaleString();
}

async function history() {
  try {
    const images = await request("/api/images");
    const container = $("history");
    container.replaceChildren();
    for (const name of images) {
      const label = document.createElement("label");
      const link = document.createElement("a");
      const image = document.createElement("img");
      const checkbox = document.createElement("input");
      const time = document.createElement("time");
      link.href = `/images/${name}`;
      link.target = "_blank";
      link.rel = "noopener";
      image.src = link.href;
      image.loading = "lazy";
      image.alt = `Aufnahme ${displayTime(name)}`;
      checkbox.type = "checkbox";
      checkbox.value = name;
      time.textContent = ` ${displayTime(name)}`;
      link.append(image);
      label.append(link, checkbox, time);
      container.append(label);
    }
    if (!images.length) container.textContent = "Noch keine Aufnahmen vorhanden.";
  } catch (error) {
    $("history").textContent = `Historie nicht verfügbar: ${error.message}`;
  }
}

$("config").addEventListener("submit", async event => {
  event.preventDefault();
  try {
    await request("/api/config", {enabled: $("enabled").checked,
      interval_seconds: Number($("interval").value), max_images: Number($("limit").value)});
    $("config-status").textContent = "Einstellungen gespeichert.";
  } catch (error) { $("config-status").textContent = error.message; }
});
$("refresh").addEventListener("click", history);
$("select-all").addEventListener("click", () => {
  document.querySelectorAll("#history input").forEach(input => { input.checked = true; });
});
$("create").addEventListener("click", async () => {
  try {
    await request("/api/timelapse", {
      images: Array.from(document.querySelectorAll("#history input:checked"), input => input.value),
      fps: Number($("fps").value)
    });
    videoPending = true;
    $("create").disabled = true;
    $("video-link").hidden = true;
    await status();
  } catch (error) { $("video-status").textContent = error.message; }
});

status().then(data => {
  if (!data) return;
  $("enabled").checked = data.config.enabled;
  $("interval").value = data.config.interval_seconds;
  $("limit").value = data.config.max_images;
});
history();
setInterval(status, 5000);
