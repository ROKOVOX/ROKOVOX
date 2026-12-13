"""Source checkout and relocatable PyInstaller runtime paths."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from .personal_store import resolve_user_root


FROZEN = bool(getattr(sys, "frozen", False))
APP_ROOT = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parents[1]
RESOURCES = Path(getattr(sys, "_MEIPASS", APP_ROOT)) / "resources"
USER_ROOT = resolve_user_root(APP_ROOT, frozen=FROZEN, environ=os.environ, args=sys.argv[1:])
DATA = USER_ROOT / "data"
LOGS = USER_ROOT / "logs"
CREDENTIALS = USER_ROOT / ".env"


def prepare_portable_data() -> None:
    """Create missing writable defaults; never replace existing user files."""
    LOGS.mkdir(parents=True, exist_ok=True)
    if USER_ROOT != APP_ROOT:
        return  # The managed store was validated and published by migration.
    DATA.mkdir(parents=True, exist_ok=True)
    from .build_info import read_build_info

    clean = read_build_info(APP_ROOT).get('mode') == 'CLEAN'
    defaults = ("config.json",) if clean else (
        "config.json", "characters.json", "subtitle-profile.json", "dialogue-scheduler.json")
    for name in defaults:
        target = DATA / name
        if not target.exists():
            shutil.copyfile(RESOURCES / name, target)
    if not clean:
        (DATA / "tts-cache").mkdir(exist_ok=True)


def ffmpeg_executable() -> str:
    if FROZEN:
        binary = APP_ROOT / "tools" / "ffmpeg" / "ffmpeg.exe"
        if not binary.is_file():
            raise FileNotFoundError(f"Portable FFmpeg is missing: {binary}")
        return str(binary)
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()
