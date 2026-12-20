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
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost"}:
        print("GeoPhoto only listens on localhost.", file=sys.stderr)
        return 1
    try:
        httpd, url = serve(args.host, args.port)
    except OSError as exc:
        print(f"Could not start GeoPhoto ({exc}).", file=sys.stderr)
        return 1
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
    return _run_gtk(url, holder)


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


def _run_gtk(url: str, holder: dict) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("WebKit", "6.0")
    from gi.repository import Gio, GLib, Gtk, WebKit

    GLib.set_prgname("app.geophoto.GeoPhoto")
    GLib.set_application_name("GeoPhoto")

    class App(Gtk.Application):
        def __init__(self) -> None:
            super().__init__(
                application_id="app.geophoto.GeoPhoto",
                flags=Gio.ApplicationFlags.NON_UNIQUE,
            )

        def do_activate(self) -> None:
            window = Gtk.ApplicationWindow(application=self, title="GeoPhoto")
            window.set_default_size(1280, 820)
            window.set_icon_name("geophoto")
            web = WebKit.WebView()
            settings = web.get_settings()
            settings.set_enable_javascript(True)
            settings.set_media_playback_requires_user_gesture(True)
            web.load_uri(url)
            window.set_child(web)
            holder["window"] = window
            window.present()

    app = App()
    try:
        return app.run([])
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
