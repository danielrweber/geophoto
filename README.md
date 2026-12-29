# GeoPhoto

Geotag a folder of photos on a map, and look up coordinates from the terminal.

The window follows the active Omarchy theme: background, foreground, accent, mode, and the other `colors.toml` colors, and the desktop font (JetBrainsMono Nerd Font when that is what Omarchy is using). Labels, fields, and buttons use the theme foreground. The Theme map paints land, water, roads, and labels from that same palette. If a theme color would sit too close to its background, GeoPhoto picks a contrasting color so the text stays readable. An open window picks up a theme change without a restart. The terminal command is `geo`.

## Install on Omarchy

Omarchy is Arch Linux. From this directory:

```bash
chmod +x geo geophoto
mkdir -p ~/bin
ln -sfn "$(pwd)/geo" ~/bin/geo
if [ ! -e ~/bin/geophoto ] || [ -L ~/bin/geophoto ]; then
  ln -sfn "$(pwd)/geophoto" ~/bin/geophoto
fi
```

Add `~/bin` to `PATH` if it is not already there (`~/.zshrc` or `~/.bashrc`):

```bash
export PATH="$HOME/bin:$PATH"
```

The first run of either command creates `.venv` in this directory, with access to system Python packages so GTK's `gi` module stays visible, and installs the libraries the code imports (`rich`, `prompt_toolkit`, Pillow). Later runs reuse that environment. Delete `.venv` to install it again. `geo` does not import GTK. Only `geophoto` rebuilds `.venv` when `gi` cannot be imported.

ExifTool does the metadata writes. `wl-copy` puts `geo` coordinates on the Wayland clipboard:

```bash
sudo pacman -S perl-image-exiftool wl-clipboard libheif
```

The window is a GTK 4 / WebKitGTK client. On a Wayland session it is a native Wayland window. Hyprland draws the frame.

```bash
sudo pacman -S gtk4 webkitgtk-6.0 python-gobject
```

On Debian or Ubuntu the same tools are `libimage-exiftool-perl`, `wl-clipboard`, `gir1.2-gtk-4.0`, `gir1.2-webkit-6.0`, and `python3-gi`. HEIC and HEIF list previews also need `libheif-examples` and a HEVC decoder such as `libheif-plugin-libde265`.

Install the launcher so GeoPhoto shows up in the applications menu and in search:

```bash
mkdir -p ~/bin ~/.local/share/applications ~/.local/share/dbus-1/services ~/.local/share/icons/hicolor/128x128/apps ~/.local/share/icons/hicolor/scalable/apps
if [ ! -e ~/bin/geophoto ] || [ -L ~/bin/geophoto ]; then
  ln -sfn "$(pwd)/geophoto" ~/bin/geophoto
fi
install -m 644 share/geophoto.png ~/.local/share/icons/hicolor/128x128/apps/geophoto.png
install -m 644 share/geophoto.svg ~/.local/share/icons/hicolor/scalable/apps/geophoto.svg
install -m 644 share/geophoto.png ~/.local/share/icons/hicolor/128x128/apps/app.geophoto.GeoPhoto.png
install -m 644 share/geophoto.svg ~/.local/share/icons/hicolor/scalable/apps/app.geophoto.GeoPhoto.svg
python3 - <<'PY'
from pathlib import Path

def desktop_exec(path: str) -> str:
    escaped = (
        path.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("`", "\\`")
        .replace("$", "\\$")
        .replace("%", "%%")
    )
    return f'"{escaped}"'

source = Path("share/geophoto.desktop").read_text()
launcher = str(Path.home() / "bin" / "geophoto")
target = Path.home() / ".local/share/applications/app.geophoto.GeoPhoto.desktop"
target.write_text(source.replace("Exec=geophoto", "Exec=" + desktop_exec(launcher), 1))
service = Path("share/app.geophoto.GeoPhoto.service").read_text()
service_target = Path.home() / ".local/share/dbus-1/services/app.geophoto.GeoPhoto.service"
service_target.write_text(service.replace("Exec=geophoto", "Exec=" + launcher, 1))
PY
rm -f ~/.local/share/applications/geophoto.desktop
update-desktop-database ~/.local/share/applications
gtk-update-icon-cache -f -t ~/.local/share/icons/hicolor
```

The desktop file is `share/geophoto.desktop`. It uses `Exec=geophoto %F`, `DBusActivatable=true`, and `StartupWMClass=app.geophoto.GeoPhoto`, which matches the window. The install saves it as `app.geophoto.GeoPhoto.desktop` and points the local copy at `~/bin/geophoto`, so the menu starts the same command as a normal `geophoto` launch. It also installs `~/.local/share/dbus-1/services/app.geophoto.GeoPhoto.service`, so Open With can start GeoPhoto through D-Bus when the calling app's GLib cannot find `gio-launch-desktop`. If `~/bin/geophoto` is already a wrapper, the install leaves that file alone. On Apple Silicon with the Asahi Vulkan driver, `geophoto` sets `GSK_RENDERER=cairo` unless a renderer is already chosen. When GeoPhoto is started from an AppDir or AppImage such as RapidRAW, `geophoto` drops that bundle's library and Python paths so the window still opens.

Omarchy's file manager is Files (`folio`). Install the Files plugin so a photo's right-click menu can open GeoPhoto. Files skips a plugin that is writable by anyone other than its owner, so the install copies the files and clears group and other write bits:

```bash
mkdir -p ~/.local/share/folio/plugins/geophoto
install -m 644 share/folio/geophoto/manifest.json ~/.local/share/folio/plugins/geophoto/manifest.json
install -m 755 share/folio/geophoto/open ~/.local/share/folio/plugins/geophoto/open
chmod go-w ~/.local/share/folio/plugins/geophoto ~/.local/share/folio/plugins/geophoto/manifest.json ~/.local/share/folio/plugins/geophoto/open
```

Restart Files, or press F5 in a Files window, so it reads the plugin. The plugin looks for `geophoto` on `PATH`, then `~/bin/geophoto`.

`geo "El Salvador"` does not need a Google key. `GOOGLE_MAPS_API_KEY` is optional. When it is set, `auto` sends the lookup to Google. `--provider osm` stays on Nominatim and Photon either way.

## The window

`geophoto` opens the window. `--web` serves the same interface at `http://127.0.0.1:<port>/` without a window. The server listens only on localhost. `geophoto photo.jpg` opens that photo's directory and selects the photo. A relative path is resolved from the directory where that command was run. A `file:` URI opens the same way. A second launch with another photo uses the window that is already open, including when both launches pin the same `--port`.

In Files, drag one photo onto the GeoPhoto window. GeoPhoto opens that photo and the other photos in the same directory. Subfolders of that directory stay closed. Dropping a folder still opens the folder and includes subfolders. Dragging photos from the GeoPhoto list onto the map still writes that map point.

Right-click a photo in Files and choose **Open in GeoPhoto**. That does the same thing as the drop: the photo's directory opens, and that photo is selected. **Open With** can also start GeoPhoto, because the desktop file lists the photo types. Double-click stays with the default picture viewer.

Open a folder. Subfolders are included. JPEG, HEIC/HEIF, DNG, and other common photo and raw types are listed. Each row shows a preview. HEIC and HEIF previews are decoded with libheif (`heif-convert`) when Pillow cannot open the file. Each Photos row has a dot. Red means that photo has an unsaved edit: the panel or a pending write differs from the file for coordinates, elevation, heading, city, state, country, country code, or sublocation. Fill place from coordinates only fills the panel, so a Fill that changes those fields stays red until Apply. Green means the photo is saved and has GPS. A muted gray dot means the photo is saved and has no coordinates. The word GPS still appears when the file has coordinates. The Selection panel does not use this dot. A successful write marks the photo saved. A failed write leaves it unsaved. Dropping photos on the map writes immediately, and the dot shows saved after that write succeeds. Filters above the list are the date taken and a missing-geotag switch. Select shown selects the photos those filters leave visible.

Photos and Selection in the top bar hide or show the left list and the right panel on their own. The map takes the freed space. Select photos and drag them onto the map. The drop writes immediately: the same coordinates for the selection, plus elevation and city, state or province, country, country code, and sublocation from that point when the lookup has them. When photos are selected, the right panel shows a preview at the top, the width of that panel. One photo shows that image. Several selected photos stack as a pile, with the most recently selected photo on top. Removing that photo puts the previous recent selection back on top. The panel below the preview edits those fields and the country code. Coordinates is one field. It shows a pair such as `13.714371, -89.285889`, and it accepts a pasted pair such as `39.7392, -104.9903`. Select the field to copy that pair. Fill place from coordinates looks up the pair in the panel and fills elevation, city, state or province, country, country code, and sublocation when the lookup has them. When the lookup has no city, City is filled from a named feature such as the place name or an aeroway. When country or country code is missing, those two fields are filled from a second country lookup. When the pin is offshore and that nearby lookup finds no place, Fill looks farther and fills the nearest coast, including the state, country, and country code when that lookup has them. A closer place, including a city, still wins over a distant coast. A geocoder HTTP error does not leave the place empty until that farther search has been tried. Fill replaces the place fields from that lookup, including a field the lookup leaves empty. If city, state, country, and sublocation are still empty, the status says the place names were not found. When several selected photos share one coordinate, that pin is looked up once and the panel is filled from it. When the selected photos have different coordinates, Fill looks up each distinct pin. Photos that share a pin still share one lookup. Nominatim stays at one request per second. Other lookups for those pins can run together, and elevation for several pins is requested from Open-Meteo in batches of at most 100 coordinates. GeoPhoto keeps a looked-up coordinate for the rest of the process, so a second Fill of the same pin does not repeat those calls. Photos with no coordinates are skipped and named in the status; the rest still fill. The side panel stays editable, and mixed fields stay mixed when the looked-up values differ. Selecting one of those photos then shows that photo's looked-up place. Fill only fills the panel. Apply writes the panel to the selection, or writes each photo's looked-up place when the coordinates are still mixed. On photos that already have coordinates, that same lookup and Apply refresh the place and elevation. If the new pair is different from a photo's current coordinates, GeoPhoto asks before overwriting.

Heading is true north, stored in `GPSImgDirection` with `GPSImgDirectionRef` = `T`. Type degrees in the panel, or drag the field around a selected photo's pin. A click on the field does not change the bearing. The drag ends if the button is released outside the window. The number and the field stay in step. Apply, a drop, or Assign writes that heading with the place.

If a selected photo already has GPS and the new point is different, GeoPhoto asks before overwriting. Skip leaves that file alone. Cancel writes nothing.

Search moves the map to a place, business, or address. It uses the same lookup as `geo` and does not write a photo. The result list stays inside the map and scrolls, so the photo list, the map, and the side panel stay reachable. Pick one of the hits to zoom there. The list then closes, and the query stays in the search bar. Assign, next to the search field, lists those same hits and writes the one you pick onto the selected photos, including elevation and city, state or province, country, country code, and sublocation when the lookup has them.

The map opens on Theme. Settings can change that default to Street, Terrain, or Theme, and the choice is saved. The map control switches Street (OpenStreetMap), Terrain (OpenTopoMap), and Theme for the current window. Theme starts from the street tiles and paints land, water, parks, roads, and labels with the live Omarchy palette. Terrain keeps OpenTopoMap's own colors and can stay at the same close zoom as the other styles.

At half width the photo list, map, and Selection panel stay side by side. The map keeps most of the space.

### What gets written

| Files | Where |
| --- | --- |
| JPEG, TIFF | EXIF GPS, IPTC place names, and the XMP twins, embedded |
| HEIC, HEIF, HIF, AVIF, PNG, WebP | EXIF GPS and XMP. No IPTC IIM (HEIC cannot store it) |
| DNG and other raw | Sidecar only, named like RapidRAW: `IMG_0001.xmp`. The raw bytes are not modified |

For a raw file, GeoPhoto reads and writes `photo.xmp` (the stem plus `.xmp`). If that file already exists, it is edited in place. GPS, elevation, heading, city, state, country, country code, and sublocation change. Title, description, keywords, rating, pick, develop settings, and every other existing tag stay. If a DNG comes straight off the camera and there is no XMP yet, GeoPhoto creates `photo.xmp` with those location fields. The new file is a normal XMP sidecar that RapidRAW can read and later update. GeoPhoto does not create `photo.dng.xmp`.

An older GeoPhoto `photo.dng.xmp` is still read when `photo.xmp` is missing. The next write puts the location into `photo.xmp` and leaves `photo.dng.xmp` where it is. If both files exist, `photo.xmp` is the sidecar that is edited, and `photo.dng.xmp` is not deleted. A partial `photo.xmp` still fills missing GPS, altitude, heading, and place names from the raw file or from `photo.dng.xmp`. Empty place fields clear only the place tags GeoPhoto owns, and a clear stays cleared even when the old value lived only on the raw file or on `photo.dng.xmp`.

JPEG and HEIC still embed location in the image. GeoPhoto does not write a RapidRAW JPEG `.xmp` sidecar. Embedded JPEG and HEIC metadata is edited in place, so unrelated EXIF, XMP, and IPTC is not wiped.

After a successful JPEG or HEIC write, GeoPhoto updates a sibling RapidRAW cache when one already exists. That cache is named like `photo.jpg.rrdata`. RapidRAW prefers it over the photo, so the GPS, altitude, heading, and place names in the cache are rewritten to match the file. Rating, flag, title, caption, develop adjustments, and unrelated EXIF stay. GeoPhoto does not create a `.rrdata` when RapidRAW has not written one.

GPS is latitude, longitude, and altitude. Place names are city, state/province, country, country code, and sublocation. Heading is written only when the panel has one, and the reference is true north.

iPhone motion-photo HEICs are safer with ExifTool 13.49 or newer. Set `EXIFTOOL` to that binary if the system one is older. The window says so when it writes a HEIC with an older ExifTool.

The first write to a file is copied to `~/.local/share/geophoto/backups`. Later writes leave that copy as it was. For a raw file, that backup is of `photo.xmp` when that sidecar already exists. A new raw sidecar has no original file to keep.

### Immich

Settings stores the default map view, the server URL, and the API key in `~/.config/geophoto/settings.json` (mode 0600). The key is not in this repository. Leave the key field blank to keep the saved key. Forget API key clears it. Theme stays the default map view until Settings chooses Street or Terrain.

After a successful write, GeoPhoto calls Immich's asset job `refresh-metadata` for the matching assets. That is the per-asset metadata refresh. It is not the bulk "Missing" extraction job, which skips files Immich has already indexed. If the URL or key is empty, the file is still written and the status line says Immich was not refreshed.

If Immich sees a different path than this computer (a Docker mount, for example), set the local prefix and the Immich prefix. A file is refreshed when the path or the file name matches one asset. Two assets with the same name and no path match are left alone.

### Theme

GeoPhoto reads the live Omarchy palette from `~/.local/state/omarchy/current/theme/colors.toml`, then `~/.config/omarchy/current/theme/colors.toml`. If neither file is there, it looks under `~/.config/omarchy`, `~/.local/share/omarchy`, and `~/.local/state/omarchy`, preferring a path with `current`. It uses `background`, `foreground`, `accent`, `mode`, and the other `colors.toml` colors, including named colors such as `blue`, `cyan`, `red`, and `green`, or `color0` through `color15` on older palettes. Labels, fields, and buttons take the foreground. The unsaved photo dot uses the theme red, and the saved GPS dot uses the theme green. If the foreground, muted labels, button text, or those dots would be too close to the surface behind them, the window uses a contrasting color instead. The Theme map uses that same palette: land follows the background, labels follow the foreground, roads follow the accent, water follows cyan or blue, and parks follow green. The open window checks that palette every few seconds, so a theme switch recolors the chrome and the Theme map without a restart. The font comes from the Omarchy font setting, then the GTK font, then JetBrainsMono Nerd Font. `GEOPHOTO_COLORS` can point at a specific `colors.toml`. If no palette is found, the window uses an Everforest fallback.

## `geo`

```text
geo                         REPL
geo "El Salvador"           print up to 5 hits, copy hit 1
geo -n 2 "Golden Gate"      copy hit 2
geo -f dms "Eiffel Tower"   degrees, minutes, seconds
geo --provider photon "…"   nominatim, photon, osm, google, or auto
```

`dd` (the default) is signed decimal degrees with six places, for example `13.794185, -88.896530`. `ddh`, `dms`, and `ddm` use hemisphere letters. `-f` wins over `GEO_FORMAT`. `GEO_THEME` is `outdoor` or `mono`.

Inside the REPL the prompt shows the format, provider, theme, and pick. A place name searches. A bare number copies that hit. `/format`, `/provider`, `/theme`, `/pick N`, `/copy N`, `/map`, `/map zoom`, `/settings`, `/clear`, `/help`, `/quit`.

`auto` and `osm` ask Nominatim and Photon for eight hits each, at the same time. Nominatim's list stays in its order. A Photon hit within 100 m is labeled `osm+photon` and does not move Nominatim's point. Other Photon hits are appended. The list is cut at five. The star is the hit that is copied. Up-arrow history is `~/.cache/geo_history`.

On Linux the coordinates are copied with `wl-copy`. On macOS the same command uses `pbcopy`. The place name is not copied. If the clipboard tool cannot run, the coordinates are still printed and the command exits 1.

`/map` draws the hits on a Natural Earth 1:110m world. `/map zoom` fits them and draws state borders when the longitude span is under 90°.

## Limits

- Theme recolors OpenStreetMap street tiles from the live Omarchy palette. It is not a separate vector style. Street keeps the original tiles, and Terrain is left as OpenTopoMap draws it.
- HEIC writes use EXIF and XMP, without IPTC. ExifTool older than 13.49 warns that iPhone motion photos want that version or newer.
- HEIC and HEIF list previews need a decoder that can read the file, usually libheif with HEVC support. Without that decoder the row shows a plain placeholder.
- Photon can fail on a network that closes its TLS connection. Nominatim still answers, and `osm` keeps those hits.
- `wl-copy` needs a Wayland session. Without one, `geo` still prints the coordinates.

## Tests

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
```

Create the virtual environment first by running `./geo --help`, or `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
