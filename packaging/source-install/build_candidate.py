"""Build the source installer from a clean Git release commit."""

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
from zipfile import ZIP_DEFLATED, ZipFile


FFMPEG_SHA = "58866b2215c059c407c00b776b95ce47775ef4ca22cdba0db74cf40da0ac77ea"
FFMPEG_SOURCE_SHA = "bd6d4b634bd43f1bb49e7120bb99e9ad15c633624d6b850d1800bf1e4aee994c"
INSTALLER_FILES = (
    "Install.ps1", "Install.cmd", "Launch.cmd", "wheels.json", "runtime.lock",
    "START.en.md", "START.ru.md",
)
FFMPEG_NOTICES = (
    "FFmpeg-build.txt", "FFmpeg-upstream.md", "GCC-Runtime-Exception.txt",
    "GPL-3.0.txt", "MinGW-w64-CRT-COPYING.txt", "MinGW-w64-runtime.txt",
    "MinGW-w64.txt", "RubberBand-GPL-2.0.txt", "Winpthreads-COPYING.txt",
)
QT_REFERENCE_NOTICE = "LGPL-3.0.txt"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(source, ffmpeg, ffmpeg_source, output):
    if digest(ffmpeg) != FFMPEG_SHA or digest(ffmpeg_source) != FFMPEG_SOURCE_SHA:
        raise ValueError("FFmpeg release inputs do not match BL-056E")
    git = ["git", "-c", "core.autocrlf=false", "-C", str(source)]
    if subprocess.check_output([*git, "status", "--porcelain"]):
        raise ValueError("Build from a clean source checkout")
    source_commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    archive = subprocess.check_output([*git, "archive", source_commit])
    output.mkdir()
    payload = output / "installer"
    app = payload / "app"
    app.mkdir(parents=True)
    licenses = payload / "licenses"
    licenses.mkdir()
    installer_files = set()
    with tarfile.open(fileobj=io.BytesIO(archive)) as files:
        for member in files:
            if member.isdir():
                continue
            name = PurePosixPath(member.name)
            if not member.isfile() or name.is_absolute() or ".." in name.parts:
                raise ValueError("Invalid source archive path")
            if name.name in (*FFMPEG_NOTICES, QT_REFERENCE_NOTICE) and name.parent.as_posix() == "packaging/clean/licenses":
                destination = licenses / name.name
            elif name.parent.as_posix() == "packaging/source-install" and name.name in (*INSTALLER_FILES, "DEPENDENCIES.md"):
                installer_files.add(name.name)
                destination = licenses / name.name if name.name == "DEPENDENCIES.md" else payload / name.name
            elif name.parts[0] in ("desktop_app", "live_e2e", "config-templates", "docs") or name.as_posix() == "scripts/run_source.py" or name.as_posix() in ("LICENSE", "NOTICE", "README.md", "README.ru.md", "CHANGELOG.md", "SECURITY.md"):
                destination = app.joinpath(*name.parts)
                if name.suffix not in (".py", ".md", ".json", ".sh") and name.name not in ("LICENSE", "NOTICE"):
                    raise ValueError(f"Unexpected source asset: {name}")
            else:
                continue
            destination.parent.mkdir(exist_ok=True, parents=True)
            raw = files.extractfile(member).read()
            if destination.suffix == ".ps1":
                raw = raw.decode("utf-8").replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8-sig")
            destination.write_bytes(raw)
    if {p.name for p in licenses.iterdir()} != {*FFMPEG_NOTICES, QT_REFERENCE_NOTICE, "DEPENDENCIES.md"}:
        raise ValueError("Incomplete FFmpeg notices")
    if installer_files != {*INSTALLER_FILES, "DEPENDENCIES.md"}:
        raise ValueError("Incomplete committed installer files")
    version_source = (app / "desktop_app/version.py").read_text(encoding="utf-8")
    if "APP_VERSION = '1.0.0'" not in version_source:
        raise ValueError("Source version does not match the authorized release")
    (app / "BUILD_INFO.json").write_text(json.dumps({
        "mode": "CLEAN", "version": "1.0.0", "source_commit": source_commit,
        "build_id": "1.0.0-source",
    }) + "\n", encoding="utf-8")
    target = payload / "tools/ffmpeg/ffmpeg.exe"
    target.parent.mkdir(parents=True)
    shutil.copyfile(ffmpeg, target)
    zip_path = output / "ROKOVOX-1.0.0-source-install-win-x64.zip"
    with ZipFile(zip_path, "x", ZIP_DEFLATED) as package:
        for path in sorted(payload.rglob("*")):
            if path.is_file():
                package.write(path, path.relative_to(payload).as_posix())
    with ZipFile(zip_path) as package:
        if package.testzip() is not None:
            raise ValueError("ZIP CRC check failed")
        binaries = [name for name in package.namelist()
                    if PurePosixPath(name).suffix.lower() in (".dll", ".exe", ".pyd", ".whl", ".zip")]
        if binaries != ["tools/ffmpeg/ffmpeg.exe"]:
            raise ValueError("Unexpected binary in installer ZIP")
    source_copy = output / "ffmpeg-9.1-win64-corresponding-source.zip"
    shutil.copyfile(ffmpeg_source, source_copy)
    (output / "SHA256SUMS.txt").write_text(
        "".join(f"{digest(path)}  {path.name}\n" for path in (zip_path, source_copy)), encoding="ascii"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "ffmpeg", "ffmpeg_source", "output"):
        parser.add_argument(arg, type=Path)
    build(**vars(parser.parse_args()))
