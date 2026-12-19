# GeoPhoto

Geotag a folder of photos on a map, and look up coordinates from the terminal.

The window follows the active Omarchy theme: background, foreground, and accent from `colors.toml`, and the desktop font (JetBrainsMono Nerd Font when that is what Omarchy is using). The terminal command is `geo`.

## Install

From this directory:

```bash
chmod +x geo geophoto
mkdir -p ~/bin
ln -sfn "$(pwd)/geo" ~/bin/geo
ln -sfn "$(pwd)/geophoto" ~/bin/geophoto
```

Add `~/bin` to `PATH` if it is not already there (`~/.zshrc` or `~/.bashrc`):

```bash
export PATH="$HOME/bin:$PATH"
```

The first run of either command creates `.venv` in this directory, with access to system Python packages so GTK's `gi` module stays visible, and installs the libraries the code imports (`rich`, `prompt_toolkit`, Pillow). Later runs reuse that environment. Delete `.venv` to install it again. `geo` does not import GTK. Only `geophoto` rebuilds `.venv` when `gi` cannot be imported.

ExifTool does the metadata writes:

```bash
# Arch
sudo pacman -S perl-image-exiftool wl-clipboard
# Debian or Ubuntu
sudo apt install libimage-exiftool-perl wl-clipboard
```

The window is a GTK 4 / WebKitGTK client. On a Wayland session it is a native Wayland window. Hyprland draws the frame.

```bash
# Arch
sudo pacman -S gtk4 webkitgtk-6.0 python-gobject
# Debian or Ubuntu
sudo apt install gir1.2-gtk-4.0 gir1.2-webkit-6.0 python3-gi
```

A launcher can use `share/geophoto.desktop`. Set `Exec` to the absolute path of the `geophoto` script if `~/bin` is not on the graphical session's `PATH`.

`geo "El Salvador"` does not need a Google key. `GOOGLE_MAPS_API_KEY` is optional. When it is set, `auto` sends the lookup to Google. `--provider osm` stays on Nominatim and Photon either way.

## The window

`geophoto` opens the window. `--web` serves the same interface at `http://127.0.0.1:<port>/` without a window. The server listens only on localhost.

Open a folder. Subfolders are included. JPEG, HEIC/HEIF, DNG, and other common photo and raw types are listed. Filters above the list are the date taken and a missing-geotag switch.

Select photos and drag them onto the map. The drop writes immediately: the same coordinates for the selection, plus elevation and city, state or province, country, and sublocation from that point. The panel on the right edits those fields and the country code. Apply writes the panel to the selection.

Heading is true north, stored in `GPSImgDirection` with `GPSImgDirectionRef` = `T`. Type degrees in the panel, or drag the field around a selected photo's pin. The number and the field stay in step. Apply, a drop, or Assign writes that heading with the place.

If a selected photo already has GPS and the new point is different, GeoPhoto asks before overwriting. Skip leaves that file alone. Cancel writes nothing.

Search moves the map to a place, business, or address. It uses the same lookup as `geo` and does not write a photo. Pick one of the hits to zoom there. Assign, next to the search field, lists those same hits and writes the one you pick onto the selected photos, including the place names and elevation.

The map opens on Theme. The map control switches Street (OpenStreetMap), Terrain (OpenTopoMap), and Theme. Theme recolors the street tiles from the active Omarchy palette. Terrain keeps OpenTopoMap's own colors and can stay at the same close zoom as the other styles.

### What gets written

| Files | Where |
| --- | --- |
| JPEG, TIFF | EXIF GPS, IPTC place names, and the XMP twins, embedded |
| HEIC, HEIF, HIF, AVIF, PNG, WebP | EXIF GPS and XMP. No IPTC IIM (HEIC cannot store it) |
| DNG and other raw | Sidecar only, named `IMG_0001.DNG.xmp`. The raw bytes are not modified |

An existing sidecar is edited in place. GPS, elevation, heading, and place tags change; other XMP, such as develop settings, stays. Embedded JPEG and HEIC metadata is edited the same way, so unrelated EXIF, XMP, and IPTC is not wiped.

GPS is latitude, longitude, and altitude. Place names are city, state/province, country, country code, and sublocation. Heading is written only when the panel has one, and the reference is true north.

iPhone motion-photo HEICs are safer with ExifTool 13.49 or newer. Set `EXIFTOOL` to that binary if the system one is older. The window says so when it writes a HEIC with an older ExifTool.

The first write to a file is copied to `~/.local/share/geophoto/backups`. Later writes leave that copy as it was.

### Immich

Settings stores the server URL and API key in `~/.config/geophoto/settings.json` (mode 0600). The key is not in this repository.

After a successful write, GeoPhoto calls Immich's asset job `refresh-metadata` for the matching assets. That is the per-asset metadata refresh. It is not the bulk "Missing" extraction job, which skips files Immich has already indexed. If the URL or key is empty, the file is still written and the status line says Immich was not refreshed.

If Immich sees a different path than this computer (a Docker mount, for example), set the local prefix and the Immich prefix. A file is refreshed when the path or the file name matches one asset. Two assets with the same name and no path match are left alone.

### Theme

GeoPhoto reads the active Omarchy palette from `colors.toml` under `~/.config/omarchy`, preferring the theme linked from `current`. It uses `background`, `foreground`, and `accent`. The font comes from the Omarchy font setting, then the GTK font, then JetBrainsMono Nerd Font. `GEOPHOTO_COLORS` can point at a specific `colors.toml`.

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

On Linux the coordinates are copied with `wl-copy`. On macOS the same command uses `pbcopy`. The place name is not copied.

`/map` draws the hits on a Natural Earth 1:110m world. `/map zoom` fits them and draws state borders when the longitude span is under 90°.

## Tests

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests
```

Create the virtual environment first by running `./geo --help`, or `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
