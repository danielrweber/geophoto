"""geo: look up a place and copy the most likely coordinates."""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.history import FileHistory
from rich.console import Console
from rich.markup import escape
from rich.text import Text
from rich.theme import Theme

from geophoto import __version__
from geophoto.ascii_map import MapDataError, render_map
from geophoto.clipboard import ClipboardError, clipboard_command, copy_text
from geophoto.formats import FORMATS, format_coord
from geophoto.geocode import PROVIDERS, GeocodeError, Hit, lookup, resolve_provider

THEMES = {
    "outdoor": Theme(
        {
            "title": "bold color(179)",
            "star": "bold color(178)",
            "coord": "bold color(223)",
            "src": "color(108)",
            "name": "color(187)",
            "dim": "color(245)",
            "prompt": "bold color(143)",
            "error": "bold color(167)",
            "ok": "color(143)",
            "map_land": "color(65)",
            "map_border": "color(144)",
            "map_water": "color(24)",
            "map_hit": "bold color(215)",
        }
    ),
    "mono": Theme(
        {
            "title": "bold",
            "star": "bold",
            "coord": "bold",
            "src": "dim",
            "name": "",
            "dim": "dim",
            "prompt": "bold",
            "error": "bold",
            "ok": "bold",
            "map_land": "",
            "map_border": "dim",
            "map_water": "dim",
            "map_hit": "bold reverse",
        }
    ),
}

SLASH = WordCompleter(
    [
        "/format",
        "/provider",
        "/theme",
        "/pick",
        "/copy",
        "/map",
        "/map zoom",
        "/settings",
        "/clear",
        "/help",
        "/quit",
    ],
    sentence=True,
)


class Session:
    def __init__(self, fmt: str, provider: str, theme: str, pick: int):
        self.fmt = fmt
        self.provider = provider
        self.theme = theme
        self.pick = pick
        self.hits: list[Hit] = []
        self.console = Console(theme=THEMES[theme], highlight=False, soft_wrap=True)

    def restyle(self) -> None:
        self.console = Console(theme=THEMES[self.theme], highlight=False, soft_wrap=True)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    fmt = args.format or os.environ.get("GEO_FORMAT") or "dd"
    theme = os.environ.get("GEO_THEME") or "outdoor"
    if fmt not in FORMATS:
        print(f"GEO_FORMAT must be one of: {', '.join(FORMATS)}", file=sys.stderr)
        return 1
    if theme not in THEMES:
        print("GEO_THEME must be outdoor or mono.", file=sys.stderr)
        return 1
    if args.n < 1:
        print("Pick must be 1 or greater.", file=sys.stderr)
        return 1
    session = Session(fmt=fmt, provider=args.provider, theme=theme, pick=args.n)
    query = " ".join(args.query).strip()
    if query and not args.interactive:
        return _oneshot(session, query)
    if query:
        _run_query(session, query)
    return _repl(session)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="geo",
        description="Look up a place and copy the most likely coordinates.",
    )
    parser.add_argument("query", nargs="*", help="Place, business, or address. Omit it to open the REPL.")
    parser.add_argument("-i", "--interactive", action="store_true", help="Open the REPL. A query is run first.")
    parser.add_argument("-n", type=int, default=1, help="Which hit to copy, starting at 1.")
    parser.add_argument(
        "-f",
        "--format",
        choices=FORMATS,
        help="dd (default), ddh, dms, or ddm. Overrides GEO_FORMAT.",
    )
    parser.add_argument(
        "--provider",
        choices=PROVIDERS,
        default="auto",
        help="auto (default), osm, nominatim, photon, or google.",
    )
    parser.add_argument("--version", action="version", version=f"geo {__version__}")
    return parser


def _oneshot(session: Session, query: str) -> int:
    try:
        result = lookup(query, session.provider)
    except GeocodeError as exc:
        session.console.print(str(exc), style="error")
        return 1
    session.hits = result.hits
    _print_header(session, query, result.provider)
    _print_hits(session)
    if not result.hits:
        return 1
    if session.pick > len(result.hits):
        session.console.print(
            f"There are only {len(result.hits)} hits. Nothing was copied.",
            style="error",
        )
        return 1
    return 0 if _copy_hit(session, session.pick) else 1


def _repl(session: Session) -> int:
    history = Path(os.environ.get("GEO_HISTORY", Path.home() / ".cache" / "geo_history"))
    history.parent.mkdir(parents=True, exist_ok=True)
    prompt = PromptSession(history=FileHistory(str(history)), completer=SLASH)
    session.console.print("geo  ·  /help for commands, /quit to leave", style="dim")
    while True:
        try:
            line = prompt.prompt(f"{session.fmt} · {session.provider} · {session.theme} · pick {session.pick} › ")
        except (EOFError, KeyboardInterrupt):
            session.console.print()
            return 0
        text = line.strip()
        if not text:
            continue
        if text.startswith("/"):
            if _command(session, text):
                return 0
            continue
        if text.isdigit():
            _copy_hit(session, int(text))
            continue
        _run_query(session, text)


def _command(session: Session, text: str) -> bool:
    parts = text.split()
    name = parts[0].lower()
    rest = parts[1:]
    if name in {"/quit", "/exit", "/q"}:
        return True
    if name == "/help":
        _help(session)
    elif name == "/clear":
        session.console.clear()
    elif name == "/settings":
        _settings(session)
    elif name == "/format" and rest and rest[0] in FORMATS:
        session.fmt = rest[0]
    elif name == "/format":
        session.console.print(f"Format is one of: {', '.join(FORMATS)}", style="error")
    elif name == "/provider" and rest and rest[0] in PROVIDERS:
        session.provider = rest[0]
    elif name == "/provider":
        session.console.print(f"Provider is one of: {', '.join(PROVIDERS)}", style="error")
    elif name == "/theme" and rest and rest[0] in THEMES:
        session.theme = rest[0]
        session.restyle()
    elif name == "/theme":
        session.console.print("Theme is outdoor or mono.", style="error")
    elif name == "/pick" and rest and rest[0].isdigit() and int(rest[0]) >= 1:
        session.pick = int(rest[0])
    elif name == "/pick":
        session.console.print("Usage: /pick N", style="error")
    elif name == "/copy":
        number = int(rest[0]) if rest and rest[0].isdigit() else session.pick
        _copy_hit(session, number)
    elif name == "/map":
        zoom = bool(rest and rest[0] == "zoom")
        _show_map(session, zoom)
    else:
        session.console.print("Unknown command. /help lists them.", style="error")
    return False


def _run_query(session: Session, query: str) -> None:
    try:
        result = lookup(query, session.provider)
    except GeocodeError as exc:
        session.console.print(str(exc), style="error")
        return
    session.hits = result.hits
    _print_header(session, query, result.provider)
    _print_hits(session)
    if result.hits and session.pick <= len(result.hits):
        _copy_hit(session, session.pick)
    elif result.hits:
        session.console.print(
            f"Pick is {session.pick}, and there are only {len(result.hits)} hits.",
            style="error",
        )


def _print_header(session: Session, query: str, provider: str) -> None:
    session.console.print(Text.assemble((query, "title"), ("  ·  ", "dim"), (provider, "src")))


def _print_hits(session: Session) -> None:
    if not session.hits:
        session.console.print("No matches.", style="error")
        return
    for index, hit in enumerate(session.hits, start=1):
        chosen = index == session.pick
        star = "★" if chosen else " "
        coord = format_coord(hit.lat, hit.lon, session.fmt)
        session.console.print(
            Text.assemble(
                (f"{star} ", "star" if chosen else "dim"),
                (f"{index}  ", "dim"),
                (f"{hit.source:<12}", "src"),
                (coord, "coord" if chosen else "name"),
            )
        )
        detail = hit.name
        if hit.kind:
            detail = f"{detail}  ({hit.kind})"
        session.console.print(Text(f"     {detail}", style="dim"))


def _copy_hit(session: Session, number: int) -> bool:
    if not session.hits:
        session.console.print("Look up a place first.", style="error")
        return False
    if number < 1 or number > len(session.hits):
        session.console.print(f"Hit {number} is not in this list.", style="error")
        return False
    hit = session.hits[number - 1]
    text = format_coord(hit.lat, hit.lon, session.fmt)
    try:
        copy_text(text)
    except ClipboardError as exc:
        session.console.print(str(exc), style="error")
        session.console.print(text, style="coord")
        return False
    session.console.print(f"Copied {text}", style="ok")
    return True


def _show_map(session: Session, zoom: bool) -> None:
    if not session.hits:
        session.console.print("Look up a place first.", style="error")
        return
    size = shutil.get_terminal_size(fallback=(80, 24))
    cols = min(100, max(40, size.columns - 2))
    rows = 22 if size.lines >= 30 else 16
    try:
        lines = render_map(session.hits, zoom=zoom, pick=session.pick, cols=cols, rows=rows)
    except MapDataError as exc:
        session.console.print(str(exc), style="error")
        return
    for line in lines:
        session.console.print(line)
    legend = Text()
    for index, hit in enumerate(session.hits, start=1):
        if index > 1:
            legend.append("   ", style="dim")
        legend.append(f"{index} ", style="map_hit" if index == session.pick else "dim")
        legend.append(hit.name.split(",")[0][:28], style="dim")
    session.console.print(legend)


def _settings(session: Session) -> None:
    rows = [
        ("format", session.fmt),
        ("provider", session.provider),
        ("theme", session.theme),
        ("pick", str(session.pick)),
        ("clipboard", " ".join(clipboard_command())),
        ("history", os.environ.get("GEO_HISTORY", str(Path.home() / ".cache" / "geo_history"))),
        ("GEO_FORMAT", os.environ.get("GEO_FORMAT") or ""),
        ("GEO_THEME", os.environ.get("GEO_THEME") or ""),
        ("GOOGLE_MAPS_API_KEY", "set" if os.environ.get("GOOGLE_MAPS_API_KEY", "").strip() else ""),
    ]
    for label, value in rows:
        session.console.print(Text.assemble((f"{label:<20}", "dim"), (escape(value), "name")))
    if session.provider == "auto":
        session.console.print(
            Text(f"auto currently resolves to {resolve_provider('auto')}.", style="dim")
        )


def _help(session: Session) -> None:
    session.console.print(
        "\n".join(
            [
                "A place name searches. The star is the hit that is copied.",
                "After a search, a bare number copies that hit.",
                "/format dd|ddh|dms|ddm",
                "/provider auto|osm|nominatim|photon|google",
                "/theme outdoor|mono",
                "/pick N          default hit to copy",
                "/copy N          copy hit N again",
                "/map             world map of the current hits",
                "/map zoom        fit the hits; state borders when they span under 90°",
                "/settings",
                "/clear",
                "/help",
                "/quit",
                "dd is signed decimal degrees. ddh, dms, and ddm use hemisphere letters.",
                "auto uses Nominatim and Photon unless GOOGLE_MAPS_API_KEY is set.",
            ]
        ),
        style="name",
    )


if __name__ == "__main__":
    raise SystemExit(main())
