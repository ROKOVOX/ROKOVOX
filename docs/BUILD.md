# Windows CLEAN package

Use an x64 Windows Python environment and install `requirements-build.txt`. From the matching BL-056E release-input bundle, place the accepted executable at `dist/BL-056E/candidate/ffmpeg.exe` and the matching archive at `dist/BL-056E/ffmpeg-9.1-win64-corresponding-source.zip`. Their SHA-256 values are in [FFmpeg-build.txt](../packaging/clean/licenses/FFmpeg-build.txt). This checkout does not ship those artifacts. Obtain the exact files from the maintainer's release-input bundle when it becomes available. The [build recipe](ffmpeg/build-ffmpeg.sh) and [reproduction notes](ffmpeg/REPRODUCE.md) describe the source and build environment.

Run the preflight from a clean Git checkout without a pre-existing destination.

```powershell
.\.venv\Scripts\python.exe -m scripts.portable_release --mode CLEAN --build-id local-clean --destination dist/local-clean
```

Add `--action Build` to package with PyInstaller. With an authorized private reference, add `--privacy-reference` and the local installation path for the scan-only comparison. Keep the corresponding FFmpeg source archive beside any published Windows ZIP. The Windows ZIP remains pending separate third-party provenance, licensing and release acceptance. See [third-party notices](../packaging/clean/licenses/THIRD-PARTY-NOTICES.md).
