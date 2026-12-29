"""GeoPhoto window. GTK 4 and WebKitGTK on Wayland, with the page styled from colors.toml."""

from __future__ import annotations

import argparse
import os
import sys
import threading

from geophoto import __version__
from geophoto.server import serve


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="geophoto", description="Geotag photos on a map.")
    parser.add_argument("--web", action="store_true", help="Serve the interface without opening a window.")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--version", action="version", version=f"geophoto {__version__}")
    parser.add_argument("paths", nargs="*", help="A folder, or a photo whose directory should open.")
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost"}:
        print("GeoPhoto only listens on localhost.", file=sys.stderr)
        return 1
    try:
        httpd, url = serve(args.host, args.port)
    except OSError as exc:
        if not args.web and _have_display() and _gtk_imports() and _forward_to_running(args):
            return 0
        print(f"Could not start GeoPhoto ({exc}).", file=sys.stderr)
        return 1
    if args.paths:
        try:
            opened = httpd.state.library.open_targets(args.paths)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            httpd.server_close()
            return 1
        from geophoto.server import _remember_folder
        from pathlib import Path

        _remember_folder(Path(opened["path"]))
    print(f"GeoPhoto  {url}", flush=True)
    if args.web or not _have_display() or not _gtk_imports():
        if not args.web:
            _print_window_help()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print()
        return 0
    thread = threading.Thread(target=httpd.serve_forever, name="geophoto-http", daemon=True)
    thread.start()
    holder: dict = {}
    httpd.state.browse = _browser(holder)
    return _run_gtk(url, holder, httpd)


def _have_display() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


def _gtk_imports() -> bool:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("WebKit", "6.0")
        from gi.repository import Gtk, WebKit  # noqa: F401
    except Exception:
        return False
    return True


def _print_window_help() -> None:
    if not _have_display():
        print("No Wayland or X11 display. The interface is the URL above.", file=sys.stderr)
        return
    print(
        "The native window needs GTK 4 and WebKitGTK 6.\n"
        "  Arch: sudo pacman -S gtk4 webkitgtk-6.0 python-gobject\n"
        "  Debian or Ubuntu: sudo apt install gir1.2-gtk-4.0 gir1.2-webkit-6.0",
        file=sys.stderr,
    )


def _browser(holder: dict):
    from gi.repository import GLib, Gtk

    def browse() -> str | None:
        window = holder.get("window")
        if window is None:
            return None
        done = threading.Event()
        chosen: dict[str, str | None] = {"path": None}

        def on_result(dialog, result):
            try:
                folder = dialog.select_folder_finish(result)
                chosen["path"] = folder.get_path() if folder is not None else None
            except Exception:
                chosen["path"] = None
            finally:
                done.set()

        def start():
            dialog = Gtk.FileDialog(title="Open photo folder")
            dialog.select_folder(window, None, on_result)
            return False

        GLib.idle_add(start)
        done.wait(300)
        return chosen["path"]

    return browse


def _run_gtk(url: str, holder: dict, httpd) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gdk, Gio, GLib, Gtk, WebKit

    GLib.set_prgname("app.geophoto.GeoPhoto")
    GLib.set_application_name("GeoPhoto")

    class App(Gtk.Application):
        def __init__(self) -> None:
            super().__init__(
                application_id="app.geophoto.GeoPhoto",
                flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN,
            )

        def do_activate(self) -> None:
            window = holder.get("window")
            if window is not None:
                window.present()
                return
            window = Gtk.ApplicationWindow(application=self, title="GeoPhoto")
            window.set_default_size(1280, 820)
            window.set_icon_name("geophoto")
            web = WebKit.WebView()
            settings = web.get_settings()
            settings.set_enable_javascript(True)
            settings.set_media_playback_requires_user_gesture(True)
            web.load_uri(url)
            _accept_file_drops(web, httpd, holder)
            window.set_child(web)
            holder["window"] = window
            holder["web"] = web
            window.present()

        def do_open(self, files, _n_files, _hint) -> None:
            self.activate()
            paths = []
            for item in files:
                path = item.get_path() if item is not None else None
                if path:
                    paths.append(path)
            if paths:
                _open_in_window(httpd, holder, paths)

        def do_command_line(self, command_line) -> int:
            self.activate()
            arguments = list(command_line.get_arguments())[1:]
            parser = argparse.ArgumentParser(prog="geophoto", add_help=False)
            parser.add_argument("--web", action="store_true")
            parser.add_argument("--port", type=int, default=0)
            parser.add_argument("--host", default="127.0.0.1")
            parser.add_argument("paths", nargs="*")
            try:
                parsed = parser.parse_args(arguments)
            except SystemExit:
                return 1
            if parsed.paths:
                cwd = command_line.get_cwd()
                _open_in_window(httpd, holder, _absolute_paths(parsed.paths, cwd))
            return 0

    app = App()
    try:
        return app.run(sys.argv)
    except KeyboardInterrupt:
        return 0


def _open_in_window(httpd, holder: dict, paths: list[str]) -> None:
    from pathlib import Path

    from geophoto.server import _remember_folder

    try:
        opened = httpd.state.library.open_targets(paths)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return
    _remember_folder(Path(opened["path"]))
    _reload_page(holder)


def _reload_page(holder: dict) -> None:
    web = holder.get("web")
    if web is None:
        return
    script = "window.geophotoReload && window.geophotoReload()"
    try:
        web.evaluate_javascript(script, -1, None, None, None, None, None)
    except Exception:
        try:
            web.run_javascript(script, None, None, None)
        except Exception:
            return


def _accept_file_drops(web, httpd, holder: dict) -> None:
    from gi.repository import Gdk, Gio, GLib, Gtk

    def on_drop(_target, value, _x, _y) -> bool:
        paths = _paths_from_drop(value)
        if not paths:
            return False
        GLib.idle_add(lambda: _open_in_window(httpd, holder, paths) or False)
        return True

    def on_accept(_target, drop) -> bool:
        formats = drop.get_formats() if drop is not None else None
        if formats is None:
            return False
        try:
            if formats.contain_mime_type("text/uri-list"):
                return True
            file_list = getattr(Gdk, "FileList", None)
            if file_list is not None and formats.contain_gtype(file_list):
                return True
            if formats.contain_gtype(Gio.File):
                return True
        except Exception:
            return False
        return False

    for gtype in _drop_types(Gdk, Gio):
        target = Gtk.DropTarget.new(gtype, Gdk.DragAction.COPY)
        target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        target.connect("drop", on_drop)
        target.connect("accept", on_accept)
        web.add_controller(target)


def _drop_types(Gdk, Gio) -> list:
    types = []
    file_list = getattr(Gdk, "FileList", None)
    if file_list is not None:
        types.append(file_list)
    types.append(Gio.File)
    # text/uri-list from Files. A plain str target would also match the
    # photo list's text/plain drag onto the map.
    types.append(str)
    return types


def _paths_from_drop(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return _paths_from_uri_list(value)
    get_files = getattr(value, "get_files", None)
    if callable(get_files):
        paths = []
        for item in get_files() or []:
            path = item.get_path() if item is not None else None
            if path:
                paths.append(path)
        return paths
    get_path = getattr(value, "get_path", None)
    if callable(get_path):
        path = get_path()
        return [path] if path else []
    get_uri = getattr(value, "get_uri", None)
    if callable(get_uri):
        return _paths_from_uri_list(get_uri() or "")
    return []


def _paths_from_uri_list(text: str) -> list[str]:
    from geophoto.library import path_from_arg

    paths = []
    for line in str(text).splitlines():
        item = line.strip()
        if not item or item.startswith("#"):
            continue
        if not item.startswith("file:"):
            continue
        path = path_from_arg(item)
        if str(path):
            paths.append(str(path))
    return paths


def _absolute_paths(paths: list[str], cwd: str | None) -> list[str]:
    from pathlib import Path

    from geophoto.library import path_from_arg

    base = Path(cwd) if cwd else Path.cwd()
    resolved = []
    for raw in paths:
        path = path_from_arg(raw)
        if not path.is_absolute():
            path = base / path
        resolved.append(str(path))
    return resolved


def _forward_to_running(args) -> bool:
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, Gtk

    app = Gtk.Application(
        application_id="app.geophoto.GeoPhoto",
        flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE | Gio.ApplicationFlags.HANDLES_OPEN,
    )
    app.register()
    if not app.get_is_remote():
        return False
    argv = [sys.argv[0] if sys.argv else "geophoto"]
    if args.port:
        argv.extend(["--port", str(args.port)])
    if args.host and args.host != "127.0.0.1":
        argv.extend(["--host", args.host])
    argv.extend(_absolute_paths(args.paths, os.getcwd()))
    app.run(argv)
    return True


if __name__ == "__main__":
    raise SystemExit(main())
