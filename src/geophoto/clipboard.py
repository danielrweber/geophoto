"""Copy a coordinate string. Wayland uses wl-copy. macOS uses pbcopy."""

from __future__ import annotations

import shutil
import subprocess
import sys


class ClipboardError(Exception):
    pass


def clipboard_command() -> list[str]:
    if sys.platform == "darwin":
        return ["pbcopy"]
    return ["wl-copy"]


def copy_text(text: str) -> None:
    command = clipboard_command()
    if shutil.which(command[0]) is None:
        raise ClipboardError(f"{command[0]} is not installed, so the coordinates were not copied.")
    try:
        subprocess.run(command, input=text.encode("utf-8"), check=True, timeout=5)
    except subprocess.TimeoutExpired as exc:
        raise ClipboardError(f"{command[0]} did not finish, so the coordinates were not copied.") from exc
    except subprocess.CalledProcessError as exc:
        raise ClipboardError(f"{command[0]} failed, so the coordinates were not copied.") from exc
