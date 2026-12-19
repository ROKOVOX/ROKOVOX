# ROKOVOX 1.0.0 for Windows x64

1. Extract the entire ZIP into a folder. Compare its SHA-256 with the checksum on the download page.
2. Double-click `Install.cmd`. You need an internet connection to fetch official Python and pinned Windows wheels from NuGet and PyPI. The script runs as the current user and verifies the downloads before installation.
3. Open `%LOCALAPPDATA%\ROKOVOX-Community\1.0.0\ROKOVOX.lnk`. You can copy that shortcut to your desktop. Keep the installation folder at its original path.

The application has its own Python environment. The shortcut launches the installed copy. If installation stops partway through, rename the incomplete folder and run the installer again. Keep existing application data if you have already used the installed copy.

For capture, configure a DirectShow source and install the game's OCR language in Windows. Cloud dubbing requires your own ElevenLabs account and can consume credits. Offline playback uses existing local audio. See [the user guide](app/docs/USAGE.md).

ROKOVOX source is provided under Apache-2.0. Python and the wheels are obtained from their publishers during installation and retain their license terms. The FFmpeg executable in this ZIP has its own GPL terms and notices in [licenses](licenses/FFmpeg-build.txt). Obtain the matching `ffmpeg-9.1-win64-corresponding-source.zip` from the same GitHub release page. Source access is free. The exact filenames and SHA-256 values are in the FFmpeg notice.
