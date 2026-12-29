/* Saved and unsaved photo-dot state. The Photos list uses this; the Selection panel does not. */
(function (root) {
  const SAVE_FIELDS = [
    "coordinates",
    "altitude",
    "heading",
    "city",
    "state",
    "country",
    "country_code",
    "sublocation",
  ];
  const PLACE_FIELDS = ["city", "state", "country", "country_code", "sublocation"];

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

  function formatNumber(value) {
    if (value == null || value === "") return "";
    const number = Number(value);
    return Number.isFinite(number) ? String(Math.round(number * 1000) / 1000) : "";
  }

  function textValue(value) {
    return value == null || value === "" ? "" : String(value);
  }

  function diskFields(photo) {
    const coordinates =
      photo.lat == null || photo.lon == null || photo.lat === "" || photo.lon === ""
        ? ""
        : formatCoordinates(photo.lat, photo.lon);
    return {
      coordinates,
      altitude: formatNumber(photo.altitude),
      heading: formatNumber(photo.heading),
      city: textValue(photo.city),
      state: textValue(photo.state),
      country: textValue(photo.country),
      country_code: textValue(photo.country_code),
      sublocation: textValue(photo.sublocation),
    };
  }

  function overlayPending(fields, pending) {
    if (!pending) return fields;
    const next = { ...fields };
    const snapshot = Object.prototype.hasOwnProperty.call(pending, "coordinates");
    if (pending.clear_altitude || (snapshot && (pending.altitude == null || pending.altitude === ""))) {
      next.altitude = "";
    } else if (pending.altitude != null && pending.altitude !== "" && !pending.elevation_error) {
      next.altitude = formatNumber(pending.altitude);
    }
    if (pending.clear_heading || (snapshot && (pending.heading == null || pending.heading === ""))) {
      next.heading = "";
    } else if (pending.heading != null && pending.heading !== "") {
      next.heading = formatNumber(pending.heading);
    }
    if (pending.lat != null && pending.lon != null && pending.lat !== "" && pending.lon !== "") {
      next.coordinates = formatCoordinates(pending.lat, pending.lon);
    } else if (pending.coordinates != null) {
      next.coordinates = normalizePanel("coordinates", pending.coordinates);
    }
    if (!pending.reverse_error) {
      for (const key of PLACE_FIELDS) {
        if (Object.prototype.hasOwnProperty.call(pending, key)) {
          next[key] = textValue(pending[key]);
        }
      }
    }
    return next;
  }

  function normalizePanel(name, value) {
    if (name === "coordinates") {
      const raw = String(value || "").trim();
      if (!raw) return "";
      const parsed = parseCoordinates(raw);
      return parsed ? formatCoordinates(parsed.lat, parsed.lon) : raw;
    }
    if (name === "altitude" || name === "heading") return formatNumber(value);
    return textValue(value);
  }

  function intendedFields(photo, context) {
    const pending = context && context.pending;
    let fields = overlayPending(diskFields(photo), pending);
    if (!context || !context.selected || !context.panel) return fields;
    const next = { ...fields };
    for (const name of SAVE_FIELDS) {
      const field = context.panel[name];
      if (!field) continue;
      if (field.mixed && !field.dirty) continue;
      next[name] = normalizePanel(name, field.value);
    }
    return next;
  }

  function fieldsDiffer(left, right) {
    return SAVE_FIELDS.some((name) => left[name] !== right[name]);
  }

  function photoUnsaved(photo, context) {
    return fieldsDiffer(diskFields(photo), intendedFields(photo, context || {}));
  }

  function photoDotKind(photo, context) {
    if (photoUnsaved(photo, context)) return "unsaved";
    if (photo && photo.has_gps) return "saved";
    return "missing";
  }

  const api = {
    SAVE_FIELDS,
    diskFields,
    intendedFields,
    photoUnsaved,
    photoDotKind,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.GeoPhotoSave = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
