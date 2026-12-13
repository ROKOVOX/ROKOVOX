"""Initialize a neutral source checkout and enter the normal desktop UI."""

import os
from pathlib import Path
import shutil

from desktop_app.paths import APP_ROOT
from desktop_app.session import CONFIG
from desktop_app.single_instance import launch


def run():
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if not CONFIG.exists():
        shutil.copyfile(APP_ROOT / 'config-templates/desktop-config.json', CONFIG)
    from desktop_app.main import _run_gui
    return _run_gui()


if __name__ == '__main__':
    ffmpeg = Path(os.environ.get('IMAGEIO_FFMPEG_EXE', ''))
    if not ffmpeg.is_absolute() or ffmpeg.suffix.lower() != '.exe' or not ffmpeg.is_file():
        raise SystemExit('Set IMAGEIO_FFMPEG_EXE to the absolute path of a trusted FFmpeg executable.')
    raise SystemExit(launch(run))
