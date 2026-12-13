"""Compare separate FFmpeg binaries on synthetic inputs and optional DirectShow input."""
import argparse
import hashlib
import json
import re
import statistics
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np

from desktop_app.streaming_tempo import StreamingTempo, command
from live_e2e import video_source


RATE = 24000
REGION = (120, 600, 320, 80)


def run(exe, *args, data=None):
    return subprocess.run([str(exe), '-hide_banner', '-loglevel', 'error', *args],
                          input=data, capture_output=True, check=True, timeout=30).stdout


def pcm(seconds):
    t = np.arange(round(seconds * RATE)) / RATE
    return np.rint(np.sin(2 * np.pi * 440 * t) * 10000).astype('<i2').tobytes()


def audio(exe, seconds, speed):
    chunks = []
    started = time.perf_counter()
    bridge = StreamingTempo(exe, speed, chunks.append, threading.Event(),
                            preserve_short_tail=seconds < .5)
    bridge.feed(pcm(seconds))
    bridge.finish()
    samples = np.frombuffer(b''.join(chunks), dtype='<i2').astype(float)
    assert bridge.proc.poll() == 0 and not any(t.is_alive() for t in bridge.threads)
    assert abs(len(samples) / RATE - seconds / speed) < .20
    if seconds >= 1:
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
        pitch = float(np.argmax(spectrum) * RATE / len(samples))
    else:
        pitch = None
    return {'samples': len(samples), 'pitch_hz': pitch,
            'pitch_within_3_hz': None if pitch is None else abs(pitch - 440) < 3,
            'first_ms': round((bridge.first_output - started) * 1000, 3),
            'total_ms': round((time.perf_counter() - started) * 1000, 3)}


def video(exe, file):
    started = time.perf_counter()
    with patch.object(video_source, 'ffmpeg_executable', return_value=exe):
        iterator = video_source.RealtimeFileVideoSource(file, fps=20, region=REGION).frames(
            started, realtime=False)
        first = next(iterator)
        first_ms = (time.perf_counter() - started) * 1000
        output = [first, *iterator]
    duration = (time.perf_counter() - started) * 1000
    assert len(output) == 40
    assert all(f.image.size == REGION[2:] for f in output)
    return {'frames': len(output), 'first_ms': round(first_ms, 3),
            'total_ms': round(duration, 3),
            'pixel_sha256': hashlib.sha256(b''.join(f.image.tobytes() for f in output)).hexdigest()}


def directshow(exe, device):
    raw = subprocess.run([str(exe), '-hide_banner', '-list_devices', 'true',
                          '-f', 'dshow', '-i', 'dummy'], capture_output=True,
                         encoding='utf-8', errors='replace', timeout=12)
    reported = set(re.findall(r'^\[[^\n]*\] "([^"]+)" \((?:video|none)\)$',
                              raw.stderr, re.MULTILINE))
    with patch.object(video_source, 'ffmpeg_executable', return_value=exe):
        names = video_source.directshow_video_devices()
        if device is None:
            return names, reported, None
        assert device in names, 'Test capture device not detected'
        capture = video_source.CaptureCardVideoSource(device, region=REGION)
        frames = capture.frames(time.perf_counter())
        try:
            output = [next(frames) for _ in range(3)]
            assert all(f.image.size == REGION[2:] for f in output)
        finally:
            frames.close()
        return names, reported, len(output)


def stop(exe):
    cancel = threading.Event()
    bridge = StreamingTempo(exe, 1.15, lambda _: None, cancel)
    cancel.set()
    bridge.close()
    assert bridge.proc.poll() is not None
    assert bridge.proc.stdin.closed and bridge.proc.stdout.closed
    assert not any(t.is_alive() for t in bridge.threads)


def medians(rows):
    return {key: round(statistics.median(row[key] for row in rows), 3)
            for key in ('first_ms', 'total_ms')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('gyan', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--device', help='Explicitly authorized DirectShow capture device')
    parser.add_argument('--media', type=Path, help='Read-only extra video sample')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    fixtures = [('h264.mp4', 'libx264', []),
                ('hevc.mkv', 'libx265', ['-x265-params', 'pools=1:frame-threads=1']),
                ('prores.mov', 'prores', ['-pix_fmt', 'yuv422p10le'])]
    for file, encoder, extra in fixtures:
        run(args.gyan, '-y', '-f', 'lavfi', '-i', 'testsrc2=size=1280x720:rate=30',
            '-t', '2', '-an', '-c:v', encoder, *extra, str(args.output / file))
    discovery = []
    results = {}
    for name, exe in (('gyan', args.gyan), ('candidate', args.candidate)):
        names, reported, capture = directshow(exe, args.device)
        discovery.append((set(names), reported))
        row = dict(directshow_app_count=len(names), directshow_ffmpeg_count=len(reported),
                   capture_frames=capture, timings={})
        timings = row['timings']
        for file, _, _ in fixtures:
            values = [video(exe, args.output / file) for _ in range(5)]
            timings[file] = {**values[-1], **medians(values)}
        if args.media is not None:
            started = time.perf_counter()
            frames = run(exe, '-i', str(args.media), '-vf',
                         'fps=20,scale=1920:1080:flags=bicubic,crop=1120:144:400:846',
                         '-frames:v', '40', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1')
            assert len(frames) == 40 * 1120 * 144 * 3
            row['extra_media'] = dict(frames=40, sha256=hashlib.sha256(frames).hexdigest(),
                                      total_ms=round((time.perf_counter() - started) * 1000, 3))
        for seconds, speed in ((.35, 1.15), (2, 1.15), (2, 1.20)):
            values = [audio(exe, seconds, speed) for _ in range(5)]
            timings[f'pcm_{seconds}_{speed}'] = {**values[-1], **medians(values)}
        assert subprocess.run(command(exe, 1.15), input=pcm(2), capture_output=True,
                              check=True, timeout=10).stdout
        stop(exe)
        row['cancelled_process_closed'] = True
        results[name] = row
    results['device_parity'] = {'app': discovery[0][0] == discovery[1][0],
                                'ffmpeg': discovery[0][1] == discovery[1][1]}
    (args.output / 'comparison.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
