# ROKOVOX

[Русская версия](README.ru.md)

ROKOVOX is a free, open-source Windows application that voices game subtitles as they appear. It captures the selected video input, reads subtitles with Windows OCR, identifies configured speakers, and queues audio for playback.

- Create or import separate game profiles with their own characters, voice assignments and audio cache.
- Use ElevenLabs with your own account, key and authorized voices. The provider may charge for character usage.
- Use Offline mode to play compatible cached audio without an account or internet access. Lines missing from the cache are skipped.
- Use Test Mode to verify subtitle recognition and speaker routing before enabling synthesis.

## Install on Windows

Download the Windows source installer ZIP and SHA256SUMS.txt from the release page once available. Extract the ZIP, verify its checksum, and double-click Install.cmd. The installer obtains Python and pinned dependencies from their publishers. Launch ROKOVOX from the shortcut created in %LOCALAPPDATA%/ROKOVOX-Community/1.0.0. See the [installation instructions](packaging/source-install/START.en.md).

## Run from source

Use Windows 10/11 x64, Python 3.14.11 x64, an audio output and the installed Windows OCR language for your game. Live playback requires a compatible DirectShow video source such as a capture device or an active OBS Virtual Camera. Install a supported FFmpeg x64 with DirectShow and Rubber Band from a trusted source. FFmpeg 9.1 was used for acceptance. See [FFmpeg downloads](https://ffmpeg.org/download.html) and the [pinned CLEAN build inputs](docs/BUILD.md).

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip==26.3.1
.\.venv\Scripts\python.exe -m pip install --require-hashes -r packaging/source-install/runtime.lock
$env:IMAGEIO_FFMPEG_EXE = (Get-Item 'path-to-your-ffmpeg.exe').FullName
.\.venv\Scripts\python.exe -m scripts.run_source
```

The first window starts without a game. Create a profile or import a compatible ZIP you are authorized to use. See the [user guide](docs/USAGE.md) and [architecture](docs/ARCHITECTURE.md).

OCR can miss or misread subtitles, particularly when frames are blurry, obscured or outside the selected region. Voice output depends on the configured profiles and source material. See [the security notes](SECURITY.md) for the limit on billing protection after a crash.

## Windows distribution and license

The public Windows distribution uses the source installer. The historical PyInstaller configuration is retained for internal builds. The FFmpeg executable is delivered under the GPL together with access to its matching source archive. See [the release preparation instructions](docs/BUILD.md) and [dependency notices](packaging/source-install/DEPENDENCIES.md).

The original application source is licensed under [Apache-2.0](LICENSE). See [NOTICE](NOTICE) for attribution and the separate terms for branding, game materials and user audio.
