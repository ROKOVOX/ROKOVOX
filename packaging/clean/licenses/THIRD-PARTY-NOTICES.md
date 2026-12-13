# ROKOVOX CLEAN Windows x64 — third-party notices

This inventory documents the planned Windows x64 package. Reconcile it with the final binary inventory before distribution.

| Component | Version and license |
|---|---|
| Qt runtime and plugins, PySide6 Essentials/Addons, Shiboken6 | 6.11.2. The wheels declare LGPL-3.0-only or GPL-2.0-only or GPL-3.0-only. Check each shipped Qt module and plugin for LGPL eligibility and bundled third-party notices. Qt uses replaceable shared libraries in this distribution. |
| FFmpeg executable, Rubber Band and statically linked runtime | FFmpeg 9.1, GPL-3.0-or-later as built. Rubber Band 4.0.0 uses its GPL option. The GCC Runtime Library Exception and MinGW-w64 notices are included. See FFmpeg-build.txt for artifact names and hashes. |
| CPython, standard library and extension modules | 3.12.14, PSF License Version 2 and bundled notices in Python-3.12.14.txt. |
| OpenSSL DLLs | 3.5.8, Apache-2.0. |
| PyInstaller bootloader and runtime code | 6.22.3, GPL with the distribution exception and file-specific Apache-2.0 terms in Python-wheels.txt. |
| NumPy | 2.2.6, BSD-3-Clause and bundled dependencies including OpenBLAS 0.3.29 ILP64. See numpy-LICENSE.txt from the verified wheel. |
| Pillow | 13.0.0 for the public source checkout, MIT-CMU and bundled component notices in pillow-LICENSE.txt from the verified wheel. |
| PyWinRT runtime and Foundation, Foundation.Collections, Globalization, Graphics.Imaging, Media.Ocr, Storage.Streams | 3.2.1, MIT. |
| sounddevice and PortAudio | 0.5.6, MIT. PortAudio reports V19.7.0-devel under the PortAudio license. CLEAN ships the standard Windows x64 library. |
| PyYAML, RapidFuzz, anyio, charset-normalizer, comtypes, dxcam, h11, socksio | 6.0.3, 3.14.6, 4.15.1, 3.5.1, 1.4.17, 0.3.0, 0.16.0 and 1.0.0, respectively. MIT. |
| Click, httpcore, HTTPX, idna, websockets | 8.5.0, 1.0.9, 0.28.1, 3.20 and 16.1.1, respectively. BSD-3-Clause. |
| cffi, certifi, python-socks, screen-ocr, sniffio, typing_extensions | 2.1.1 MIT-0, 2026.7.22 MPL-2.0, 2.7.3 Apache-2.0, 0.7.0 Apache-2.0, 1.3.1 MIT or Apache-2.0, 4.16.0 PSF-2.0. |
| Microsoft VC/UCRT runtime and API-set DLLs | VC binaries 14.29.30157.0, 14.40.33810.0 and 14.44.35211.0, UCRT 10.0.26100.4654. Microsoft redistribution terms apply. Verify the origin and REDIST-list entitlement for the particular DLLs. |
| libffi | Bundled CPython DLL with ABI 8, MIT. Exact source revision and binary provenance still to be verified. |

## Before external distribution

- **FFmpeg.** Offer the complete corresponding-source archive named in FFmpeg-build.txt alongside the Windows ZIP, with the SHA-256 listed there. [FFmpeg licensing](https://ffmpeg.org/legal.html).
- **Qt.** Confirm the license of every shipped Qt module and plugin and retain their third-party notices. Arrange corresponding Qt/PySide/Shiboken source delivery for this build or a compliant offer. Verify that recipients can install and run compatible modified libraries and exercise the LGPL rights. [Qt obligations](https://www.qt.io/development/open-source-lgpl-obligations), [Qt third-party notices](https://doc.qt.io/qt-6.11/licenses-used-in-qt.html), [Qt for Python](https://doc.qt.io/qtforpython-6/overviews/qtdoc-lgpl.html).
- **Other binaries and assets.** Verify Microsoft REDIST provenance, native components without exact source identification, the certifi MPL covered material and any distributor modifications to the Python trust bundle. Check Qt and FFmpeg nested dependency notices against their exact build inventories. [Microsoft REDIST](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files), [Python notices](https://docs.python.org/3.12/license.html), [PyInstaller exception](https://pyinstaller.org/en/stable/license.html).

## Replacing Qt libraries

Qt libraries are provided as separate DLLs. Recipients may modify or replace compatible Qt libraries and reverse engineer the combined work to debug those modifications under the applicable LGPL terms. With the application closed, replace libraries and plugins in a separate extraction under `_internal/PySide6` and `_internal/shiboken6`, keeping compatible Windows x64 versions, ABI and filenames. The corresponding source must include the versions, patches and build settings needed for these replacements. [Qt LGPL obligations](https://www.qt.io/development/open-source-lgpl-obligations).
