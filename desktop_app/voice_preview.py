"""An explicit, one-cue preview with a private cache and no retry."""

from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import wave

import httpx
import numpy as np
import sounddevice as sd

from live_e2e.elevenlabs_route import http_route, socks_proxy
from live_e2e.prosody import TURBO_MODEL
from live_e2e.pcm_io import write_wav
from live_e2e.elevenlabs_account import CreditLimitError
from live_e2e.turbo_ws import MAX_PCM_BYTES, provider_status_error, safe_error_code
from live_e2e.elevenlabs_account import API, account_state
from .elevenlabs_credentials import load_credentials as load_env

from . import audio_output
from .cache import AudioCache, CacheRequest, FORMAT
from .credit_settings import CREDIT_MESSAGES
from .dialogue import SynthesisCancelled
from .npc_turbo import synthesize
from .paths import DATA, USER_ROOT, ffmpeg_executable
from .streaming_tempo import StreamingTempo, effective_speed
from .tts_admission import LiveTTS, flash_input_trace
from .tts_models import request_settings, selected_model
from .offline_cache import enabled as offline_enabled


PHRASE_KEY = 'voice_preview_phrase'
MAX_PHRASE = 240
CACHE_FOLDER = 'voice-preview-cache'
PLAYING_STATUS = 'Воспроизведение…'
FLASH_SETTINGS = dict(stability=.5, similarity_boost=.75, style=0., use_speaker_boost=True)


class PreviewError(ValueError):
    pass


def validate_phrase(text):
    text = text.strip() if isinstance(text, str) else ''
    if not 1 <= len(text) <= MAX_PHRASE or not any(char.isalnum() for char in text):
        raise PreviewError(f'Введите фразу от 1 до {MAX_PHRASE} символов.')
    if any(char in text for char in '[]<>\r\n'):
        raise PreviewError('Введите фразу одной строкой без голосовых тегов и разметки.')
    return text


def configured_phrase(config, language):
    default = language.preview_phrase
    try:
        return validate_phrase(config.get(PHRASE_KEY, default))
    except PreviewError:
        return default


def _active(cancel):
    if cancel.is_set():
        raise SynthesisCancelled('voice_preview_cancelled')


def _generate(request, config, registry, root, data, cancel, *, npc_preview):
    env = load_env(root / '.env')
    key = env.get('ELEVENLABS_API_KEY')
    if not key:
        raise PreviewError('Настройте ключ ElevenLabs для первого прослушивания.')
    if not any(env.get(flag, '').lower() == 'true' for flag in
               ('ELEVENLABS_CREATOR_CONFIRMED', 'ELEVENLABS_FREE_ONLY_CONFIRMED')):
        raise PreviewError('Проверьте настройку доступа к ElevenLabs.')
    _active(cancel)
    proxy = socks_proxy(config.get('elevenlabs_socks5h',''))
    with httpx.Client(base_url=API, headers={'xi-api-key': key}, timeout=5,
                      **http_route(proxy)) as client:
        account = account_state(client, env)
        _active(cancel)
        admission = LiveTTS(config, account, cancel, data, registry)
        if npc_preview:
            # A row selected explicitly in the pool editor may be a draft.
            # This approval belongs only to the manual preview attempt.
            admission.approved_voices.add(request.voice_id)
        row = dict(tts_model=request.model, voice_id=request.voice_id, tts_text=request.tts_text,
                   ocr_text=request.tts_text, prosody='unchanged', recovery_timeout_s=8,
                   voice_settings=request.voice_settings, language_code=request.language_code)

        def submit(send):
            return admission.submit(row, cancel, send)

        admission.validate(row, cancel)
        if request.model == TURBO_MODEL:
            return synthesize(row, api_key=key, reserve=lambda:admission.validate(row,cancel),
                              stop=cancel, cancel=cancel, deliver=lambda pcm:None,
                              origin=perf_counter(), proxy=proxy, submit_text=submit)

        body = dict(text=request.tts_text, model_id=request.model,
                    voice_settings=request.voice_settings)
        if request.language_code is not None:
            body["language_code"] = request.language_code
        stream = client.stream('POST', f'/v1/text-to-speech/{request.voice_id}/stream',
                               params={'output_format':request.output_format}, json=body,
                               extensions=flash_input_trace(lambda: submit(lambda: None)))
        _active(cancel)
        with stream as response:
            if response.status_code != 200:
                raise provider_status_error(response.status_code)
            pcm = bytearray()
            for chunk in response.iter_bytes():
                _active(cancel)
                pcm.extend(chunk)
                if len(pcm) > MAX_PCM_BYTES:
                    raise PreviewError('Получен слишком длинный аудиопример.')
            return bytes(pcm)


def _play(path, device, gain_db, boost, cancel, status, *, on_started=None, verified_pcm=None):
    pcm = verified_pcm
    if pcm is None:
        with wave.open(str(path), 'rb') as wav:
            pcm = wav.readframes(wav.getnframes())
    _active(cancel)
    if boost:
        parts = []
        adapter = StreamingTempo(ffmpeg_executable(), effective_speed(boost, 1.), parts.append,
                                 cancel, preserve_short_tail=True)
        try:
            adapter.feed(pcm)
            adapter.finish()
        finally:
            adapter.close()
        pcm = b''.join(parts)
    samples = np.frombuffer(pcm, dtype='<i2').astype(np.float32) / 32768
    samples = np.clip(samples * (10 ** (gain_db/20)), -1., 1.)
    _active(cancel)
    try:
        with sd.OutputStream(device=device, samplerate=FORMAT[0], channels=1, dtype='float32') as stream:
            status(PLAYING_STATUS)
            try:
                for start in range(0, len(samples), 480):
                    _active(cancel)
                    stream.write(samples[start:start+480, None])
                    if start == 0 and on_started is not None:
                        on_started()
                _active(cancel)
            except SynthesisCancelled:
                stream.abort()
                raise
    except sd.PortAudioError as exc:
        raise PreviewError('Не удалось воспроизвести пример на выбранном аудиовыходе.') from exc


def play_cached(root, path, device, gain_db, boost, cancel, status, *, character=None, verified_pcm=None):
    from time import time_ns
    from .cache_metadata import record_preview

    started = 0

    def mark_started():
        nonlocal started
        started = time_ns()

    try:
        _play(path, device, gain_db, boost, cancel, status, on_started=mark_started, verified_pcm=verified_pcm)
    finally:
        try:
            record_preview(root, path, character, started)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            status('Историю воспроизведения не удалось сохранить.')


def local_only(config):
    return bool(config.get('dry_run') or offline_enabled(config))


def play(config, registry, speaker, voice_id, gain_db, boost, cancel, status, *, root=None, data=None,
         synthesis=None, confirm_generate=None):
    context = getattr(registry, "context", None)
    root = Path(root or USER_ROOT)
    data = Path(data if data is not None else context.root if context else DATA)
    if not voice_id:
        raise PreviewError('Сначала назначьте голос персонажу.')
    language = registry.language
    phrase = validate_phrase(config.get(PHRASE_KEY, language.preview_phrase))
    model = selected_model(config)
    policy = synthesis if synthesis is not None else registry.synthesis_policy(speaker)
    settings = request_settings(model, None, phrase, {} if model == TURBO_MODEL else FLASH_SETTINGS,
                                **policy.voice_overrides())
    request = CacheRequest('elevenlabs', model, voice_id, phrase, settings, language_code=language.tts_code)
    _active(cancel)
    selection = audio_output.selection(config)
    device = audio_output.resolve(selection['name'], selection['hostapi'])
    cache = AudioCache(data / CACHE_FOLDER)
    hit = cache.lookup_hit(request)
    if hit is None:
        if local_only(config):
            mode = 'офлайн-режиме' if offline_enabled(config) else 'тестовом режиме'
            raise PreviewError(f'Пример не найден в кеше. В {mode} доступны только сохранённые примеры.')
        if confirm_generate is not None and not confirm_generate():
            return
        _active(cancel)
        status('Создаём аудиопример через ElevenLabs. Возможен расход кредитов.')
        try:
            pcm = _generate(request, config, registry, root, data, cancel, npc_preview=speaker is None)
        except CreditLimitError as exc:
            raise PreviewError(CREDIT_MESSAGES.get(str(exc), 'ElevenLabs отклонил запрос по лимиту.')) from None
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise PreviewError('Истекло время ожидания ElevenLabs.') from exc
        except Exception as exc:
            _active(cancel)
            if isinstance(exc, PreviewError):
                raise
            code = safe_error_code(exc)
            if code in {'timeout','fast_skip_open_timeout'}:
                raise PreviewError('Истекло время ожидания ElevenLabs.') from None
            raise PreviewError('ElevenLabs не предоставил аудио. Проверьте доступ, баланс и голос.') from None
        _active(cancel)
        if not pcm or len(pcm) % FORMAT[2] or len(pcm) > MAX_PCM_BYTES:
            raise PreviewError('ElevenLabs вернул неполный аудиопример.')
        with TemporaryDirectory(dir=cache.root) as directory:
            wav = Path(directory) / 'preview.wav'
            write_wav(wav, pcm)
            path = cache.store(wav, request, provenance={'type':'voice_preview'})
    else:
        path = hit.path
    play_cached(data, path, device, gain_db, boost, cancel, status,
                character=speaker if speaker in registry.characters else None,
                verified_pcm=hit.pcm if hit is not None else None)
