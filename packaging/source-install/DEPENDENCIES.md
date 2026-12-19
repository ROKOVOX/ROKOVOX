# License and download information

- ROKOVOX application code and its notices are in [LICENSE](../app/LICENSE) and [NOTICE](../app/NOTICE).
- This ZIP includes FFmpeg 9.1 with Rubber Band 4.0.0. Its GPL terms, notices and corresponding source instructions are in [FFmpeg-build.txt](FFmpeg-build.txt). The full matching source archive is a separate download.
- Python 3.14.11 is obtained from the [Python Software Foundation package on NuGet](https://www.nuget.org/packages/python/3.14.11). Its license and component notices are in the installed `python-package/tools/LICENSE.txt`.
- The [wheel manifest](../wheels.json) lists the original PyPI artifacts and SHA-256 digests. The wheels remain under their publishers' licenses. See the installed `.dist-info` directories for the materials supplied with each wheel. Qt and Shiboken are installed as separate shared libraries. See [Qt for Python licensing](https://doc.qt.io/qtforpython-6/overviews/qtdoc-lgpl.html) and the [LGPL text](LGPL-3.0.txt).
- The Windows installer downloads the NumPy and RapidFuzz wheels directly from PyPI, including the Microsoft runtime components distributed by their publishers. Microsoft DLLs are absent from this ZIP. See [Microsoft redistribution terms](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files).
