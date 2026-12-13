"""Read-only catalogue and on-demand integrity checks for persisted WAVs."""
import hashlib
import json
import math
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import struct
import wave

from .cache import CacheRequest, FORMAT
from .cache_trash import STORES as CACHE_DIRS
from .cache_metadata import CHARACTER_ID, entry_id
MAX_JSON_BYTES = 128 * 1024
SHA256 = re.compile(r'[a-f0-9]{64}')


@dataclass(frozen=True, slots=True)
class Entry:
    path: Path
    text: str
    character_id: str
    voice_id: str
    model: str
    duration: float | None
    created: datetime | None
    wav_bytes: int
    metadata_bytes: int
    audio_valid: bool
    digest: str
    metadata_key: str | None = None
    request: CacheRequest | None = None
    speaker_key: str = ''


@dataclass(frozen=True, slots=True)
class Store:
    entries: tuple
    disk_bytes: int
    hits: int | None
    misses: int | None
    unavailable: bool = False


def _read_json(path, *, with_digest=False):
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_JSON_BYTES + 1)
        if len(raw) <= MAX_JSON_BYTES:
            data = json.loads(raw)
            if isinstance(data, dict):
                return (data, hashlib.sha256(raw).hexdigest()) if with_digest else data
    except (OSError, ValueError, RecursionError):
        pass
    return ({}, None) if with_digest else {}


def _metadata(path, stem):
    data, digest = _read_json(path, with_digest=True)
    if data.get('schema_version') != 1 or data.get('cache_key') != stem:
        return {}, None
    try:
        return (data, digest) if CacheRequest(**data['request']).key() == stem else ({}, None)
    except (TypeError, ValueError, KeyError, RecursionError):
        return {}, None


def _duration(audio, size):
    header = (audio.getframerate(), audio.getnchannels(), audio.getsampwidth())
    frames = audio.getnframes()
    if header != FORMAT or audio.getcomptype() != 'NONE' or frames <= 0 or frames * 2 + 44 > size:
        raise ValueError('Invalid cache WAV')
    return frames / FORMAT[0]


def _entry(path, size, metadata_size, data, meta_digest):
    request = data.get('request', {})
    provenance = data.get('provenance')
    provenance_id = provenance.get('character_id') if isinstance(provenance, dict) else None
    root_id = data.get('character_id')
    key = (provenance_id or root_id) if not (root_id and provenance_id and root_id != provenance_id) else ''
    character = key if isinstance(key, str) and CHARACTER_ID.fullmatch(key) else ''
    try:
        created = datetime.fromisoformat(data['created_at'])
        if created.utcoffset() is None:
            created = None
        else:
            created = created.astimezone()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        created = None
    try:
        with wave.open(str(path), 'rb') as wav:
            duration = _duration(wav, size)
    except (OSError, ValueError, wave.Error, EOFError, struct.error):
        duration = None
    digest = data.get('audio_sha256')
    expected = data.get('duration_s')
    valid = duration is not None and (not data or (
        data.get('audio_bytes') == size and type(expected) in (int, float) and math.isfinite(expected)
        and abs(expected - duration) <= .0001 and isinstance(digest, str) and bool(SHA256.fullmatch(digest))))
    speaker = provenance.get('speaker_key') if isinstance(provenance, dict) else None
    verified_request = CacheRequest(**request) if meta_digest and valid else None
    if verified_request is not None and verified_request.identity() != request:
        verified_request = None
    return Entry(path, request.get('tts_text') if isinstance(request.get('tts_text'), str) else '',
                 character, request.get('voice_id') if isinstance(request.get('voice_id'), str) else '',
                 request.get('model') if isinstance(request.get('model'), str) else '', duration, created, size,
                 metadata_size, valid, digest if valid and data else '',
                 entry_id(path, meta_digest) if meta_digest else None,
                 verified_request,
                 speaker if isinstance(speaker, str) else '')


def scan_store(root, cancelled=lambda: False):
    files = {}
    try:
        if root.is_symlink() or root.is_junction():
            return Store((), 0, None, None, True)
        with os.scandir(root) as contents:
            for file in contents:
                if cancelled():
                    return None
                path = Path(file.path)
                if path.suffix.lower() in {'.wav', '.json'}:
                    try:
                        if file.is_file(follow_symlinks=False):
                            files[path.name] = file.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
    except FileNotFoundError:
        return Store((), 0, None, None)
    except OSError:
        return Store((), 0, None, None, True)

    entries = []
    for filename, size in files.items():
        if cancelled():
            return None
        path = root / filename
        if path.suffix.lower() == '.wav':
            metadata = path.with_suffix('.json')
            length = files.get(metadata.name, 0)
            data, digest = _metadata(metadata, path.stem) if length else ({}, None)
            entries.append(_entry(path, size, length, data, digest))
    counters = _read_json(root / 'stats.json') if 'stats.json' in files else {}
    hits, misses = (counters.get(key) for key in ('hits', 'misses'))
    if not all(type(value) is int and value >= 0 for value in (hits, misses)):
        hits = misses = None
    return Store(tuple(entries), sum(files.values()), hits, misses)


def verify_audio(entry, cancelled):
    """Verify the one selected file before opening the audio output."""
    path = entry.path
    if (not entry.audio_valid or path.is_symlink() or path.parent.is_symlink()
            or path.parent.is_junction() or path.stat().st_size != entry.wav_bytes):
        raise ValueError('Invalid cache WAV')
    with wave.open(str(path), 'rb') as wav:
        _duration(wav, entry.wav_bytes)
        remaining = wav.getnframes()
        while remaining and not cancelled():
            frames = min(remaining, 32768)
            if len(wav.readframes(frames)) != frames * 2:
                raise ValueError('Truncated cache WAV')
            remaining -= frames
    if entry.digest and not cancelled():
        digest = hashlib.sha256()
        with path.open('rb') as raw:
            while not cancelled() and (chunk := raw.read(128 * 1024)):
                digest.update(chunk)
        if not cancelled() and digest.hexdigest() != entry.digest:
            raise ValueError('Invalid cache WAV checksum')
