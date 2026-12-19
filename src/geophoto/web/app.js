const TOKEN = document.querySelector('meta[name="geophoto-token"]').content;
const PLACE_FIELDS = ["city", "state", "country", "country_code", "sublocation"];
const NUMBER_FIELDS = ["lat", "lon", "altitude", "heading"];

const photos = new Map();
const selected = new Set();
let order = [];
let anchor = null;
let scanning = false;
let pollTimer = 0;
let pendingWrite = null;
let searchMarker = null;
let photoLayer = null;
let fitted = false;
let openFolder = "";
let libraryError = "";
let tokenQuery = encodeURIComponent(TOKEN);

const map = L.map("map", { zoomControl: true, worldCopyJump: true }).setView([20, 0], 2);
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
}).addTo(map);
photoLayer = L.layerGroup().addTo(map);

const mapEl = document.getElementById("map");
mapEl.addEventListener("dragover", (event) => {
  event.preventDefault();
  mapEl.classList.add("dropping");
});
mapEl.addEventListener("dragleave", () => mapEl.classList.remove("dropping"));
mapEl.addEventListener("drop", (event) => {
  event.preventDefault();
  mapEl.classList.remove("dropping");
  const raw = event.dataTransfer.getData("text/plain");
  const ids = raw.split("\n").filter(Boolean);
  if (!ids.length) {
    setStatus("Drag photos from the list. Search does not write a location.");
    return;
  }
  const point = map.mouseEventToLatLng(event);
  dropAt(ids, point.lat, point.lng);
});
map.on("mousemove", (event) => {
  const box = document.getElementById("status");
  if (box.dataset.sticky === "1") return;
  box.textContent = `${event.latlng.lat.toFixed(5)}, ${event.latlng.lng.toFixed(5)}`;
});

document.getElementById("open").addEventListener("click", browse);
document.getElementById("load").addEventListener("click", () => loadPath(document.getElementById("path").value));
document.getElementById("path").addEventListener("keydown", (event) => {
  if (event.key === "Enter") loadPath(event.target.value);
});
document.getElementById("filters").addEventListener("input", renderList);
document.getElementById("select-shown").addEventListener("click", selectShown);
document.getElementById("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  search();
});
document.getElementById("apply").addEventListener("click", applySelection);
document.getElementById("fill").addEventListener("click", fillFromPanel);
document.getElementById("settings-open").addEventListener("click", openSettings);
document.getElementById("settings-cancel").addEventListener("click", () => document.getElementById("settings").close());
document.getElementById("settings-form").addEventListener("submit", saveSettings);
document.getElementById("forget-key").addEventListener("click", forgetKey);
document.getElementById("confirm-overwrite").addEventListener("click", () => answerConfirm("overwrite"));
document.getElementById("confirm-skip").addEventListener("click", () => answerConfirm("skip"));
document.getElementById("confirm").addEventListener("close", () => {
  if (!pendingWrite) return;
  pendingWrite = null;
  setStatus("Nothing written.");
});

for (const id of [...NUMBER_FIELDS, ...PLACE_FIELDS]) {
  document.getElementById(id).addEventListener("input", (event) => {
    event.target.dataset.dirty = "1";
  });
}

document.addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a" && event.target.tagName !== "INPUT") {
    event.preventDefault();
    selectShown();
  }
});

window.addEventListener("resize", () => map.invalidateSize());

async function api(path, body) {
  const response = await fetch(path, {
    method: body ? "POST" : "GET",
    headers: {
      "Content-Type": "application/json",
      "X-GeoPhoto-Token": TOKEN,
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok && response.status !== 409) {
    throw new Error(data.error || response.statusText);
  }
  return { status: response.status, data };
}

function setStatus(text, sticky = true) {
  const box = document.getElementById("status");
  box.dataset.sticky = sticky ? "1" : "0";
  box.textContent = text;
}

function noteLibraryError(error) {
  const next = error || "";
  const box = document.getElementById("status");
  if (next && next !== libraryError) setStatus(next);
  else if (!next && libraryError && box.textContent === libraryError) {
    box.dataset.sticky = "0";
    box.textContent = "";
  }
  libraryError = next;
}

async function applyTheme() {
  try {
    const { data } = await api("/api/theme");
    const root = document.documentElement;
    if (data.background) root.style.setProperty("--bg", data.background);
    if (data.foreground) root.style.setProperty("--fg", data.foreground);
    if (data.accent) root.style.setProperty("--accent", data.accent);
    if (data.muted) root.style.setProperty("--muted", data.muted);
    if (data.red) root.style.setProperty("--danger", data.red);
    if (data.lighter_background) root.style.setProperty("--panel", data.lighter_background);
    if (data.selection) root.style.setProperty("--selection", data.selection);
    const font = String(data.font || "JetBrainsMono Nerd Font").replace(/["\\]/g, "");
    root.style.setProperty("--font", `"${font}", "JetBrainsMono Nerd Font", "JetBrains Mono", ui-monospace, monospace`);
    root.style.colorScheme = luminance(data.background || "#2d353b") > 0.55 ? "light" : "dark";
    refreshMarkerColors();
  } catch (_error) {
    /* keep the Everforest fallback */
  }
}

function luminance(hex) {
  const color = String(hex).replace("#", "");
  if (color.length < 6) return 0;
  const channel = (start) => {
    const value = parseInt(color.slice(start, start + 2), 16) / 255;
    return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(0) + 0.7152 * channel(2) + 0.0722 * channel(4);
}

function accent() {
  return getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#7fbbb3";
}

async function browse() {
  try {
    const { data } = await api("/api/browse", {});
    if (data.unavailable) {
      document.getElementById("path").focus();
      setStatus("Type a folder path and press Load.");
      return;
    }
    if (data.cancelled || !data.path) return;
    document.getElementById("path").value = data.path;
    selected.clear();
    anchor = null;
    openFolder = "";
    fitted = false;
    await refreshPhotos(true, false);
    setStatus(`Opened ${data.path}.`);
  } catch (error) {
    setStatus(error.message);
  }
}

async function loadPath(path) {
  const folder = path.trim();
  if (!folder) return;
  try {
    await api("/api/open", { path: folder });
    selected.clear();
    anchor = null;
    openFolder = "";
    fitted = false;
    await refreshPhotos(true, false);
    setStatus(`Opened ${folder}.`);
  } catch (error) {
    setStatus(error.message);
  }
}

async function refreshPhotos(schedule, keepDirty) {
  const { data } = await api("/api/photos");
  if ((data.folder || "") !== openFolder) {
    openFolder = data.folder || "";
    selected.clear();
    anchor = null;
    libraryError = "";
    keepDirty = false;
  }
  photos.clear();
  order = [];
  for (const photo of data.photos || []) {
    photos.set(photo.id, photo);
    order.push(photo.id);
  }
  for (const id of [...selected]) {
    if (!photos.has(id)) selected.delete(id);
  }
  scanning = Boolean(data.scanning);
  if (!photos.size) {
    document.getElementById("count").textContent = data.folder
      ? (scanning ? "Reading photos…" : "0 photos")
      : "No folder open";
  }
  renderList();
  renderMarkers();
  if (!fitted && order.some((id) => photos.get(id).has_gps)) {
    const bounds = order
      .filter((id) => photos.get(id).has_gps)
      .map((id) => [photos.get(id).lat, photos.get(id).lon]);
    map.fitBounds(bounds, { padding: [36, 36], maxZoom: 12 });
    fitted = true;
  }
  fillPanel(Boolean(keepDirty));
  noteLibraryError(data.error);
  if (schedule || scanning) {
    window.clearTimeout(pollTimer);
    pollTimer = window.setTimeout(() => refreshPhotos(false, true), scanning ? 700 : 4000);
  }
}

function visibleIds() {
  const from = document.getElementById("date-from").value;
  const to = document.getElementById("date-to").value;
  const missingOnly = document.getElementById("missing").checked;
  return order.filter((id) => {
    const photo = photos.get(id);
    if (missingOnly && (!photo.meta || photo.read_error || photo.has_gps)) return false;
    if (from && (!photo.date || photo.date < from)) return false;
    if (to && (!photo.date || photo.date > to)) return false;
    return true;
  });
}

function renderList() {
  const list = document.getElementById("list");
  list.replaceChildren();
  const ids = visibleIds();
  const missing = ids.filter((id) => photos.get(id).meta && !photos.get(id).has_gps).length;
  if (photos.size) {
    document.getElementById("count").textContent =
      `${ids.length} shown · ${missing} missing GPS${scanning ? " · reading metadata…" : ""}`;
  }
  if (!ids.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.style.padding = "12px";
    empty.textContent = photos.size
      ? "No photos match these filters."
      : "Open a folder. JPEG, HEIC, DNG, and other photos in subfolders are included.";
    list.append(empty);
    document.getElementById("count").textContent = photos.size
      ? `0 shown · ${photos.size} in folder`
      : document.getElementById("count").textContent;
    return;
  }
  for (const id of ids) {
    list.append(rowFor(id, ids));
  }
}

function rowFor(id, ids) {
  const photo = photos.get(id);
  const button = document.createElement("button");
  button.type = "button";
  button.className = "photo" + (selected.has(id) ? " selected" : "");
  button.draggable = true;
  button.setAttribute("role", "option");
  button.setAttribute("aria-selected", selected.has(id) ? "true" : "false");
  const img = document.createElement("img");
  img.alt = "";
  img.loading = "lazy";
  img.src = `/api/thumb?id=${encodeURIComponent(id)}&token=${tokenQuery}`;
  img.addEventListener("error", () => {
    const fallback = document.createElement("div");
    fallback.className = "thumb-fallback";
    img.replaceWith(fallback);
  });
  const text = document.createElement("div");
  const name = document.createElement("div");
  name.className = "name";
  name.textContent = photo.rel;
  const sub = document.createElement("div");
  sub.className = "sub";
  const dot = document.createElement("span");
  dot.className = "dot" + (photo.has_gps ? " on" : "");
  sub.append(dot);
  const bits = [];
  if (!photo.meta) bits.push("reading…");
  else if (photo.read_error) bits.push("unreadable");
  else if (photo.date) bits.push(photo.date);
  else bits.push("no date");
  if (photo.kind && photo.kind !== "jpeg") bits.push(photo.kind.toUpperCase());
  if (photo.has_gps) bits.push("GPS");
  sub.append(document.createTextNode(bits.join(" · ")));
  text.append(name, sub);
  button.append(img, text);
  button.addEventListener("click", (event) => select(id, ids, event));
  button.addEventListener("dragstart", (event) => {
    if (!selected.has(id)) selectOnly(id);
    event.dataTransfer.setData("text/plain", [...selected].join("\n"));
    event.dataTransfer.effectAllowed = "copy";
  });
  return button;
}

function select(id, ids, event) {
  if (event.shiftKey && anchor && ids.includes(anchor)) {
    const start = ids.indexOf(anchor);
    const end = ids.indexOf(id);
    const [low, high] = start < end ? [start, end] : [end, start];
    if (!event.ctrlKey && !event.metaKey) selected.clear();
    for (let index = low; index <= high; index += 1) selected.add(ids[index]);
  } else if (event.ctrlKey || event.metaKey) {
    if (selected.has(id)) selected.delete(id);
    else selected.add(id);
    anchor = id;
  } else {
    selectOnly(id);
  }
  renderList();
  renderMarkers();
  fillPanel();
}

function selectOnly(id) {
  selected.clear();
  selected.add(id);
  anchor = id;
}

function selectShown() {
  selected.clear();
  for (const id of visibleIds()) selected.add(id);
  renderList();
  renderMarkers();
  fillPanel();
}

function renderMarkers() {
  photoLayer.clearLayers();
  const color = accent();
  for (const id of order) {
    const photo = photos.get(id);
    if (!photo.has_gps) continue;
    const marker = L.circleMarker([photo.lat, photo.lon], {
      radius: selected.has(id) ? 8 : 5,
      color,
      weight: selected.has(id) ? 3 : 1,
      fillColor: color,
      fillOpacity: 0.85,
    });
    marker.bindTooltip(photo.name, { direction: "top" });
    marker.on("click", () => {
      selectOnly(id);
      renderList();
      renderMarkers();
      fillPanel();
    });
    marker.addTo(photoLayer);
  }
}

function refreshMarkerColors() {
  renderMarkers();
}

function fillPanel(keepDirty) {
  const items = [...selected].map((id) => photos.get(id)).filter(Boolean);
  document.getElementById("selection-label").textContent = items.length
    ? `${items.length} selected`
    : "Select photos, then drop them on the map or edit the fields and apply.";
  for (const name of [...NUMBER_FIELDS, ...PLACE_FIELDS]) {
    const input = document.getElementById(name);
    if (keepDirty && input.dataset.dirty === "1") continue;
    const values = items.map((item) => displayValue(item, name));
    const unique = [...new Set(values)];
    input.dataset.dirty = "0";
    if (!items.length || unique.length === 1) {
      input.value = unique[0] || "";
      input.placeholder = "";
      input.dataset.mixed = "0";
    } else {
      input.value = "";
      input.placeholder = "Mixed";
      input.dataset.mixed = "1";
    }
  }
}

function displayValue(photo, name) {
  const value = photo[name];
  if (value == null || value === "") return "";
  if (name === "lat" || name === "lon") return Number(value).toFixed(6);
  if (name === "altitude" || name === "heading") {
    const number = Number(value);
    return Number.isFinite(number) ? String(Math.round(number * 1000) / 1000) : "";
  }
  return String(value);
}

function fieldText(name) {
  const input = document.getElementById(name);
  if (input.dataset.mixed === "1" && input.dataset.dirty !== "1") return undefined;
  return input.value;
}

async function search() {
  const query = document.getElementById("search").value.trim();
  if (!query) return;
  setStatus("Searching…");
  try {
    const { data } = await api("/api/geocode", { query });
    const box = document.getElementById("hits");
    box.replaceChildren();
    if (!data.hits || !data.hits.length) {
      box.hidden = true;
      setStatus("No matches.");
      return;
    }
    data.hits.forEach((hit, index) => {
      const button = document.createElement("button");
      button.type = "button";
      const name = document.createElement("span");
      name.className = "hit-name";
      name.textContent = hit.name;
      const meta = document.createElement("span");
      meta.className = "hit-meta";
      meta.textContent = `${index === 0 ? "★ " : ""}${hit.source}  ${hit.lat.toFixed(6)}, ${hit.lon.toFixed(6)}`;
      button.append(name, meta);
      button.addEventListener("click", () => chooseHit(hit));
      box.append(button);
    });
    box.hidden = false;
    setStatus("Pick a result to move the map. Nothing is written until you drop photos.");
  } catch (error) {
    setStatus(error.message);
  }
}

function chooseHit(hit) {
  if (!searchMarker) {
    searchMarker = L.circleMarker([hit.lat, hit.lon], {
      radius: 9,
      color: "#d3c6aa",
      weight: 2,
      fillOpacity: 0.15,
    }).addTo(map);
    searchMarker.bindTooltip("Search result — not written", { permanent: false });
  }
  searchMarker.setLatLng([hit.lat, hit.lon]);
  map.flyTo([hit.lat, hit.lon], Math.max(map.getZoom(), 14));
  setStatus(`Map moved to ${hit.name}. Drop photos to write this place.`);
}

async function dropAt(ids, lat, lon) {
  setStatus("Looking up this point…");
  let place = {};
  try {
    const result = await api("/api/reverse", { lat, lon });
    place = result.data;
  } catch (error) {
    place = { reverse_error: error.message };
  }
  const body = { ids, lat, lon, overwrite: "ask" };
  if (place.altitude != null && place.altitude !== "" && !place.elevation_error) {
    body.altitude = place.altitude;
  } else {
    body.clear_altitude = true;
  }
  for (const key of PLACE_FIELDS) {
    body[key] = place.reverse_error ? "" : (place[key] || "");
  }
  const heading = document.getElementById("heading");
  if (heading.dataset.dirty === "1") {
    if (heading.value === "") body.clear_heading = true;
    else body.heading = Number(heading.value);
  }
  const notes = [];
  if (place.reverse_error) notes.push("Place names were not found.");
  if (place.elevation_error) notes.push("Elevation was not found.");
  await submitWrite(body, notes.join(" "));
}

async function fillFromPanel() {
  const lat = Number(document.getElementById("lat").value);
  const lon = Number(document.getElementById("lon").value);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) {
    setStatus("Enter latitude and longitude first.");
    return;
  }
  setStatus("Looking up this point…");
  try {
    const { data } = await api("/api/reverse", { lat, lon });
    for (const key of ["altitude", ...PLACE_FIELDS]) {
      const input = document.getElementById(key);
      if (data[key] != null && data[key] !== "") {
        input.value = key === "altitude" ? String(data[key]) : data[key];
        input.dataset.dirty = "1";
        input.dataset.mixed = "0";
      }
    }
    setStatus(data.reverse_error ? data.reverse_error : "Place fields filled. Apply writes them.");
  } catch (error) {
    setStatus(error.message);
  }
}

function applySelection() {
  const ids = [...selected];
  if (!ids.length) {
    setStatus("Select photos first.");
    return;
  }
  const body = { ids, overwrite: "ask" };
  const lat = fieldText("lat");
  const lon = fieldText("lon");
  if (lat !== undefined && lon !== undefined && lat !== "" && lon !== "") {
    body.lat = Number(lat);
    body.lon = Number(lon);
  }
  const altitude = fieldText("altitude");
  if (altitude !== undefined) {
    if (altitude === "") body.clear_altitude = true;
    else body.altitude = Number(altitude);
  }
  const heading = fieldText("heading");
  if (heading !== undefined) {
    if (heading === "") body.clear_heading = true;
    else body.heading = Number(heading);
  }
  for (const key of PLACE_FIELDS) {
    const value = fieldText(key);
    if (value !== undefined) body[key] = value;
  }
  submitWrite(body, "");
}

async function submitWrite(body, preface) {
  try {
    const { status, data } = await api("/api/write", body);
    if (status === 409 && data.need_confirm) {
      pendingWrite = body;
      setStatus("These photos already have GPS. Choose whether to overwrite them.");
      const list = document.getElementById("confirm-files");
      list.replaceChildren();
      for (const file of data.files || []) {
        const item = document.createElement("li");
        item.textContent = file.name;
        list.append(item);
      }
      const count = (data.files || []).length;
      document.getElementById("confirm-text").textContent =
        `${count} ${count === 1 ? "photo already has" : "photos already have"} GPS coordinates. Overwrite them? Skip leaves those files alone and still writes the rest.`;
      document.getElementById("confirm").showModal();
      return;
    }
    const message = [preface, data.message].filter(Boolean).join(" ");
    setStatus(message);
    await refreshPhotos(false);
  } catch (error) {
    setStatus(error.message);
  }
}

function answerConfirm(mode) {
  const body = pendingWrite;
  pendingWrite = null;
  document.getElementById("confirm").close();
  if (!body) return;
  body.overwrite = mode;
  submitWrite(body, "");
}

async function openSettings() {
  try {
    const { data } = await api("/api/settings");
    document.getElementById("immich-url").value = data.immich_url || "";
    document.getElementById("immich-key").value = "";
    document.getElementById("immich-key").placeholder = data.has_api_key
      ? "Saved. Type a new key to replace it."
      : "API key";
    document.getElementById("prefix-local").value = data.path_prefix_local || "";
    document.getElementById("prefix-remote").value = data.path_prefix_remote || "";
    if (data.last_folder && !document.getElementById("path").value) {
      document.getElementById("path").value = data.last_folder;
    }
    document.getElementById("settings").showModal();
  } catch (error) {
    setStatus(error.message);
  }
}

async function saveSettings(event) {
  event.preventDefault();
  const body = {
    immich_url: document.getElementById("immich-url").value.trim(),
    path_prefix_local: document.getElementById("prefix-local").value.trim(),
    path_prefix_remote: document.getElementById("prefix-remote").value.trim(),
  };
  const key = document.getElementById("immich-key").value;
  if (key) body.immich_api_key = key;
  try {
    await api("/api/settings", body);
    document.getElementById("settings").close();
    setStatus("Settings saved.");
  } catch (error) {
    setStatus(error.message);
  }
}

async function forgetKey() {
  try {
    await api("/api/settings", { clear_api_key: true });
    document.getElementById("immich-key").value = "";
    document.getElementById("immich-key").placeholder = "API key";
    setStatus("Immich API key forgotten.");
  } catch (error) {
    setStatus(error.message);
  }
}

applyTheme();
window.setInterval(applyTheme, 4000);
api("/api/settings")
  .then(({ data }) => {
    if (data.last_folder) {
      document.getElementById("path").value = data.last_folder;
      return loadPath(data.last_folder);
    }
    return null;
  })
  .catch(() => {});
map.invalidateSize();
