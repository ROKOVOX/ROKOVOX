"""Video frames delivered at their original scene time, without pre-reading the MP4."""

from __future__ import annotations

import subprocess
import queue
import re
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Protocol

from PIL import Image

from desktop_app.paths import ffmpeg_executable

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

FPS = 12
CROP = (400, 846, 1120, 144)  # even dimensions for YUV420 input
FRAME_INTERVAL_HISTORY = 1024


class FrameIntervals:
    """Whole-capture aggregates and a bounded tail of frame intervals."""

    def __init__(self):
        self.recent = deque(maxlen=FRAME_INTERVAL_HISTORY)
        self.count = 0
        self.total = 0.0
        self.minimum = self.maximum = None

    def add(self, seconds):
        interval = round(seconds, 4)
        self.recent.append(interval)
        self.count += 1
        self.total += interval
        self.minimum = interval if self.minimum is None else min(self.minimum, interval)
        self.maximum = interval if self.maximum is None else max(self.maximum, interval)

    def summary(self):
        return {
            "frame_interval_count": self.count,
            "effective_fps": round(self.count / self.total, 2) if self.total > 0 else None,
            "min_frame_interval_s": self.minimum,
            "max_frame_interval_s": self.maximum,
            "median_frame_interval_s": round(statistics.median(self.recent), 4) if self.recent else None,
            "median_frame_interval_sample_count": len(self.recent),
        }


class CaptureSignalError(RuntimeError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class VideoFrame:
    scene_s: float
    wall_s: float
    image: Image.Image


class VideoSource(Protocol):
    def frames(self, origin: float, realtime: bool = True) -> Iterator[VideoFrame]: ...


def _close_capture(process, timeout, readers=()):
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=timeout)
        for reader in readers:
            reader.join(timeout=.25)
        if any(reader.is_alive() for reader in readers):
            raise RuntimeError('capture_reader_close_timeout')
    finally:
        try:
            process.stdout.close()
        finally:
            if process.stderr is not None:
                process.stderr.close()


class RealtimeFileVideoSource:
    def __init__(self, path: Path, fps: int = FPS, region=None, stop_event=None):
        self.path = Path(path)
        self.fps = fps
        self.region = region or CROP
        self.stop_event = stop_event

    def frames(self, origin: float, realtime: bool = True) -> Iterator[VideoFrame]:
        if not self.path.is_file():
            raise FileNotFoundError(self.path)
        x, y, width, height = self.region
        command = [ffmpeg_executable(), "-hide_banner", "-loglevel", "error",
                   "-i", str(self.path), "-vf", f"fps={self.fps},scale=1920:1080:flags=bicubic,crop={width}:{height}:{x}:{y}",
                   "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   bufsize=width * height * 3 * 2, creationflags=NO_WINDOW)
        assert process.stdout is not None
        frame_size = width * height * 3
        index = 0
        try:
            while True:
                if self.stop_event is not None and self.stop_event.is_set():
                    return
                parts = []
                left = frame_size
                while left:
                    part = process.stdout.read(left)
                    if not part:
                        break
                    parts.append(part)
                    left -= len(part)
                data = b"".join(parts)
                if not data:
                    break
                if len(data) != frame_size:
                    detail = process.stderr.read().decode("utf-8", "replace")[-800:] if process.stderr else ""
                    raise RuntimeError(f"Truncated video frame {len(data)}/{frame_size}: {detail}")
                scene_s = index / self.fps
                if realtime:
                    remaining = origin + scene_s - time.perf_counter()
                    if remaining > 0:
                        time.sleep(remaining)
                yield VideoFrame(scene_s, time.perf_counter() - origin,
                                 Image.frombytes("RGB", (width, height), data))
                index += 1
            if process.wait(timeout=10) != 0:
                raise RuntimeError(process.stderr.read().decode("utf-8", "replace")[-1000:])
        finally:
            _close_capture(process, timeout=5)


def directshow_video_devices() -> list[str]:
    """Enumerate current Windows video devices without opening a camera."""
    result = subprocess.run([ffmpeg_executable(), "-hide_banner", "-list_devices",
                             "true", "-f", "dshow", "-i", "dummy"], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=12,
                            creationflags=NO_WINDOW)
    return re.findall(r'^\[(?:dshow|in#\d+)\s+@[^\]\n]+\] "([^"]+)" \((?:video|none)\)$',
                      result.stderr, re.MULTILINE)


def preferred_capture_device(devices: list[str], explicit: str | None = None,
                             allow_obs: bool = False) -> str:
    if explicit:
        if explicit not in devices:
            raise RuntimeError(f"Capture device not found: {explicit}; available: {devices}")
        return explicit
    candidates = [name for name in devices if not any(word in name.casefold() for word in
                  ("integrated", "webcam", "ir camera", "obs virtual", "virtual camera"))]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates and allow_obs and "OBS Virtual Camera" in devices:
        return "OBS Virtual Camera"
    raise RuntimeError(f"Expected one physical capture card, found {candidates}; all devices: {devices}")


class CaptureCardVideoSource:
    """DirectShow HDMI capture, yielding the same cropped VideoFrame as file input."""

    def __init__(self, device: str, width: int = 1920, height: int = 1080,
                 input_fps: int = 30, ocr_fps: int = 20, first_frame_timeout_s: float = 10,
                 stop_event: threading.Event | None = None,
                 region: tuple[int, int, int, int] | None = None):
        self.device = device
        self.width, self.height = width, height
        self.input_fps, self.ocr_fps = input_fps, ocr_fps
        self.first_frame_timeout_s = first_frame_timeout_s
        self.stop_event = stop_event
        self.region = region or CROP
        self.frame_intervals = FrameIntervals()
        self.stats: dict = {"device": device, "requested_resolution": f"{width}x{height}",
                            "requested_fps": input_fps, "ocr_fps": ocr_fps, "actual_resolution": None,
                            "actual_fps": None, "frames_read": 0, "queue_drops": 0,
                            "read_failures": 0, "ffmpeg_tail": []}

    def statistics(self):
        return {**self.stats, **self.frame_intervals.summary()}

    def frames(self, origin: float, realtime: bool = True) -> Iterator[VideoFrame]:
        if not realtime:
            raise ValueError("Capture card has no offline/fast mode")
        x, y, width, height = self.region
        filter_spec = f"scale=1920:1080:flags=bicubic,fps={self.ocr_fps},crop={width}:{height}:{x}:{y}"
        command = [ffmpeg_executable(), "-hide_banner", "-loglevel", "info",
                   "-f", "dshow", "-rtbufsize", "128M", "-video_size", f"{self.width}x{self.height}",
                   "-framerate", str(self.input_fps), "-i", f"video={self.device}", "-an",
                   "-vf", filter_spec, "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   bufsize=width * height * 3 * 2, creationflags=NO_WINDOW)
        assert process.stdout and process.stderr
        output: queue.Queue[tuple[float, bytes]] = queue.Queue(maxsize=3)
        stopped = threading.Event()
        reader_done = threading.Event()
        reader_reason = 'capture_eof'
        frame_size = width * height * 3

        def read_stderr() -> None:
            output_started = False
            for raw in process.stderr:
                line = raw.decode("utf-8", "replace").strip()
                self.stats["ffmpeg_tail"].append(line)
                self.stats["ffmpeg_tail"] = self.stats["ffmpeg_tail"][-35:]
                if line.startswith("Output #0"):
                    output_started = True
                if not output_started and "Stream #0" in line and "Video:" in line:
                    match = re.search(r"(\d{3,4})x(\d{3,4})", line)
                    fps_match = re.search(r"([\d.]+) fps", line)
                    if match:
                        self.stats["actual_resolution"] = f"{match.group(1)}x{match.group(2)}"
                    if fps_match:
                        self.stats["actual_fps"] = float(fps_match.group(1))

        def read_frames() -> None:
            nonlocal reader_reason
            try:
                while not stopped.is_set():
                    data = process.stdout.read(frame_size)
                    received = time.perf_counter()
                    if not data:
                        break
                    if len(data) != frame_size:
                        self.stats["read_failures"] += 1
                        reader_reason = 'capture_truncated_frame'
                        break
                    try:
                        output.put_nowait((received, data))
                    except queue.Full:
                        try:
                            output.get_nowait()
                        except queue.Empty:
                            pass
                        self.stats["queue_drops"] += 1
                        output.put_nowait((received, data))
            except OSError:
                if not stopped.is_set():
                    self.stats["read_failures"] += 1
                    reader_reason = 'capture_read_error'
            finally:
                reader_done.set()

        threads = [threading.Thread(target=read_stderr, daemon=True),
                   threading.Thread(target=read_frames, daemon=True)]
        started_readers = []
        previous = None
        try:
            for thread in threads:
                thread.start()
                started_readers.append(thread)
            first_deadline = time.monotonic() + self.first_frame_timeout_s
            while True:
                if self.stop_event is not None and self.stop_event.is_set():
                    break
                if previous is None:
                    wait = max(0., min(.25, first_deadline - time.monotonic()))
                else:
                    wait = .25 if self.stop_event is not None else 4.
                try:
                    received, data = output.get(timeout=wait)
                except queue.Empty:
                    if self.stop_event is not None and self.stop_event.is_set():
                        break
                    if reader_done.is_set():
                        # EOF lives outside the bounded queue, so a burst of
                        # frames cannot hide it. Drain any last queued frame.
                        if not output.empty():
                            continue
                        raise CaptureSignalError(reader_reason, "Потерян видеосигнал: FFmpeg прекратил передачу кадров.") from None
                    if previous is None and time.monotonic() >= first_deadline:
                        raise CaptureSignalError('capture_first_frame_timeout', "Не получен первый кадр. Проверьте OBS и источник захвата.") from None
                    if previous is not None and self.stop_event is None:
                        raise CaptureSignalError('capture_frame_timeout', "Истекло ожидание следующего кадра захвата.") from None
                    continue
                if previous is not None:
                    self.frame_intervals.add(received - previous)
                previous = received
                self.stats["frames_read"] += 1
                elapsed = received - origin
                yield VideoFrame(elapsed, elapsed, Image.frombytes("RGB", (width, height), data))
        finally:
            stopped.set()
            _close_capture(process, timeout=3, readers=started_readers)
