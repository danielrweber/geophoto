const TOKEN = document.querySelector('meta[name="geophoto-token"]').content;
const PLACE_FIELDS = ["city", "state", "country", "country_code", "sublocation"];
const NUMBER_FIELDS = ["altitude", "heading"];
const PANEL_FIELDS = ["coordinates", ...NUMBER_FIELDS, ...PLACE_FIELDS];

const photos = new Map();
const selected = new Set();
const pendingPlaces = new Map();
const unsavedEdits = new Map();
let lookupGeneration = 0;
let order = [];
let anchor = null;
let previewTop = null;
let previewKey = "";
let previewRetryTimer = 0;
let previewGeneration = 0;
let previewObjectUrls = [];
let selectionOrder = [];
let scanning = false;
let pollTimer = 0;
let pendingWrite = null;
let searchMarker = null;
let searchHits = [];
let photoLayer = null;
let headingLayer = null;
let headingDrag = null;
let streetLayer = null;
let terrainLayer = null;
let themeLayer = null;
let themeStamp = "";
let activeBasemap = "theme";
let basemapChosen = false;
let fitted = false;
let openFolder = "";
let libraryError = "";
let tokenQuery = encodeURIComponent(TOKEN);
let pendingSelect = [];
let pendingSelectKey = "";

const map = L.map("map", { zoomControl: true, worldCopyJump: true }).setView([20, 0], 2);
const osmAttribution = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';
streetLayer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: osmAttribution,
});
terrainLayer = L.tileLayer("https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png", {
  maxNativeZoom: 17,
  maxZoom: 19,
  subdomains: "abc",
  attribution: 'Map data: ' + osmAttribution + ', SRTM | Map style: &copy; <a href="https://opentopomap.org">OpenTopoMap</a> (CC-BY-SA)',
});
themeLayer = L.tileLayer(themeTileUrl(""), {
  maxZoom: 19,
  attribution: osmAttribution + " · colors from the Omarchy theme",
});
themeLayer.addTo(map);
map.getContainer().classList.add("basemap-theme");
photoLayer = L.layerGroup().addTo(map);
headingLayer = L.layerGroup().addTo(map);

const mapEl = document.getElementById("map");
mapEl.addEventListener("dragover", (event) => {
  event.preventDefault();
  mapEl.classList.add("dropping");
});
mapEl.addEventListener("dragleave", () => mapEl.classList.remove("dropping"));
mapEl.addEventListener("drop", (event) => {
  event.preventDefault();
  mapEl.classList.remove("dropping");
  if (fileDropPaths(event.dataTransfer).length) return;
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
  if (headingDrag) {
    moveHeadingDrag(event.originalEvent, event.latlng);
    return;
  }
  const box = document.getElementById("status");
  if (box.dataset.sticky === "1") return;
  box.textContent = `${event.latlng.lat.toFixed(5)}, ${event.latlng.lng.toFixed(5)}`;
});
map.on("mouseup", endHeadingDrag);
map.on("zoomend", () => {
  if (!headingDrag) renderHeading();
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
document.getElementById("assign").addEventListener("click", (event) => {
  event.stopPropagation();
  toggleAssignMenu();
});
document.getElementById("basemap").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-style]");
  if (button) {
    basemapChosen = true;
    setBasemap(button.dataset.style);
  }
});
document.getElementById("apply").addEventListener("click", applySelection);
document.getElementById("fill").addEventListener("click", fillFromPanel);
document.getElementById("toggle-photos").addEventListener("click", () => toggleSidebar("left"));
document.getElementById("toggle-selection").addEventListener("click", () => toggleSidebar("right"));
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

for (const id of PANEL_FIELDS) {
  document.getElementById(id).addEventListener("input", (event) => {
    event.target.dataset.dirty = "1";
    event.target.dataset.mixed = "0";
    if (id === "coordinates") {
      lookupGeneration += 1;
      pendingPlaces.clear();
      clearLookupProgress();
    }
    if (id === "heading") renderHeading();
    renderList();
  });
}
document.getElementById("coordinates").addEventListener("blur", () => {
  const input = document.getElementById("coordinates");
  const parsed = parseCoordinates(input.value);
  if (parsed) input.value = formatCoordinates(parsed.lat, parsed.lon);
  renderList();
});

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeAssignMenu();
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "a" && event.target.tagName !== "INPUT") {
    event.preventDefault();
    selectShown();
  }
});
document.addEventListener("click", (event) => {
  if (event.target.closest("#assign-menu") || event.target.closest("#assign")) return;
  closeAssignMenu();
});
document.addEventListener("mouseup", endHeadingDrag);
window.addEventListener("mousemove", (event) => {
  if (!headingDrag) return;
  moveHeadingDrag(event, map.mouseEventToLatLng(event));
});
window.addEventListener("blur", endHeadingDrag);
document.addEventListener("mouseleave", endHeadingDrag);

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
    if (data.dot_red) root.style.setProperty("--danger", data.dot_red);
    else if (data.red) root.style.setProperty("--danger", data.red);
    if (data.dot_green) root.style.setProperty("--saved", data.dot_green);
    else if (data.green) root.style.setProperty("--saved", data.green);
    if (data.lighter_background) root.style.setProperty("--panel", data.lighter_background);
    if (data.field) root.style.setProperty("--field", data.field);
    if (data.on_accent) root.style.setProperty("--on-accent", data.on_accent);
    if (data.selection) root.style.setProperty("--selection", data.selection);
    const font = String(data.font || "JetBrainsMono Nerd Font").replace(/["\\]/g, "");
    root.style.setProperty("--font", `"${font}", "JetBrainsMono Nerd Font", "JetBrains Mono", ui-monospace, monospace`);
    const mode = String(data.mode || "").toLowerCase();
    const scheme = mode === "light" || mode === "dark"
      ? mode
      : (luminance(data.background || "#2d353b") > 0.55 ? "light" : "dark");
    root.style.colorScheme = scheme;
    for (const input of document.querySelectorAll('input[type="date"]')) {
      input.style.colorScheme = scheme;
      input.style.color = data.foreground || "";
    }
    refreshThemeTiles(data);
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
    previewTop = null;
    selectionOrder = [];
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
    const { data } = await api("/api/open", { path: folder });
    selected.clear();
    anchor = null;
    previewTop = null;
    selectionOrder = [];
    openFolder = "";
    fitted = false;
    await refreshPhotos(true, false);
    setStatus(`Opened ${data.path || folder}.`);
  } catch (error) {
    setStatus(error.message);
  }
}

async function openDropped(paths) {
  if (!paths.length) return;
  try {
    const { data } = await api("/api/open", { paths });
    document.getElementById("path").value = data.path || "";
    selected.clear();
    anchor = null;
    previewTop = null;
    selectionOrder = [];
    openFolder = "";
    fitted = false;
    await refreshPhotos(true, false);
    const chosen = (data.select || []).length;
    setStatus(chosen ? `Opened ${data.path}.` : `Opened ${data.path}.`);
  } catch (error) {
    setStatus(error.message);
  }
}

function fileDropPaths(transfer) {
  if (!transfer) return [];
  const listed = transfer.getData("text/uri-list") || "";
  const plain = transfer.getData("text/plain") || "";
  const lines = `${listed}\n${plain}`.split(/\r?\n/);
  const paths = [];
  for (const line of lines) {
    const item = line.trim();
    if (!item || item.startsWith("#")) continue;
    if (item.startsWith("file:")) {
      try {
        paths.push(decodeURIComponent(new URL(item).pathname));
      } catch (error) {
        continue;
      }
    }
  }
  return paths;
}

function isFileDrag(transfer) {
  if (!transfer) return false;
  const types = [...(transfer.types || [])];
  return types.includes("text/uri-list") || types.includes("Files");
}

async function geophotoReload() {
  fitted = false;
  openFolder = "";
  await refreshPhotos(true, false);
  const path = document.getElementById("path");
  if (openFolder) path.value = openFolder;
}

window.geophotoReload = geophotoReload;

async function refreshPhotos(schedule, keepDirty) {
  const { data } = await api("/api/photos");
  if ((data.folder || "") !== openFolder) {
    openFolder = data.folder || "";
    lookupGeneration += 1;
    pendingPlaces.clear();
    unsavedEdits.clear();
    selected.clear();
    anchor = null;
    previewTop = null;
    selectionOrder = [];
    libraryError = "";
    keepDirty = false;
    pendingSelect = Array.isArray(data.select) ? data.select.slice() : [];
    pendingSelectKey = String(data.select_generation || 0);
  } else if (String(data.select_generation || 0) !== pendingSelectKey) {
    pendingSelect = Array.isArray(data.select) ? data.select.slice() : [];
    pendingSelectKey = String(data.select_generation || 0);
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
  selectionOrder = selectionOrder.filter((id) => selected.has(id));
  if (previewTop && !selected.has(previewTop)) previewTop = lastSelectedId();
  scanning = Boolean(data.scanning);
  if (!photos.size) {
    document.getElementById("count").textContent = data.folder
      ? (scanning ? "Reading photos…" : "0 photos")
      : "No folder open";
  }
  applyPendingSelect();
  renderMarkers();
  if (!fitted && order.some((id) => photos.get(id).has_gps)) {
    const bounds = order
      .filter((id) => photos.get(id).has_gps)
      .map((id) => [photos.get(id).lat, photos.get(id).lon]);
    map.fitBounds(bounds, { padding: [36, 36], maxZoom: 12 });
    fitted = true;
  }
  fillPanel(Boolean(keepDirty));
  renderList();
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
  img.src = thumbUrl(id, 256);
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
  const kind = GeoPhotoSave.photoDotKind(photo, saveContext(photo));
  dot.className = "dot" + (kind === "unsaved" ? " unsaved" : kind === "saved" ? " on" : "");
  if (kind === "unsaved") dot.title = "Unsaved";
  else if (kind === "saved") dot.title = "Saved";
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
    if (!selected.has(id)) {
      selectOnly(id);
      fillPanel();
    }
    event.dataTransfer.setData("text/plain", [...selected].join("\n"));
    event.dataTransfer.effectAllowed = "copy";
  });
  button.addEventListener("dragend", () => {
    renderList();
    renderMarkers();
  });
  return button;
}

function select(id, ids, event) {
  if (event.shiftKey && anchor && ids.includes(anchor)) {
    const start = ids.indexOf(anchor);
    const end = ids.indexOf(id);
    const [low, high] = start < end ? [start, end] : [end, start];
    if (!event.ctrlKey && !event.metaKey) {
      selected.clear();
      selectionOrder = [];
    }
    for (let index = low; index <= high; index += 1) rememberSelected(ids[index]);
    rememberSelected(id);
    previewTop = id;
  } else if (event.ctrlKey || event.metaKey) {
    if (selected.has(id)) forgetSelected(id);
    else rememberSelected(id);
    previewTop = lastSelectedId();
    anchor = id;
  } else {
    selectOnly(id);
  }
  fillPanel();
  renderList();
  renderMarkers();
}

function selectOnly(id) {
  selected.clear();
  selectionOrder = [];
  rememberSelected(id);
  anchor = id;
  previewTop = id;
}

function rememberSelected(id) {
  selected.add(id);
  selectionOrder = selectionOrder.filter((item) => item !== id);
  selectionOrder.push(id);
}

function forgetSelected(id) {
  selected.delete(id);
  selectionOrder = selectionOrder.filter((item) => item !== id);
}

function lastSelectedId() {
  for (let index = selectionOrder.length - 1; index >= 0; index -= 1) {
    const id = selectionOrder[index];
    if (selected.has(id) && photos.has(id)) return id;
  }
  const ids = selectedIds();
  return ids.length ? ids[ids.length - 1] : null;
}

function selectedIds() {
  const ids = order.filter((id) => selected.has(id));
  for (const id of selected) {
    if (photos.has(id) && !ids.includes(id)) ids.push(id);
  }
  return ids;
}

function selectionKey() {
  return [...selected].sort().join("\n");
}

function lookupStillCurrent(generation, folder, selection) {
  return generation === lookupGeneration && folder === openFolder && selection === selectionKey();
}

function clearLookupProgress() {
  const box = document.getElementById("status");
  if (box.textContent === "Looking up each photo…") setStatus("");
}

function applyPendingSelect() {
  if (!pendingSelect.length) return;
  const ready = pendingSelect.filter((id) => photos.has(id));
  if (!ready.length) {
    if (!scanning) pendingSelect = [];
    return;
  }
  selected.clear();
  selectionOrder = [];
  for (const id of ready) rememberSelected(id);
  previewTop = ready[ready.length - 1];
  anchor = previewTop;
  if (ready.length === pendingSelect.length || !scanning) pendingSelect = [];
  fillPanel();
  renderList();
  const row = document.querySelector("#list .photo.selected");
  if (row) row.scrollIntoView({ block: "nearest" });
}

function selectShown() {
  selected.clear();
  selectionOrder = [];
  const ids = visibleIds();
  for (const id of ids) rememberSelected(id);
  previewTop = ids.length ? ids[ids.length - 1] : null;
  fillPanel();
  renderList();
  renderMarkers();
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
      fillPanel();
      renderList();
      renderMarkers();
    });
    marker.addTo(photoLayer);
  }
}

function refreshMarkerColors() {
  renderMarkers();
  renderHeading();
}

function thumbUrl(id, size) {
  return `/api/thumb?id=${encodeURIComponent(id)}&size=${size}&v=2&token=${tokenQuery}`;
}

function toggleSidebar(side) {
  const workspace = document.querySelector(".workspace");
  const hidden = workspace.classList.toggle(side === "left" ? "hide-left" : "hide-right");
  const button = document.getElementById(side === "left" ? "toggle-photos" : "toggle-selection");
  button.setAttribute("aria-pressed", hidden ? "false" : "true");
  window.requestAnimationFrame(() => map.invalidateSize());
}

function schedulePreviewRetry() {
  window.clearTimeout(previewRetryTimer);
  previewRetryTimer = window.setTimeout(() => {
    previewKey = "";
    renderPreview();
  }, 2000);
}

function releasePreviewUrls() {
  for (const url of previewObjectUrls) URL.revokeObjectURL(url);
  previewObjectUrls = [];
}

function previewLoadCurrent(img, generation) {
  return generation === previewGeneration && img.isConnected;
}

async function loadPreviewImage(img, id, generation) {
  try {
    const response = await fetch(thumbUrl(id, 720));
    if (!previewLoadCurrent(img, generation)) return;
    if (!response.ok) {
      schedulePreviewRetry();
      return;
    }
    const blob = await response.blob();
    if (!previewLoadCurrent(img, generation)) return;
    const url = URL.createObjectURL(blob);
    previewObjectUrls.push(url);
    img.src = url;
    if ((response.headers.get("Cache-Control") || "").includes("no-store")) {
      schedulePreviewRetry();
    }
  } catch (_error) {
    if (previewLoadCurrent(img, generation)) schedulePreviewRetry();
  }
}

function previewIds() {
  const ids = selectedIds();
  const top = previewTop && ids.includes(previewTop) ? previewTop : ids[ids.length - 1];
  if (top) return [...ids.filter((id) => id !== top), top];
  return ids;
}

function renderPreview() {
  const box = document.getElementById("selection-preview");
  const ids = previewIds();
  const key = ids.join("\n");
  if (key === previewKey) return;
  window.clearTimeout(previewRetryTimer);
  previewGeneration += 1;
  const generation = previewGeneration;
  previewKey = key;
  releasePreviewUrls();
  box.replaceChildren();
  box.classList.remove("single", "pile");
  if (!ids.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  if (ids.length === 1) {
    box.classList.add("single");
    const img = document.createElement("img");
    img.alt = photos.get(ids[0]).name;
    loadPreviewImage(img, ids[0], generation);
    box.append(img);
    return;
  }
  box.classList.add("pile");
  const shown = ids.slice(-4);
  shown.forEach((id, index) => {
    const img = document.createElement("img");
    img.alt = index === shown.length - 1 ? photos.get(id).name : "";
    loadPreviewImage(img, id, generation);
    const depth = shown.length - 1 - index;
    img.style.left = `${depth * 10}px`;
    img.style.top = `${depth * 10}px`;
    img.style.zIndex = String(index + 1);
    img.style.transform = depth ? `rotate(${depth % 2 ? -4 : 3}deg)` : "none";
    box.append(img);
  });
}

function fillPanel(keepDirty) {
  const items = [...selected].map((id) => photos.get(id)).filter(Boolean);
  renderPreview();
  document.getElementById("selection-label").textContent = items.length
    ? `${items.length} selected`
    : "Select photos, then drop them, assign a search result, or edit the fields.";
  for (const name of PANEL_FIELDS) {
    const input = document.getElementById(name);
    if (keepDirty && input.dataset.dirty === "1") continue;
    const values = items.map((item) => displayValue(item, name));
    const unique = [...new Set(values)];
    input.dataset.dirty = "0";
    if (!items.length || unique.length === 1) {
      input.value = unique[0] || "";
      input.placeholder = name === "coordinates" ? "39.7392, -104.9903" : "";
      input.dataset.mixed = "0";
    } else {
      input.value = "";
      input.placeholder = "Mixed";
      input.dataset.mixed = "1";
    }
  }
  renderHeading();
}

function panelSnapshot() {
  const panel = {};
  for (const name of PANEL_FIELDS) {
    const input = document.getElementById(name);
    panel[name] = {
      value: input.value,
      dirty: input.dataset.dirty === "1",
      mixed: input.dataset.mixed === "1",
    };
  }
  return panel;
}

function saveContext(photo) {
  return {
    selected: selected.has(photo.id),
    panel: panelSnapshot(),
    pending: pendingPlaces.get(photo.id) || unsavedEdits.get(photo.id) || null,
  };
}

function displayValue(photo, name) {
  const pendingPlace = pendingPlaces.get(photo.id);
  const failed = pendingPlace ? null : unsavedEdits.get(photo.id);
  if (failed && Object.prototype.hasOwnProperty.call(failed, name)) {
    const value = failed[name];
    return value == null || value === "" ? "" : String(value);
  }
  if (name === "coordinates") {
    if (photo.lat == null || photo.lon == null || photo.lat === "" || photo.lon === "") return "";
    return formatCoordinates(photo.lat, photo.lon);
  }
  const pending = pendingPlaces.get(photo.id);
  if (pending && name !== "heading") {
    if (name === "altitude") {
      if (pending.altitude == null || pending.altitude === "" || pending.elevation_error) {
        const current = photo.altitude;
        if (current == null || current === "") return "";
        const number = Number(current);
        return Number.isFinite(number) ? String(Math.round(number * 1000) / 1000) : "";
      }
      const number = Number(pending.altitude);
      return Number.isFinite(number) ? String(Math.round(number * 1000) / 1000) : "";
    }
    if (PLACE_FIELDS.includes(name) && !pending.reverse_error) {
      const filled = pending[name];
      return filled == null || filled === "" ? "" : String(filled);
    }
  }
  const value = photo[name];
  if (value == null || value === "") return "";
  if (name === "altitude" || name === "heading") {
    const number = Number(value);
    return Number.isFinite(number) ? String(Math.round(number * 1000) / 1000) : "";
  }
  return String(value);
}

function formatCoordinates(lat, lon) {
  return `${Number(lat).toFixed(6)}, ${Number(lon).toFixed(6)}`;
}

function parseCoordinates(text) {
  const raw = String(text || "").trim();
  if (!raw) return null;
  const match = raw.match(/^([+-]?\d+(?:\.\d+)?)\s*[,;\s]\s*([+-]?\d+(?:\.\d+)?)$/);
  if (!match) return null;
  const lat = Number(match[1]);
  const lon = Number(match[2]);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
  return { lat, lon };
}

function panelCoordinates() {
  const input = document.getElementById("coordinates");
  if (input.dataset.mixed === "1" && input.dataset.dirty !== "1") return undefined;
  const raw = input.value.trim();
  if (!raw) return null;
  return parseCoordinates(raw);
}

function fieldText(name) {
  const input = document.getElementById(name);
  if (input.dataset.mixed === "1" && input.dataset.dirty !== "1") return undefined;
  return input.value;
}

function themeTileUrl(stamp) {
  const version = stamp ? `&v=${encodeURIComponent(stamp)}` : "";
  return `/api/theme-tile/{z}/{x}/{y}.png?token=${tokenQuery}${version}`;
}

function refreshThemeTiles(data) {
  const stamp = String(data.map_stamp || [
    data.background, data.foreground, data.accent, data.mode,
    data.blue, data.cyan, data.green, data.color4, data.color6,
    data.lighter_background, data.source,
  ].join("."));
  if (!themeLayer || stamp === themeStamp) return;
  themeStamp = stamp;
  themeLayer.setUrl(themeTileUrl(stamp));
}

function setBasemap(name) {
  const layers = { street: streetLayer, terrain: terrainLayer, theme: themeLayer };
  const next = layers[name];
  if (!next) return;
  for (const layer of Object.values(layers)) {
    if (map.hasLayer(layer)) map.removeLayer(layer);
  }
  next.addTo(map);
  next.bringToBack();
  activeBasemap = name;
  map.getContainer().classList.toggle("basemap-theme", name === "theme");
  for (const button of document.querySelectorAll("#basemap button")) {
    button.setAttribute("aria-pressed", button.dataset.style === name ? "true" : "false");
  }
}

function closeAssignMenu() {
  const menu = document.getElementById("assign-menu");
  menu.hidden = true;
  menu.replaceChildren();
  document.getElementById("assign").setAttribute("aria-expanded", "false");
}

function toggleAssignMenu() {
  const menu = document.getElementById("assign-menu");
  if (!menu.hidden) {
    closeAssignMenu();
    return;
  }
  if (!searchHits.length) {
    setStatus("Search for a place first. Search only moves the map.");
    return;
  }
  if (!selected.size) {
    setStatus("Select photos first.");
    return;
  }
  menu.replaceChildren();
  searchHits.forEach((hit) => {
    const item = document.createElement("button");
    item.type = "button";
    item.setAttribute("role", "menuitem");
    const name = document.createElement("span");
    name.className = "hit-name";
    name.textContent = hit.name;
    const meta = document.createElement("span");
    meta.className = "hit-meta";
    meta.textContent = `${hit.lat.toFixed(6)}, ${hit.lon.toFixed(6)}`;
    item.append(name, meta);
    item.addEventListener("click", () => {
      closeAssignMenu();
      dropAt([...selected], hit.lat, hit.lon);
    });
    menu.append(item);
  });
  menu.hidden = false;
  document.getElementById("assign").setAttribute("aria-expanded", "true");
}

function renderHeading() {
  if (!headingLayer) return;
  headingLayer.clearLayers();
  const panel = document.getElementById("heading");
  const typed = Number(panel.value);
  const usePanel = panel.dataset.dirty === "1" && panel.value !== "" && Number.isFinite(typed);
  const groups = new Map();
  for (const id of selected) {
    const photo = photos.get(id);
    if (!photo || !photo.has_gps) continue;
    const key = `${Number(photo.lat).toFixed(5)},${Number(photo.lon).toFixed(5)}`;
    if (!groups.has(key)) {
      groups.set(key, { lat: Number(photo.lat), lon: Number(photo.lon), heading: photo.heading });
    }
  }
  for (const group of groups.values()) {
    const own = group.heading == null || group.heading === "" ? null : Number(group.heading);
    const bearing = usePanel ? typed : (Number.isFinite(own) ? own : 0);
    drawHeading(group.lat, group.lon, bearing, !usePanel && !Number.isFinite(own));
  }
}

function drawHeading(lat, lon, bearing, unset) {
  const origin = L.latLng(lat, lon);
  const points = [origin];
  for (let delta = -16; delta <= 16; delta += 4) {
    points.push(offsetLatLng(origin, bearing + delta, 78));
  }
  const color = accent();
  const wedge = L.polygon(points, {
    color,
    weight: 1,
    fillColor: color,
    fillOpacity: unset ? 0.16 : 0.34,
    interactive: true,
  });
  const handle = L.circleMarker(offsetLatLng(origin, bearing, 86), {
    radius: 7,
    color,
    weight: 2,
    fillColor: getComputedStyle(document.documentElement).getPropertyValue("--fg").trim() || "#d3c6aa",
    fillOpacity: 1,
  });
  const start = (event) => {
    if (event.originalEvent) L.DomEvent.stop(event.originalEvent);
    map.dragging.disable();
    headingDrag = { origin, moved: false };
    map.getContainer().style.cursor = "grabbing";
  };
  wedge.on("mousedown", start);
  handle.on("mousedown", start);
  handle.bindTooltip("Drag to set true-north heading", { direction: "top" });
  wedge.addTo(headingLayer);
  handle.addTo(headingLayer);
}

function moveHeadingDrag(event, latlng) {
  if (!headingDrag) return;
  if (!event || event.buttons === 0) {
    endHeadingDrag();
    return;
  }
  headingDrag.moved = true;
  setHeadingFromPoint(headingDrag.origin, latlng);
}

function endHeadingDrag() {
  if (!headingDrag) return;
  headingDrag = null;
  map.dragging.enable();
  map.getContainer().style.cursor = "";
}

function setHeadingFromPoint(origin, latlng) {
  const rounded = Math.round(bearingBetween(origin, latlng) * 10) / 10;
  const input = document.getElementById("heading");
  input.value = String(rounded);
  input.dataset.dirty = "1";
  input.dataset.mixed = "0";
  input.placeholder = "";
  renderHeading();
  renderList();
}

function offsetLatLng(origin, bearing, pixels) {
  const point = map.latLngToContainerPoint(origin);
  const radians = bearing * Math.PI / 180;
  return map.containerPointToLatLng(L.point(
    point.x + Math.sin(radians) * pixels,
    point.y - Math.cos(radians) * pixels,
  ));
}

function bearingBetween(origin, latlng) {
  const lat1 = origin.lat * Math.PI / 180;
  const lat2 = latlng.lat * Math.PI / 180;
  const delta = (latlng.lng - origin.lng) * Math.PI / 180;
  const y = Math.sin(delta) * Math.cos(lat2);
  const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(delta);
  return (Math.atan2(y, x) * 180 / Math.PI + 360) % 360;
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
      searchHits = [];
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
    searchHits = data.hits;
    box.hidden = false;
    setStatus("Pick a result to move the map. Assign writes one of these places onto the selection.");
  } catch (error) {
    setStatus(error.message);
  }
}

function chooseHit(hit) {
  const box = document.getElementById("hits");
  box.hidden = true;
  box.replaceChildren();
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
  setStatus(`Map moved to ${hit.name}. Search did not write. Assign puts this place on the selected photos.`);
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
  const placeFound = PLACE_FIELDS.some((key) => key !== "country_code" && place[key]);
  if (place.reverse_error || !placeFound) notes.push("Place names were not found.");
  if (place.elevation_error) notes.push("Elevation was not found.");
  await submitWrite(body, notes.join(" "));
}

async function fillFromPanel() {
  const parsed = panelCoordinates();
  if (parsed === undefined) {
    await fillMixedSelection();
    return;
  }
  lookupGeneration += 1;
  pendingPlaces.clear();
  if (!parsed) {
    const raw = document.getElementById("coordinates").value.trim();
    setStatus(raw
      ? "Enter coordinates as a pair, such as 39.7392, -104.9903."
      : "Enter coordinates first, such as 39.7392, -104.9903.");
    return;
  }
  const { lat, lon } = parsed;
  document.getElementById("coordinates").value = formatCoordinates(lat, lon);
  setStatus("Looking up this point…");
  try {
    const { data } = await api("/api/reverse", { lat, lon });
    for (const id of selected) unsavedEdits.delete(id);
    const altitude = document.getElementById("altitude");
    if (data.altitude != null && data.altitude !== "") {
      altitude.value = String(data.altitude);
      altitude.dataset.dirty = "1";
      altitude.dataset.mixed = "0";
      altitude.placeholder = "";
    }
    if (!data.reverse_error) {
      for (const key of PLACE_FIELDS) {
        const input = document.getElementById(key);
        input.value = data[key] || "";
        input.dataset.dirty = "1";
        input.dataset.mixed = "0";
        input.placeholder = "";
      }
    }
    const placeFound = ["city", "state", "country", "sublocation"].some(
      (key) => data[key] != null && data[key] !== ""
    );
    if (data.reverse_error && data.elevation_error) {
      setStatus(data.reverse_error);
    } else if (data.reverse_error) {
      setStatus(`${data.reverse_error} Elevation was filled. Apply writes the panel.`);
    } else if (!placeFound && data.elevation_error) {
      setStatus("Place names were not found. Elevation was not found.");
    } else if (!placeFound) {
      setStatus("Place names were not found. Elevation was filled. Apply writes the panel.");
    } else if (data.elevation_error) {
      setStatus("Place fields filled. Elevation was not found. Apply writes the panel.");
    } else {
      setStatus("Place fields and elevation filled. Apply writes them.");
    }
    renderList();
  } catch (error) {
    setStatus(error.message);
  }
}

async function fillMixedSelection() {
  const ids = selectedIds();
  if (!ids.length) {
    setStatus("Select photos first.");
    return;
  }
  const generation = ++lookupGeneration;
  const folder = openFolder;
  const selection = selectionKey();
  setStatus("Looking up each photo…");
  try {
    const { data } = await api("/api/reverse-selection", { ids });
    if (!lookupStillCurrent(generation, folder, selection)) {
      if (generation === lookupGeneration) clearLookupProgress();
      return;
    }
    pendingPlaces.clear();
    const places = data.places || {};
    for (const [id, place] of Object.entries(places)) {
      pendingPlaces.set(id, place);
      unsavedEdits.delete(id);
    }
    for (const name of ["altitude", ...PLACE_FIELDS]) {
      document.getElementById(name).dataset.dirty = "0";
    }
    fillPanel(true);
    renderList();
    setStatus(data.message || "Place lookup finished. Apply writes them.");
  } catch (error) {
    if (!lookupStillCurrent(generation, folder, selection)) {
      if (generation === lookupGeneration) clearLookupProgress();
      return;
    }
    setStatus(error.message);
  }
}

function applySelection() {
  const ids = [...selected];
  if (!ids.length) {
    setStatus("Select photos first.");
    return;
  }
  if (pendingPlaces.size && panelCoordinates() === undefined) {
    applyPendingPlaces(ids);
    return;
  }
  const body = { ids, overwrite: "ask" };
  const parsed = panelCoordinates();
  if (parsed === undefined) {
    /* Mixed coordinates stay as they are on each photo. */
  } else if (parsed) {
    body.lat = parsed.lat;
    body.lon = parsed.lon;
    document.getElementById("coordinates").value = formatCoordinates(parsed.lat, parsed.lon);
  } else if (document.getElementById("coordinates").value.trim()) {
    setStatus("Enter coordinates as a pair, such as 39.7392, -104.9903.");
    return;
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

function applyPendingPlaces(ids) {
  const items = [];
  const altitude = fieldText("altitude");
  const heading = fieldText("heading");
  const sharedPlaces = {};
  for (const key of PLACE_FIELDS) {
    const value = fieldText(key);
    if (value !== undefined) sharedPlaces[key] = value;
  }
  for (const id of ids) {
    const pending = pendingPlaces.get(id);
    const item = { id };
    let changed = false;
    if (altitude !== undefined) {
      if (altitude === "") item.clear_altitude = true;
      else item.altitude = Number(altitude);
      changed = true;
    } else if (pending && pending.altitude != null && pending.altitude !== "" && !pending.elevation_error) {
      item.altitude = pending.altitude;
      changed = true;
    }
    if (heading !== undefined) {
      if (heading === "") item.clear_heading = true;
      else item.heading = Number(heading);
      changed = true;
    }
    for (const key of PLACE_FIELDS) {
      if (key in sharedPlaces) {
        item[key] = sharedPlaces[key];
        changed = true;
      } else if (pending && !pending.reverse_error) {
        item[key] = pending[key] || "";
        changed = true;
      }
    }
    if (changed) items.push(item);
  }
  if (!items.length) {
    setStatus("Nothing to apply.");
    return;
  }
  submitWrite({ items }, "");
}

function intendedWrites(body) {
  const intended = new Map();
  if (Array.isArray(body.items)) {
    for (const item of body.items) {
      const photo = photos.get(item.id);
      if (!photo) continue;
      intended.set(item.id, GeoPhotoSave.intendedFields(photo, { selected: false, pending: item }));
    }
    return intended;
  }
  for (const id of body.ids || []) {
    const photo = photos.get(id);
    if (!photo) continue;
    intended.set(id, GeoPhotoSave.intendedFields(photo, { selected: false, pending: body }));
  }
  return intended;
}

async function submitWrite(body, preface) {
  lookupGeneration += 1;
  const intended = intendedWrites(body);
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
      renderList();
      return;
    }
    const message = [preface, data.message].filter(Boolean).join(" ");
    setStatus(message);
    pendingPlaces.clear();
    for (const id of [...(data.written || []), ...(data.unchanged || []), ...(data.skipped || [])]) {
      unsavedEdits.delete(id);
    }
    for (const item of data.failed || []) {
      const fields = intended.get(item.id);
      if (fields) unsavedEdits.set(item.id, fields);
    }
    await refreshPhotos(false);
    if (unsavedEdits.size) {
      fillPanel();
      renderList();
    }
  } catch (error) {
    setStatus(error.message);
    for (const [id, fields] of intended) unsavedEdits.set(id, fields);
    fillPanel();
    renderList();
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
    document.getElementById("map-style").value = data.map_style || "theme";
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
    map_style: document.getElementById("map-style").value,
  };
  const key = document.getElementById("immich-key").value;
  if (key) body.immich_api_key = key;
  try {
    const { data } = await api("/api/settings", body);
    basemapChosen = true;
    setBasemap(data.map_style || "theme");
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

document.addEventListener("dragover", (event) => {
  if (!isFileDrag(event.dataTransfer)) return;
  event.preventDefault();
  document.body.classList.add("opening-drop");
}, true);
document.addEventListener("dragleave", (event) => {
  if (event.target === document.documentElement || event.target === document.body) {
    document.body.classList.remove("opening-drop");
  }
}, true);
document.addEventListener("drop", (event) => {
  const paths = fileDropPaths(event.dataTransfer);
  document.body.classList.remove("opening-drop");
  if (!paths.length) return;
  event.preventDefault();
  event.stopPropagation();
  openDropped(paths);
}, true);

applyTheme();
window.setInterval(applyTheme, 4000);
Promise.all([api("/api/settings"), api("/api/photos")])
  .then(async ([settings, photosNow]) => {
    const data = settings.data;
    if (!basemapChosen) setBasemap(data.map_style || "theme");
    if (photosNow.data.folder) {
      document.getElementById("path").value = photosNow.data.folder;
      await refreshPhotos(true, false);
      return;
    }
    if (data.last_folder) {
      document.getElementById("path").value = data.last_folder;
      return loadPath(data.last_folder);
    }
    return null;
  })
  .catch(() => {});
map.invalidateSize();
