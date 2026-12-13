"""Streaming speaker queues mixed into real output with bounded diagnostics."""

from __future__ import annotations

import collections
import math
import threading
import time
from dataclasses import dataclass, field

import numpy as np
import sounddevice as sd

from .audio_recording import DiskRecording
from .audio_trace import AudioTrace


RATE = 24000


@dataclass
class CueAudio:
    number: int
    buffers: collections.deque[np.ndarray] = field(default_factory=collections.deque)
    source_offset: int = 0
    done: bool = False
    first_output_s: float | None = None
    last_output_s: float | None = None
    slices: list[tuple[int, int, int]] = field(default_factory=list)
    playback_done: bool = False
    play_by_s: float | None = None
    expired_before_playback: bool = False
    playback_gain: float = 1.0
    trace_queued_samples: int = 0


class AudioEngine:
    def __init__(self, speakers: tuple[str, ...] = ("dialogue",), output_device=None,
                 *, recording_seconds: float = 60.0, recording_path=None,
                 recording_max_bytes: int = 128 * 1024 * 1024, trace_status=False,
                 trace_timing=False):
        if not math.isfinite(recording_seconds) or not 0 <= recording_seconds <= 3600:
            raise ValueError("Diagnostic memory window must be between 0 and 3600 seconds")
        self.lock = threading.Lock()
        self.channels: dict[str, collections.deque[CueAudio]] = {
            person: collections.deque() for person in speakers}
        self.stream: sd.OutputStream | None = None
        self.trace_status=trace_status
        self.timing_trace = AudioTrace() if trace_timing else None
        self.output_underflows=0
        self._stream_closed = False
        self.output_device = output_device
        self.origin: float | None = None
        self.recorded: collections.deque[tuple[int, np.ndarray]] = collections.deque()
        self.recording_capacity = round(recording_seconds * RATE)
        self.recording_start = 0
        self.recording_end = 0
        self._retained_samples = 0
        self.recording_warning = None
        self.recording_writer = (DiskRecording(recording_path, RATE, recording_max_bytes)
                                 if recording_path is not None else None)
        self.max_buffer_s = {person: 0.0 for person in speakers}
        self.limiter_activations = 0
        self.max_unlimited_peak = 0.0

    def start(self) -> None:
        self.stream = sd.OutputStream(samplerate=RATE, channels=1, dtype="float32", device=self.output_device,
                                      blocksize=480, latency="low", callback=self._callback)
        self.stream.start()

    def set_origin(self, origin: float) -> None:
        with self.lock:
            self.origin = origin

    def close(self) -> None:
        try:
            if self.stream and not self._stream_closed:
                try:
                    self.stream.stop()
                finally:
                    try:
                        self.stream.close()
                    finally:
                        self._stream_closed = True
        finally:
            if self.recording_writer is not None:
                self.recording_writer.close()

    def enqueue(self, person: str, cue: CueAudio) -> float:
        with self.lock:
            pending = sum(len(chunk) for item in self.channels[person] for chunk in item.buffers)
            self.channels[person].append(cue)
            return pending / RATE

    def append(self, person: str, cue: CueAudio, samples: np.ndarray) -> None:
        if cue.playback_gain != 1.0:
            # Keep floating-point headroom until the existing output limiter.
            samples = samples * cue.playback_gain
        trace = self.timing_trace
        if trace is not None:
            waiting = time.perf_counter_ns()
        with self.lock:
            if trace is not None:
                acquired = time.perf_counter_ns()
            cue.buffers.append(samples)
            buffered = sum(len(chunk) for item in self.channels[person] for chunk in item.buffers)
            self.max_buffer_s[person] = max(self.max_buffer_s[person], buffered / RATE)
            if trace is not None:
                appended = len(samples)
                cue.trace_queued_samples += appended
                cue_depth = cue.trace_queued_samples
                releasing = time.perf_counter_ns()
        if trace is not None:
            trace.producer(acquired, cue.number, acquired - waiting, releasing - acquired,
                           appended, cue_depth, buffered)

    def finish(self, cue: CueAudio) -> None:
        with self.lock:
            cue.done = True

    def pending(self) -> bool:
        with self.lock:
            return any(self.channels[person] for person in self.channels)

    def snapshot(self, cue: CueAudio) -> dict:
        with self.lock:
            return {'first_output_s': cue.first_output_s, 'last_output_s': cue.last_output_s,
                    'played_samples': cue.source_offset, 'playback_done': cue.playback_done,
                    'expired_before_playback': cue.expired_before_playback}

    def unqueue_if_unplayed(self, person: str, cue: CueAudio) -> bool:
        with self.lock:
            if cue.first_output_s is not None:
                return False
            channel = self.channels[person]
            for index, candidate in enumerate(channel):
                if candidate is cue:
                    del channel[index]
                    return True
            return False

    def fade_out(self, cue: CueAudio, frames: int) -> bool | None:
        """Trim to a short fade. Return None if natural playback already drained."""
        with self.lock:
            if cue.playback_done or (cue.done and not cue.buffers):
                return None
            parts = []
            remaining = frames
            for chunk in cue.buffers:
                take = min(remaining, len(chunk))
                parts.append(chunk[:take])
                remaining -= take
                if not remaining:
                    break
            cue.buffers.clear()
            cue.trace_queued_samples = 0
            if parts:
                tail = np.concatenate(parts)
                if len(tail) > 1:
                    tail *= np.linspace(1, 0, len(tail), dtype=np.float32)
                else:
                    tail.fill(0)
                cue.buffers.append(tail)
                if self.timing_trace is not None:
                    cue.trace_queued_samples = len(tail)
            cue.done = True
            return bool(parts)

    def discard(self, person: str, cue: CueAudio) -> None:
        """Explicit scheduler cancellation, atomic at an audio block boundary."""
        with self.lock:
            channel = self.channels[person]
            for index, candidate in enumerate(channel):
                if candidate is cue:
                    del channel[index]
                    break
            cue.buffers.clear()
            cue.trace_queued_samples = 0
            cue.done = True
            cue.playback_done = True

    def _callback(self, outdata, frames, time_info, status) -> None:
        trace = self.timing_trace
        if trace is not None:
            started = time.perf_counter_ns()
            cues = []
        else:
            cues = None
        underflow = (self.trace_status or trace is not None) and bool(getattr(status, 'output_underflow', False))
        if self.trace_status and underflow:
            self.output_underflows += 1
        with self.lock:
            if trace is not None:
                acquired = time.perf_counter_ns()
            origin = self.origin
            if origin is None:
                outdata[:] = 0
            else:
                self._mix_callback(outdata, frames, time_info, origin, cues)
        if trace is not None:
            ended = time.perf_counter_ns()
            trace.callback(started, acquired, ended, frames * 1_000_000_000 // RATE,
                           round((time_info.outputBufferDacTime - time_info.currentTime) * 1_000_000_000),
                           underflow, cues)

    def _mix_callback(self, outdata, frames, time_info, origin, cues):
        predicted = time.perf_counter() + max(0.0, time_info.outputBufferDacTime - time_info.currentTime)
        start_s = predicted - origin
        output_index = round(start_s * RATE)
        mixed = np.zeros(frames, dtype=np.float32)
        for person in self.channels:
            channel = self.channels[person]
            cursor = 0
            observed = None
            while cursor < frames and channel:
                cue = channel[0]
                if (cue.play_by_s is not None and cue.first_output_s is None
                        and start_s + cursor / RATE >= cue.play_by_s):
                    channel.popleft()
                    cue.buffers.clear()
                    cue.trace_queued_samples = 0
                    cue.expired_before_playback = cue.done = cue.playback_done = True
                    continue
                if cues is not None and (observed is None or observed[0] != cue.number):
                    observed = [cue.number, cue.trace_queued_samples, 0, 0]
                    cues.append(observed)
                if not cue.buffers:
                    if cue.done:
                        channel.popleft()
                        cue.playback_done = True
                        continue
                    if observed is not None and cue.first_output_s is not None:
                        observed[3] = frames - cursor
                    break
                chunk = cue.buffers[0]
                take = min(frames - cursor, len(chunk))
                mixed[cursor:cursor + take] += chunk[:take]
                source_start = cue.source_offset
                cue.source_offset += take
                cue.slices.append((source_start, cue.source_offset, output_index + cursor))
                if cue.first_output_s is None:
                    cue.first_output_s = start_s + cursor / RATE
                cue.last_output_s = start_s + (cursor + take) / RATE
                if take == len(chunk):
                    cue.buffers.popleft()
                else:
                    cue.buffers[0] = chunk[take:]
                if observed is not None:
                    cue.trace_queued_samples -= take
                    observed[2] += take
                cursor += take
        peak = float(np.max(np.abs(mixed))) if len(mixed) else 0.0
        self.max_unlimited_peak = max(self.max_unlimited_peak, peak)
        if peak > 0.98:
            mixed *= 0.98 / peak
            self.limiter_activations += 1
        outdata[:, 0] = mixed
        if output_index >= 0:
            self._record(output_index, mixed)

    def _record(self, index: int, samples: np.ndarray) -> None:
        # Called with engine lock held. The mixed block is never mutated again.
        if self.recording_writer is not None:
            self.recording_writer.submit(index, samples)
        self.recording_end = max(self.recording_end, index + len(samples))
        self.recording_start = max(0, self.recording_end - self.recording_capacity)
        if not self.recording_capacity:
            return
        if len(samples) > self.recording_capacity:
            # Never copy/retain an oversized callback just for diagnostics.
            self.recording_warning = 'recording_block_limit'
            return
        self.recorded.append((index, samples))
        self._retained_samples += len(samples)
        # Bound both time span AND sample count (including overlapping DAC indices).
        while self.recorded and (self.recorded[0][0] + len(self.recorded[0][1]) <= self.recording_start
                                 or self._retained_samples > self.recording_capacity):
            if self.recorded[0][0] + len(self.recorded[0][1]) > self.recording_start:
                self.recording_warning = 'recording_sample_limit'
            _, removed = self.recorded.popleft()
            self._retained_samples -= len(removed)
        if self.recorded:
            self.recording_start = max(self.recording_start, self.recorded[0][0]
                                       if self.recording_end > self.recording_capacity else 0)

    def timing_report(self):
        if self.timing_trace is None or (self.stream is not None and not self._stream_closed):
            return None
        return self.timing_trace.report(self.origin)

    def recording_statistics(self) -> dict:
        if self.recording_writer is not None:
            return self.recording_writer.statistics()
        return {"mode": "memory_tail", "capacity_samples": self.recording_capacity,
                "retained_samples": self._retained_samples, "start_sample": self.recording_start,
                "complete": self.recording_start == 0 and self.recording_warning is None,
                "warning": self.recording_warning or ("recording_tail_only" if self.recording_start else None)}

    def rendered_mix(self) -> np.ndarray:
        """Compatibility export for complete short recordings; never allocate a full long run."""
        if self.recording_start or self.recording_warning:
            raise RuntimeError("Diagnostic recording is a bounded tail; use rendered_tail with its offset")
        return self.rendered_tail()[1]

    def rendered_tail(self) -> tuple[int, np.ndarray]:
        """Bounded diagnostic export with explicit session-relative sample origin."""
        with self.lock:
            if not self.recorded:
                return self.recording_start, np.zeros(1, dtype=np.float32)
            offset = self.recording_start
            result = np.zeros(min(self.recording_capacity, self.recording_end - offset), dtype=np.float32)
            for start, chunk in self.recorded:
                skip = max(0, offset - start)
                begin = max(0, start - offset)
                count = min(len(chunk) - skip, len(result) - begin)
                if count > 0:
                    result[begin:begin + count] += chunk[skip:skip + count]
            return offset, np.clip(result, -0.98, 0.98)


def source_to_output_s(cue: CueAudio, source_s: float) -> float | None:
    target = round(source_s * RATE)
    for source_start, source_end, output_start in cue.slices:
        if source_start <= target < source_end:
            return (output_start + target - source_start) / RATE
    if cue.slices and target >= cue.slices[-1][1]:
        start, end, output = cue.slices[-1]
        return (output + end - start) / RATE
    return None
