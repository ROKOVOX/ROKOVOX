# Windows release preparation

The public release uses the source installer in `packaging/source-install`. The existing PyInstaller configuration is retained for internal use.

Use the accepted FFmpeg executable and its matching source ZIP. The [FFmpeg notice](../packaging/clean/licenses/FFmpeg-build.txt) records both SHA-256 values. Build inputs are obtained separately from the source repository. Use a clean Git checkout containing the desired release commit and Python 3.14.11 x64.

```powershell
python packaging/source-install/build_candidate.py . path-to-ffmpeg.exe path-to-ffmpeg-source.zip dist/release
```

The script generates the installation ZIP, the separate matching FFmpeg source ZIP and SHA256SUMS.txt. The app code and installation scripts are read from the exact clean Git commit. End users obtain Python and the locked wheels from their official publishers during installation.

Publish the two ZIP files and checksums together on the same release page after acceptance. See the [installer instructions](../packaging/source-install/START.en.md), [dependency notices](../packaging/source-install/DEPENDENCIES.md), [FFmpeg recipe](ffmpeg/build-ffmpeg.sh) and [reproduction notes](ffmpeg/REPRODUCE.md).
