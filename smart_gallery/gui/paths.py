"""Where the desktop app keeps its data and how it launches the CLI. No Qt here."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sys
from pathlib import Path


def app_data_dir() -> Path:
    """Per-user app data folder (``$SG_APP_DATA``, else ``%LOCALAPPDATA%/SmartGallery``)."""
    override = os.environ.get("SG_APP_DATA")
    if override:
        path = Path(override)
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / "SmartGallery"
    path.mkdir(parents=True, exist_ok=True)
    return path


# The window/taskbar icon (built from the SVGs by packaging/make_icon.py).
APP_ICON = Path(__file__).resolve().parent / "resources" / "app_icon.ico"
# Groups the app's windows under its own taskbar button and icon, instead of
# python.exe's, when it runs from source.
APP_USER_MODEL_ID = "SmartGallery.Desktop"


def set_app_user_model_id() -> None:
    """Tell Windows this process is Smart Gallery (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    import ctypes

    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except AttributeError, OSError:
        pass


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def cli_command() -> list[str]:
    """argv prefix that runs the Smart Gallery CLI as a subprocess."""
    if is_frozen():
        return [str(Path(sys.executable).with_name("smart-gallery.exe"))]
    return [_console_python(), "-m", "smart_gallery.cli"]


def _console_python() -> str:
    """``sys.executable``, but python.exe in place of pythonw.exe.

    Opened from a shortcut the app runs under pythonw, which has no console.
    A job run with it would open a console window for every ExifTool call;
    under python.exe the job gets one hidden console its children share.
    """
    exe = Path(sys.executable)
    if exe.stem.lower() == "pythonw":
        console = exe.with_name("python" + exe.suffix)
        if console.is_file():
            return str(console)
    return sys.executable


def exiftool_available() -> bool:
    from smart_gallery.analysis.extract import _get_exiftool_path

    exe = _get_exiftool_path()
    return shutil.which(exe) is not None or Path(exe).is_file()


def faces_available() -> bool:
    """True when the 'faces' extra is installed (checked without importing it)."""
    return importlib.util.find_spec("insightface") is not None
