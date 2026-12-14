# -*- mode: python ; coding: utf-8 -*-
"""Windowed, relocatable onedir build; no secrets are bundled."""

from PyInstaller.utils.hooks import collect_submodules
from os import environ
from pathlib import Path
from runpy import run_path
import ssl
from sysconfig import get_platform

snapshot = Path(SPECPATH)
version_tools = run_path(str(snapshot / 'scripts/windows_version.py'))
windows_version = version_tools['version_resource'](version_tools['snapshot_version'](snapshot))

# This Python runtime loads this adjacent resource in SSLContext.__new__.
# Preserve its existing trust behavior in the frozen runtime as well.
ssl_resource = Path(ssl.__file__).with_name("codex-rejected-cas.pem")
ssl_datas = [(str(ssl_resource), ".")] if ssl_resource.is_file() else []
mode = environ.get('ROKOVOX_BUILD_MODE', 'PERSONAL')
if mode not in ('CLEAN', 'PERSONAL'):
    raise ValueError('Unknown ROKOVOX build mode')
clean_x64 = mode == 'CLEAN' and get_platform() == 'win-amd64'
personal_datas = [
    ('config-templates/characters.json', 'resources'),
    ('resources/game-profiles/gtavi.json', 'resources/game-profiles'),
    ('packaging/clean/voice-profile.json', 'resources'),
] if mode == 'PERSONAL' else []

winrt_modules = [name for name in collect_submodules('winrt.windows') if name.startswith((
    'winrt.windows.foundation', 'winrt.windows.globalization', 'winrt.windows.graphics.imaging',
    'winrt.windows.media.ocr', 'winrt.windows.storage.streams'))]

a = Analysis(
    ['desktop_app/portable.py'],
    pathex=['.'],
    binaries=[],
    datas=[('config-templates/desktop-config.json', 'resources'),
           ('packaging/clean/subtitle-profile.json', 'resources'),
           ('config-templates/dialogue-scheduler.json', 'resources'),
           ('packaging/clean/npc-voice-pools.json', 'resources'),
           ] + personal_datas + ssl_datas,
    hiddenimports=winrt_modules + ['python_socks.async_.asyncio', 'socksio'],
    hookspath=['packaging/hooks'],
    hooksconfig={},
    runtime_hooks=['packaging/hooks/rthook_clean_audio.py'] if clean_x64 else [],
    excludes=['torch', 'tensorflow', 'matplotlib', 'cv2', 'google', 'cartesia',
              'elevenlabs', 'inworld', 'pytest', 'scipy', 'imageio_ffmpeg',
              'PySide6.QtVirtualKeyboard',
              'numpy._core.tests', 'numpy._core._multiarray_tests'] +
             [p.with_suffix('').as_posix().replace('/', '.') for folder in ('desktop_app','live_e2e','ttsbench','ps5_live','scripts')
              for p in Path(folder).rglob('test_*.py')] +
             ['desktop_app.u02_startup_smoke','desktop_app.portable_smoke','desktop_app.cast_smoke',
              'desktop_app.recovery_smoke'],
    noarchive=False,
)
# Seed new installations from the reviewed defaults, never a developer's settings.
# The runtime still expects resources/config.json; existing user files are preserved.
a.datas = [(str(Path('resources') / 'config.json') if Path(item[0]).as_posix() ==
            'resources/desktop-config.json' else item[0], *item[1:]) for item in a.datas]
# The installed sounddevice wheel also contains a macOS binary; it is not a
# Windows dependency. Keep jaraco.text's text resource: it is read at import.
a.datas = [item for item in a.datas if Path(item[0]).as_posix() not in (
    '_sounddevice_data/portaudio-binaries/libportaudio.dylib',)]
if clean_x64:
    # sounddevice selects the wheel DLL for the Python process architecture.
    excluded_portaudio = {
        f'_sounddevice_data/portaudio-binaries/libportaudio{arch}{suffix}.dll'
        for arch in ('32bit', 'arm64') for suffix in ('', '-asio')
    }
    excluded_portaudio.add('_sounddevice_data/portaudio-binaries/libportaudio64bit-asio.dll')
    a.binaries = [item for item in a.binaries
                  if Path(item[0]).as_posix().lower() not in excluded_portaudio]
    a.datas = [item for item in a.datas
               if Path(item[0]).as_posix().lower() not in excluded_portaudio]
# The developer's PATH includes Poppler's ICU 78 DLLs. Qt on this Windows
# installation needs the system icuuc.dll, whose exports are unsuffixed.
# Never ship a PATH-dependent ICU copy from an unrelated application.
a.binaries = [item for item in a.binaries if item[0].lower() not in ('icuuc.dll', 'icudt78.dll')]
a.binaries = [item for item in a.binaries
              if not Path(item[0]).name.startswith('_multiarray_tests.')]
# Qt hooks collect input contexts implicitly. Qt Widgets uses Windows keyboard input.
from scripts.portable_release import CLEAN_UNUSED_QT_FILES, EXCLUDED_RUNTIME_FILES

a.binaries = [item for item in a.binaries if Path(item[0]).name.lower() not in EXCLUDED_RUNTIME_FILES]
a.datas = [item for item in a.datas if Path(item[0]).name.lower() not in EXCLUDED_RUNTIME_FILES]
# CLEAN uses Qt Widgets and has no PDF image input. Keep software OpenGL.
if clean_x64:
    a.binaries = [item for item in a.binaries
                  if Path(item[0]).name.lower() not in CLEAN_UNUSED_QT_FILES]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='ROKOVOX',
          debug=False, bootloader_ignore_signals=False, strip=False,
          upx=False, console=False,
          version=windows_version)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LiveDub')
