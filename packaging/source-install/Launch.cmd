@echo off
setlocal
if not exist "%~dp0install.complete" exit /b 1
set "IMAGEIO_FFMPEG_EXE=%~dp0tools\ffmpeg\ffmpeg.exe"
set "PYTHON_JIT=0"
set "QT_PLUGIN_PATH="
set "QT_QPA_PLATFORM_PLUGIN_PATH="
start "" /D "%~dp0app" "%~dp0env\Scripts\pythonw.exe" -E -s -B -m scripts.run_source
