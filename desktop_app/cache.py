"""Exact persistent TTS cache with verified WAVs and per-key in-flight locking."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
import wave
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from typing import Callable

from live_e2e.pcm_io import write_wav
from live_e2e.prosody import TURBO_MODEL

from .cache_trash import CacheOperationError, cache_write

LOG = logging.getLogger(__name__)

FORMAT = (24000, 1, 2)  # rate, channels, bytes per sample
REQUIRED_SETTINGS = {"speed", "stability", "similarity_boost", "style", "use_speaker_boost"}
CACHE_ENABLED_KEY = 'use_tts_cache'


def use_tts_cache(config: dict) -> bool:
    value = config.get(CACHE_ENABLED_KEY, True)
    if type(value) is not bool:
        raise ValueError('use_tts_cache must be boolean')
    return value


@dataclass(frozen=True)
class CacheRequest:
    provider: str
    model: str
    voice_id: str
    tts_text: str
    voice_settings: dict
    language_code: str | None = None
    output_format: str = "pcm_24000"
    previous_text: str | None = None
    seed: int | None = None
    persistent_context: str | None = None

    def identity(self) -> dict:
        # ocr_text is deliberately absent: ProsodyPolicy may change tts_text.
        identity = {"provider": self.provider, "model": self.model, "voice_id": self.voice_id,
                "tts_text": self.tts_text, "voice_settings": self.voice_settings,
                "language_code": self.language_code, "output_format": self.output_format,
                "previous_text": self.previous_text, "seed": self.seed}
        if self.persistent_context is not None:
            identity["persistent_context"] = self.persistent_context
        return identity

    def key(self) -> str:
        encoded = json.dumps(self.identity(), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class CacheResult:
    path: Path | None
    key: str
    cache_hit: bool
    cache_lookup_s: float
    provider_called: bool
    estimated_characters_saved: int
    pcm: bytes | None = None


@dataclass(frozen=True)
class CacheHit:
    path: Path
    pcm: bytes


@dataclass
class _KeyLock:
    lock: threading.Lock = field(default_factory=threading.Lock)
    users: int = 0


class AudioCache:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._locks: dict[str, _KeyLock] = {}
        self._compatible_contexts: dict[str, set[str | None]] = {}
        self._stats_path = self.root / "stats.json"
        self._counter_revision = 0
        self._persisted_revision = 0
        self._counter_flush_lock = threading.Lock()
        self._counter_stop = threading.Event()
        self._counter_writer: threading.Thread | None = None
        self._pending_audio = Queue(maxsize=4)
        self._counter_error_type: str | None = None
        try:
            self._counters = json.loads(self._stats_path.read_text(encoding="utf-8"))
            if not isinstance(self._counters, dict) or not all(
                    isinstance(self._counters.get(k), int) and self._counters[k] >= 0
                    for k in ("hits", "misses", "characters_saved")):
                raise ValueError("Invalid cache statistics")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self._counters = {"hits": 0, "misses": 0, "characters_saved": 0}
            if not isinstance(exc, FileNotFoundError):
                LOG.warning("cache_stats_reset error_type=%s", type(exc).__name__)

    def _paths(self, key: str) -> tuple[Path, Path]:
        return self.root / f"{key}.wav", self.root / f"{key}.json"

    @staticmethod
    def _read_audio(path: Path) -> tuple[bytes, float, int, str]:
        raw = path.read_bytes()
        with wave.open(io.BytesIO(raw), "rb") as wav:
            actual = (wav.getframerate(), wav.getnchannels(), wav.getsampwidth())
            if actual != FORMAT or wav.getcomptype() != "NONE" or wav.getnframes() == 0:
                raise ValueError("Cache audio must be nonempty 24 kHz mono PCM16 WAV")
            duration = wav.getnframes() / wav.getframerate()
            pcm = wav.readframes(wav.getnframes())
            if len(pcm) != wav.getnframes() * 2:
                raise ValueError("Truncated cache WAV")
        return pcm, duration, len(raw), hashlib.sha256(raw).hexdigest()

    @classmethod
    def _audio_info(cls, path: Path) -> tuple[float, int, str]:
        _, duration, size, digest = cls._read_audio(path)
        return duration, size, digest

    @staticmethod
    def _metadata_matches(data, request, key):
        return (isinstance(data, dict) and data.get("schema_version") == 1
                and data.get("cache_key") == key and data.get("request") == request.identity()
                and type(data.get("audio_bytes")) is int and data["audio_bytes"] > 0
                and isinstance(data.get("audio_sha256"), str)
                and re.fullmatch(r"[a-f0-9]{64}", data["audio_sha256"]) is not None
                and type(data.get("duration_s")) in (float, int)
                and 0 < data["duration_s"] < math.inf)

    def _verified_audio(self, audio, data):
        pcm, duration, size, digest = self._read_audio(audio)
        if (data["audio_sha256"] == digest and data["audio_bytes"] == size
                and abs(data["duration_s"] - duration) <= 0.0001):
            return CacheHit(audio, pcm)
        return None

    def _valid_entry(self, request: CacheRequest) -> Path | None:
        hit = self._verified_entry(request)
        return hit.path if hit is not None else None

    def _verified_entry(self, request: CacheRequest) -> CacheHit | None:
        key = request.key()
        audio, meta = self._paths(key)
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            if self._metadata_matches(data, request, key):
                return self._verified_audio(audio, data)
        except (OSError, EOFError, ValueError, TypeError, wave.Error, json.JSONDecodeError):
            pass
        return None

    def _save_counters(self, snapshot: dict) -> None:
        temp = self.root / f".stats-{uuid.uuid4().hex}.tmp"
        try:
            temp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, self._stats_path)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass  # Only our own temporary file; never remove old statistics/audio.

    def _counter_failure(self, exc: Exception) -> None:
        category = type(exc).__name__
        with self._lock:
            first = self._counter_error_type != category
            self._counter_error_type = category
        if first:
            LOG.warning("cache_stats_write_failed error_type=%s", category)

    def flush_counters(self) -> bool:
        """Explicit diagnostic I/O, never called by lookup or the audio callback.

        Serialize writers, but release the lookup counter lock BEFORE touching disk.
        Revision tracking leaves updates arriving during I/O dirty for the next flush.
        """
        with self._counter_flush_lock:
            with self._lock:
                revision = self._counter_revision
                if revision == self._persisted_revision:
                    return True
                snapshot = dict(self._counters)
            try:
                with cache_write(self.root):
                    self._save_counters(snapshot)
            except (OSError, CacheOperationError) as exc:
                self._counter_failure(exc)
                return False
            with self._lock:
                self._persisted_revision = revision
                self._counter_error_type = None
            return True

    def start_counter_writer(self, interval_s: float = 1.0) -> None:
        """Session-owned, constant-size work: one thread, no per-lookup queue."""
        if not isinstance(interval_s, (int, float)) or not 0 < interval_s <= 60:
            raise ValueError("Invalid cache counter interval")
        with self._lock:
            if self._counter_writer is not None or self._counter_stop.is_set():
                raise RuntimeError("Cache counter writer already started/closed")
            def write_loop():
                try:
                    deadline = time.monotonic() + interval_s
                    while not self._counter_stop.is_set() or not self._pending_audio.empty():
                        try:
                            item = self._pending_audio.get(timeout=max(0, deadline - time.monotonic()))
                        except Empty:
                            pass
                        else:
                            if item is None:
                                break
                            pcm, request, stored, record, published = item
                            try:
                                if record is not None:
                                    record(pcm)
                                stored(self.store(pcm, request, published=published))
                            except (OSError, ValueError, wave.Error, CacheOperationError) as exc:
                                LOG.warning("cache_audio_write_failed error_type=%s", type(exc).__name__)
                        if time.monotonic() >= deadline:
                            self.flush_counters()
                            deadline = time.monotonic() + interval_s
                    self.flush_counters()  # Final Stop flush, outside all audio locks.
                except Exception as exc:
                    # An unexpected diagnostic-worker bug must not affect playback.
                    # Explicit flush callers still see non-OSError programming errors.
                    self._counter_failure(exc)
            self._counter_writer = threading.Thread(target=write_loop,
                name="cache-diagnostic-counters", daemon=True)
            self._counter_writer.start()

    def store_pcm_later(self, pcm, request, stored, *, record=None, published=None):
        """Enqueue a verified turn without blocking its playback or the next turn."""
        with self._lock:
            if self._counter_stop.is_set():
                return
            try:
                self._pending_audio.put_nowait((pcm, request, stored, record, published))
                return
            except Full:
                pass
        LOG.warning("cache_audio_write_skipped queue_full")

    def close(self, timeout: float = 5.0) -> bool:
        """Call after producers stop. A stuck filesystem cannot block Stop forever."""
        with self._lock:
            self._counter_stop.set()
        if self._counter_writer is None:
            return self.flush_counters()  # Explicit standalone use; no implicit worker.
        try:
            self._pending_audio.put_nowait(None)
        except Full:
            pass  # The worker will exit after draining the queued audio.
        self._counter_writer.join(timeout)
        if self._counter_writer.is_alive():
            self._counter_failure(TimeoutError())
            return False
        with self._lock:
            return self._counter_revision == self._persisted_revision

    def counter_persistence(self) -> dict:
        with self._lock:
            return dict(pending_updates=self._counter_revision - self._persisted_revision,
                        error_type=self._counter_error_type,
                        writer_alive=bool(self._counter_writer and self._counter_writer.is_alive()))

    @staticmethod
    def _compatible_key(request):
        return replace(request, persistent_context=None).key()

    def _index_request(self, request):
        if request.model == TURBO_MODEL and (
                request.persistent_context is None or isinstance(request.persistent_context, str)):
            key = self._compatible_key(request)
            with self._lock:
                self._compatible_contexts.setdefault(key, set()).add(request.persistent_context)

    def lookup(self, request: CacheRequest, *, replay: CacheRequest | None = None,
               compatible: bool = False, allow_one_shot: bool = True) -> Path | None:
        hit = self.lookup_hit(request, replay=replay, compatible=compatible, allow_one_shot=allow_one_shot)
        return hit.path if hit is not None else None

    def lookup_hit(self, request, *, replay=None, compatible=False, allow_one_shot=True):
        hit = self._verified_entry(request)
        if hit is None and replay is not None and replay != request:
            hit = self._verified_entry(replay)
        if hit is None and compatible:
            key = self._compatible_key(request)
            with self._lock:
                contexts = self._compatible_contexts.get(key, set()).copy()
            contexts.discard(request.persistent_context)
            if replay is not None:
                contexts.discard(replay.persistent_context)
            if not allow_one_shot:
                contexts.discard(None)
            # Stable across restarts and directory enumeration order.
            for context in sorted(contexts, key=lambda value: (value is not None, value or '')):
                hit = self._verified_entry(replace(request, persistent_context=context))
                if hit is not None:
                    break
        self._record_lookup(request, hit)
        return hit

    def _record_lookup(self, request, path):
        with self._lock:
            if path is None:
                self._counters["misses"] += 1
            else:
                self._counters["hits"] += 1
                self._counters["characters_saved"] += len(request.tts_text)
            self._counter_revision += 1

    def store(self, source: Path | bytes, request: CacheRequest, provenance: dict | None = None,
              *, published=None) -> Path:
        with cache_write(self.root):
            return self._store(source, request, provenance, published)

    def _store(self, source, request, provenance, published):
        if isinstance(source, bytes):
            if not source or len(source) % FORMAT[2]:
                raise ValueError("Cache PCM must contain whole nonempty samples")
            duration = len(source) / (FORMAT[0] * FORMAT[1] * FORMAT[2])
        else:
            source = Path(source)
            duration, _, _ = self._audio_info(source)
        key = request.key()
        audio, meta = self._paths(key)
        if self._valid_entry(request) is not None:
            return audio
        if request.persistent_context is not None and os.path.lexists(audio):
            raise FileExistsError("Persistent cache WAV already exists")
        audio_temp = self.root / f".{key}-{uuid.uuid4().hex}.wav.tmp"
        meta_temp = self.root / f".{key}-{uuid.uuid4().hex}.json.tmp"
        try:
            if isinstance(source, bytes):
                write_wav(audio_temp, source)
            else:
                shutil.copyfile(source, audio_temp)
            copy_duration, size, digest = self._audio_info(audio_temp)
            if abs(duration - copy_duration) > 0.0001:
                raise ValueError("Audio changed during cache copy")
            metadata = {"schema_version": 1, "cache_key": key, "request": request.identity(),
                        "human_text": request.tts_text, "voice_id": request.voice_id,
                        "provider": request.provider, "model": request.model,
                        "voice_settings": request.voice_settings,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                        "duration_s": round(duration, 6), "audio_bytes": size,
                        "audio_sha256": digest, "provenance": provenance or {"type": "live"}}
            meta_temp.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            # Metadata is the commit marker. A crash after WAV replace but before
            # metadata replace leaves an entry that fails lookup verification.
            os.replace(audio_temp, audio)
            os.replace(meta_temp, meta)
            self._index_request(request)
            if published is not None:
                published(audio)
            return audio
        finally:
            audio_temp.unlink(missing_ok=True)
            meta_temp.unlink(missing_ok=True)

    @contextmanager
    def _hold_key(self, key):
        with self._lock:
            slot = self._locks.get(key)
            if slot is None:
                slot = self._locks[key] = _KeyLock()
            slot.users += 1  # Include waiters before releasing the table lock.
        try:
            with slot.lock:
                yield
        finally:
            with self._lock:
                slot.users -= 1
                if not slot.users:
                    del self._locks[key]

    def get_or_create(self, request: CacheRequest, creator: Callable[[], Path | bytes], *, store_miss=True,
                      replay: CacheRequest | None = None, compatible=False, allow_one_shot=True,
                      published=None) -> CacheResult:
        """Use exact, replay and compatible lookups before calling the creator."""
        key = request.key()
        with self._hold_key(key):
            started = time.perf_counter()
            hit = self.lookup_hit(request, replay=replay, compatible=compatible, allow_one_shot=allow_one_shot)
            lookup_s = time.perf_counter() - started
            if hit is not None:
                return CacheResult(hit.path, hit.path.stem, True, lookup_s, False, len(request.tts_text), hit.pcm)
            source = creator()
            path = self.store(source, request, published=published) if store_miss else source
            if isinstance(path, bytes):
                path = None
            return CacheResult(path, key, False, lookup_s, True, 0)

    def statistics(self, *, index_compatible=False, verify_audio=True) -> dict:
        """Report candidate pairs without reading WAVs when used by a live session."""
        entries = 0
        bytes_total = 0
        for meta in self.root.glob("*.json"):
            if meta.name == "stats.json":
                continue
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                request = CacheRequest(**data["request"])
                key = request.key()
                audio = meta.with_suffix(".wav")
                if (meta.stem == key and self._metadata_matches(data, request, key)
                        and audio.is_file() and audio.stat().st_size == data["audio_bytes"]
                        and (not verify_audio or self._verified_audio(audio, data) is not None)):
                    entries += 1
                    bytes_total += meta.stat().st_size + data["audio_bytes"]
                    if index_compatible:
                        self._index_request(request)
            except (OSError, EOFError, ValueError, TypeError, KeyError, wave.Error, json.JSONDecodeError):
                continue
        with self._lock:
            counters = dict(self._counters)
        total = counters["hits"] + counters["misses"]
        return {"entries": entries, "disk_bytes": bytes_total, **counters,
                "hit_rate": round(counters["hits"] / total, 3) if total else 0.0}
