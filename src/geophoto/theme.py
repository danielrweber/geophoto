"""Colors and font from the active Omarchy theme.

Omarchy keeps the palette in colors.toml (background, foreground, accent).
When that file is not on this machine, the Everforest palette is the fallback
so the window is still the theme this desktop uses, not a phosphor HUD.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path

EVERFOREST = {
    "background": "#2d353b",
    "foreground": "#d3c6aa",
    "accent": "#7fbbb3",
    "muted": "#859289",
    "red": "#e67e80",
    "green": "#a7c080",
    "selection": "#3d484d",
    "lighter_background": "#343f44",
    "dark_background": "#232a2e",
    "mode": "dark",
}

DEFAULT_FONT = "JetBrainsMono Nerd Font"


def find_colors_path() -> Path | None:
    override = os.environ.get("GEOPHOTO_COLORS")
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    # Omarchy 4 keeps the live theme in state. Omarchy 3 used config.
    # Prefer those current files over any other colors.toml on disk.
    live = [
        Path.home() / ".local" / "state" / "omarchy" / "current" / "theme" / "colors.toml",
        Path.home() / ".config" / "omarchy" / "current" / "theme" / "colors.toml",
    ]
    for path in live:
        if path.is_file():
            return path
    bases = [
        Path.home() / ".config" / "omarchy",
        Path.home() / ".local" / "share" / "omarchy",
        Path.home() / ".local" / "state" / "omarchy",
    ]
    found: list[Path] = []
    for base in bases:
        if not base.is_dir():
            continue
        for path in base.rglob("colors.toml"):
            if path.is_file():
                found.append(path)
    if not found:
        return None
    found.sort(key=lambda path: (0 if "current" in path.parts else 1, len(path.parts), str(path)))
    return found[0]


def load_palette() -> dict[str, str]:
    palette = dict(EVERFOREST)
    path = find_colors_path()
    if path is None:
        palette["source"] = ""
        return palette
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        palette["source"] = ""
        return palette
    flat = _flatten(data)
    for key, value in flat.items():
        if isinstance(value, str) and value.strip():
            palette[key] = value.strip().strip('"').strip("'")
    for required in ("background", "foreground", "accent"):
        if required not in flat:
            palette[required] = EVERFOREST[required]
    # Keep Everforest red and green only when the theme named those colors.
    # Older palettes often have color1 and color2 instead.
    for named in ("red", "green"):
        if named not in flat:
            palette.pop(named, None)
    palette["source"] = str(path)
    return palette


def find_font() -> str:
    """Use the Omarchy font when that config exists, otherwise JetBrainsMono Nerd Font."""
    omarchy = Path.home() / ".config" / "omarchy"
    if not omarchy.is_dir():
        return DEFAULT_FONT
    candidates = []
    for path in omarchy.rglob("*"):
        if not path.is_file() or "font" not in path.name.lower():
            continue
        try:
            if path.stat().st_size > 8000:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "current" in path.parts:
            candidates.insert(0, text)
        else:
            candidates.append(text)
    for text in candidates:
        match = re.search(r'(?i)(?:family|name|font)\s*=\s*"([^"]+)"', text)
        if match:
            return match.group(1).strip()
        for line in text.splitlines():
            stripped = line.strip().strip('"').strip("'")
            if not stripped or stripped.startswith(("#", "[", ";")):
                continue
            if "/" in stripped or len(stripped) > 80:
                continue
            return re.sub(r"\s+\d+(?:\.\d+)?$", "", stripped)
    for relative in (".config/gtk-4.0/settings.ini", ".config/gtk-3.0/settings.ini"):
        path = Path.home() / relative
        if not path.is_file():
            continue
        match = re.search(r"(?i)gtk-font-name\s*=\s*(.+)", path.read_text(encoding="utf-8", errors="replace"))
        if match:
            return re.sub(r"\s+\d+(?:\.\d+)?$", "", match.group(1).strip())
    hypr = Path.home() / ".config" / "hypr" / "hyprland.conf"
    if hypr.is_file():
        match = re.search(
            r"(?i)font[_-]?family\s*=\s*([^\n#]+)",
            hypr.read_text(encoding="utf-8", errors="replace"),
        )
        if match:
            return match.group(1).strip().strip('"')
    return DEFAULT_FONT


MIN_TEXT_CONTRAST = 4.5
MIN_DOT_CONTRAST = 3.0
_DARK_INK = "#1c1c1c"
_LIGHT_INK = "#f4f1ea"


def theme_payload() -> dict[str, str]:
    palette = readable_palette(load_palette())
    palette["font"] = find_font()
    return palette


def readable_palette(palette: dict[str, str]) -> dict[str, str]:
    """Keep the live theme colors, and replace text that would be too close to its surface."""
    readable = dict(palette)
    background = _hex(readable.get("background")) or EVERFOREST["background"]
    mode = str(readable.get("mode") or "").strip().lower()
    if mode not in {"light", "dark"}:
        mode = "light" if _luminance(background) > 0.55 else "dark"
    readable["mode"] = mode
    readable["background"] = background

    foreground = _hex(readable.get("foreground")) or ""
    if not foreground or _contrast(foreground, background) < MIN_TEXT_CONTRAST:
        foreground = _ink_for(background, mode)
    readable["foreground"] = foreground

    panel = _hex(readable.get("lighter_background")) or background
    if _contrast(foreground, panel) < MIN_TEXT_CONTRAST:
        panel = background
    readable["lighter_background"] = panel

    accent = _hex(readable.get("accent")) or foreground
    readable["accent"] = accent
    selection = _hex(readable.get("selection")) or _mix(accent, background, 0.28)
    readable["selection"] = selection

    surfaces = (background, panel, selection)
    muted = _hex(readable.get("muted")) or ""
    if not muted or any(_contrast(muted, surface) < MIN_TEXT_CONTRAST for surface in surfaces):
        muted = _readable_muted(foreground, surfaces)
    readable["muted"] = muted

    field = _hex(readable.get("dark_background")) or background
    if _contrast(foreground, field) < MIN_TEXT_CONTRAST:
        field = background
    readable["field"] = field

    on_accent = background if _contrast(background, accent) >= MIN_TEXT_CONTRAST else _best_ink(accent)
    if _contrast(on_accent, accent) < MIN_TEXT_CONTRAST:
        on_accent = _best_ink(accent)
    readable["on_accent"] = on_accent

    readable["dot_red"] = _readable_indicator(
        readable.get("red") or readable.get("color1") or readable.get("bright_red"),
        surfaces,
        EVERFOREST["red"],
        foreground,
    )
    readable["dot_green"] = _readable_indicator(
        readable.get("green") or readable.get("color2") or readable.get("bright_green"),
        surfaces,
        EVERFOREST["green"],
        foreground,
    )
    return readable


def _readable_indicator(
    color: str | None,
    surfaces: tuple[str, ...],
    fallback: str,
    foreground: str,
) -> str:
    """Keep a theme red or green when the photo-row dot would still stand out."""
    for candidate in (_hex(color), _hex(fallback)):
        if candidate and all(_contrast(candidate, surface) >= MIN_DOT_CONTRAST for surface in surfaces):
            return candidate
    base = _hex(color) or _hex(fallback) or foreground
    for target in (foreground, "#000000", "#ffffff"):
        for share in (0.35, 0.5, 0.65, 0.8, 1.0):
            mixed = _mix(target, base, share)
            if all(_contrast(mixed, surface) >= MIN_DOT_CONTRAST for surface in surfaces):
                return mixed
    return _best_ink(surfaces[0])


def _readable_muted(foreground: str, surfaces: tuple[str, ...]) -> str:
    for share in (0.78, 0.86, 0.94, 1.0):
        candidate = _mix(foreground, surfaces[0], share)
        if all(_contrast(candidate, surface) >= MIN_TEXT_CONTRAST for surface in surfaces):
            return candidate
    return foreground


def _ink_for(background: str, mode: str | None) -> str:
    if mode == "light":
        preferred, other = _DARK_INK, _LIGHT_INK
    elif mode == "dark":
        preferred, other = _LIGHT_INK, _DARK_INK
    else:
        preferred, other = (_DARK_INK, _LIGHT_INK) if _luminance(background) > 0.55 else (_LIGHT_INK, _DARK_INK)
    if _contrast(preferred, background) >= MIN_TEXT_CONTRAST:
        return preferred
    if _contrast(other, background) >= MIN_TEXT_CONTRAST:
        return other
    return _best_ink(background)


def _best_ink(background: str) -> str:
    candidates = (_DARK_INK, _LIGHT_INK, "#000000", "#ffffff")
    return max(candidates, key=lambda ink: _contrast(ink, background))


def _hex(value: str | None) -> str:
    if not value:
        return ""
    text = str(value).strip().strip('"').strip("'")
    if not text.startswith("#"):
        text = f"#{text}"
    rgb = _rgb(text)
    if rgb is None:
        return ""
    return "#{:02x}{:02x}{:02x}".format(*rgb)


def _rgb(value: str) -> tuple[int, int, int] | None:
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) != 6:
        return None
    try:
        return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)
    except ValueError:
        return None


def _channel(value: int) -> float:
    scaled = value / 255
    if scaled <= 0.03928:
        return scaled / 12.92
    return ((scaled + 0.055) / 1.055) ** 2.4


def _luminance(value: str) -> float:
    rgb = _rgb(value)
    if rgb is None:
        return 0.0
    red, green, blue = (_channel(part) for part in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: str, second: str) -> float:
    lighter = max(_luminance(first), _luminance(second))
    darker = min(_luminance(first), _luminance(second))
    return (lighter + 0.05) / (darker + 0.05)


def _mix(foreground: str, background: str, share: float) -> str:
    front = _rgb(foreground)
    back = _rgb(background)
    if front is None or back is None:
        return foreground
    mixed = tuple(round(front[i] * share + back[i] * (1 - share)) for i in range(3))
    return "#{:02x}{:02x}{:02x}".format(*mixed)


def _flatten(data: dict, prefix: str = "") -> dict:
    flat: dict = {}
    for key, value in data.items():
        name = str(key)
        if isinstance(value, dict):
            flat.update(_flatten(value, name))
        else:
            flat[name] = value
    return flat
