Internal RC1. External distribution requires separate approval.

# ROKOVOX CLEAN Windows x64 — third-party notices

This inventory documents the planned Windows x64 package. Reconcile it with the final binary inventory before distribution.

| Component | Version and license |
|---|---|
| Qt runtime and plugins, PySide6 Essentials/Addons, Shiboken6 | 6.11.2. The wheels declare LGPL-3.0-only or GPL-2.0-only or GPL-3.0-only. Check each shipped Qt module and plugin for LGPL eligibility and bundled third-party notices. Qt uses replaceable shared libraries in this distribution. |
| FFmpeg executable, Rubber Band and statically linked runtime | FFmpeg 9.1, GPL-3.0-or-later as built. Rubber Band 4.0.0 uses its GPL option. The GCC Runtime Library Exception and MinGW-w64 notices are included. See FFmpeg-build.txt for artifact names and hashes. |
| CPython, standard library and extension modules | CPython 3.14.11 standard Windows x64, PSF License Version 2 and bundled notices in Python-3.14.11.txt, including libffi 3.4.4. |
| OpenSSL DLLs | 3.5.10, Apache-2.0. |
| NumPy and Pillow | NumPy 2.3.5 and Pillow 13.0.0, with bundled notices in the respective license files. |
| PyWinRT and PortAudio | PyWinRT 3.2.1, MIT. PortAudio Windows x64 standard build from sounddevice 0.5.6. See their notices. |
| Microsoft VC/UCRT | Microsoft redistribution terms apply. Final review for external distribution is pending. |

Qt PDF, QML and Quick are omitted from this CLEAN package. The Mesa llvmpipe DLL remains a software OpenGL fallback.

## Build environment inventory

The Python-wheels.txt file reproduces notices from the selected wheels. Some build inputs, including pip and the imageio-ffmpeg executable, are not part of the frozen application.

- altgraph 0.17.5
- anyio 4.16.0
- certifi 2026.11.20
- cffi 2.1.1
- comtypes 1.5.0
- dxcam 0.3.0
- h11 0.16.0
- httpcore 1.0.9
- httpx 0.28.1
- idna 3.22
- imageio-ffmpeg 0.6.0
- numpy 2.3.5
- packaging 26.4
- pefile 2024.8.26
- pillow 13.0.0
- pip 26.3.1
- pycparser 3.12
- pyinstaller 6.22.3
- pyinstaller-hooks-contrib 2026.7
- PySide6 6.11.2
- PySide6_Addons 6.11.2
- PySide6_Essentials 6.11.2
- python-socks 2.7.3
- pywin32-ctypes 0.2.3
- RapidFuzz 3.14.7
- screen-ocr 0.7.0
- setuptools 84.2.1
- shiboken6 6.11.2
- socksio 1.0.0
- sounddevice 0.5.6
- typing_extensions 4.16.0
- websockets 16.1.1
- winrt-runtime 3.2.1
- winrt-Windows.Foundation 3.2.1
- winrt-Windows.Foundation.Collections 3.2.1
- winrt-Windows.Globalization 3.2.1
- winrt-Windows.Graphics.Imaging 3.2.1
- winrt-Windows.Media.Ocr 3.2.1
- winrt-Windows.Storage.Streams 3.2.1

## Before external distribution

- **FFmpeg.** Offer the complete corresponding-source archive named in FFmpeg-build.txt alongside the Windows ZIP, with the SHA-256 listed there. [FFmpeg licensing](https://ffmpeg.org/legal.html).
- **Qt.** Confirm the license of every shipped Qt module and plugin and retain their third-party notices. Arrange corresponding Qt/PySide/Shiboken source delivery for this build or a compliant offer. Verify that recipients can install and run compatible modified libraries and exercise the LGPL rights. [Qt obligations](https://www.qt.io/development/open-source-lgpl-obligations), [Qt third-party notices](https://doc.qt.io/qt-6.11/licenses-used-in-qt.html), [Qt for Python](https://doc.qt.io/qtforpython-6/overviews/qtdoc-lgpl.html).
- **Other binaries and assets.** Verify Microsoft REDIST provenance, native components without exact source identification, the certifi MPL covered material and any distributor modifications to the Python trust bundle. Check Qt and FFmpeg nested dependency notices against their exact build inventories. [Microsoft REDIST](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files), [Python notices](https://docs.python.org/3.14/license.html), [PyInstaller exception](https://pyinstaller.org/en/stable/license.html).

## Replacing Qt libraries

Qt libraries are provided as separate DLLs. Recipients may modify or replace compatible Qt libraries and reverse engineer the combined work to debug those modifications under the applicable LGPL terms. With the application closed, replace libraries and plugins in a separate extraction under `_internal/PySide6` and `_internal/shiboken6`, keeping compatible Windows x64 versions, ABI and filenames. The corresponding source must include the versions, patches and build settings needed for these replacements. [Qt LGPL obligations](https://www.qt.io/development/open-source-lgpl-obligations).
