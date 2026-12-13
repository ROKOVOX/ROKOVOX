"""Optional bounded diagnostic recording. File I/O runs only on the writer thread."""

from __future__ import annotations

import queue
import shutil
import threading
import wave
from pathlib import Path

import numpy as np


class DiskRecording:
    """Best-effort recording; overload permanently stops diagnostics, never playback.

    Float spool preserves additive DAC-index overlap before final PCM quantization.
    The combined spool + WAV footprint is capped, including sparse timeline gaps.
    Existing destinations are never replaced.
    """

    MAX_BLOCK_SAMPLES = 4800

    def __init__(self, path: Path, rate: int, max_bytes: int = 128 * 1024 * 1024):
        if max_bytes < 50:
            raise ValueError("Recording disk limit is too small")
        self.path = Path(path)
        self.rate = rate
        self.max_samples = (max_bytes - 44) // 6
        self.queue = queue.Queue(maxsize=100)
        self.stopping = threading.Event()
        self.warning = None
        self.failure_stage = None
        self.written_samples = 0
        self.complete = False
        self._disk_checked_at = -1048576
        self.thread = threading.Thread(target=self._run, name="audio-diagnostic-writer", daemon=True)
        self.thread.start()

    def fail(self, reason, stage):
        if self.warning is None:
            self.warning, self.failure_stage = reason, stage

    def submit(self, index: int, samples: np.ndarray):
        # Immutable engine-owned block: no file I/O, waiting or conversion here.
        if self.stopping.is_set() or self.warning:
            return
        if len(samples) > self.MAX_BLOCK_SAMPLES:
            self.fail("recording_block_limit", "enqueue")
            return
        if index + len(samples) > self.max_samples:
            self.fail("recording_disk_limit", "enqueue")
            return
        try:
            self.queue.put_nowait((index, samples))
        except queue.Full:
            self.fail("recording_queue_full", "enqueue")

    def _write(self, spool, index, samples):
        if index - self._disk_checked_at >= 262144:
            self._disk_checked_at = index
            # Leave room for WAV finalization and other application files.
            if shutil.disk_usage(self.path.parent).free < self.max_samples * 2 + 16 * 1024 * 1024:
                self.fail("recording_low_disk", "writer")
        if self.failure_stage == 'writer' and self.warning == 'recording_low_disk':
            return
        spool.seek(index * 4)
        overlap = max(0, min(len(samples), self.written_samples - index))
        if overlap:
            previous = np.frombuffer(spool.read(overlap * 4), dtype="<f4")
            samples = samples.copy()
            samples[:overlap] += previous
            spool.seek(index * 4)
        spool.write(samples.astype("<f4", copy=False).tobytes())
        self.written_samples = max(self.written_samples, index + len(samples))

    def _run(self):
        spool_path = self.path.with_suffix(self.path.suffix + ".float.part")
        spool_created = False
        destination_created = False
        try:
            # Exclusive creation: never overwrite previous evidence.
            with spool_path.open("x+b") as spool:
                spool_created = True
                while not self.stopping.is_set() or not self.queue.empty():
                    try:
                        index, samples = self.queue.get(timeout=.05)
                    except queue.Empty:
                        continue
                    self._write(spool, index, samples)
                spool.seek(0)
                with self.path.open("xb") as destination:
                    destination_created = True
                    with wave.open(destination, "wb") as output:
                        output.setnchannels(1)
                        output.setsampwidth(2)
                        output.setframerate(self.rate)
                        while block := spool.read(65536):
                            samples = np.frombuffer(block, dtype="<f4")
                            output.writeframesraw((np.clip(samples, -.98, .98) * 32767).astype("<i2").tobytes())
            self.complete = self.warning is None
        except Exception:
            # Exception text may contain paths or sensitive payloads; category only.
            self.fail("recording_io_error", "writer")
            if destination_created:
                try:
                    self.path.unlink()
                except OSError:
                    pass
        finally:
            if spool_created:
                try:
                    spool_path.unlink()
                except OSError:
                    self.fail("recording_spool_cleanup_error", "writer_cleanup")
            # Release queued blocks even after disk failure.
            while True:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    break

    def close(self, timeout=5.0):
        self.stopping.set()
        self.thread.join(timeout)
        if self.thread.is_alive():
            self.fail("recording_close_timeout", "writer_shutdown")

    def statistics(self):
        return {"mode": "disk", "complete": self.complete and self.warning is None,
                "warning": self.warning, "failure_stage": self.failure_stage,
                "written_samples": self.written_samples, "max_samples": self.max_samples,
                "writer_alive": self.thread.is_alive()}
