"""GUI-independent orchestration of the existing capture, OCR and audio core."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import wave
from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Callable

import httpx
import sounddevice as sd

from live_e2e.audio import AudioEngine, RATE
from live_e2e.elevenlabs_route import http_route, socks_proxy
from live_e2e.ocr import SubtitleOCR, SubtitleState, read_subtitle_blocks, TemporaryOCRError, OCRFrameFailureLimit
from live_e2e.lexicon_mode import LexiconMode
from live_e2e.prosody import CueFormatError, ProsodyPolicy, TURBO_MODEL, FLASH_MODEL
from live_e2e.registry import default_registry
from live_e2e.character_scope import (CACHE_SCOPE_KEY, LEGACY_MODES, ScopeFilter, cache_character_ids,
                                      configured_cache_scope, configured_mode, normalized_mode)
from live_e2e.dialogue_focus import DialogueFocus,trusted_named
from live_e2e.speaker_labels import SceneSpeakerResolver, is_npc_speaker
from live_e2e.npc_voice_pool import NpcVoicePool, audio_file_key
from live_e2e.pcm_io import write_wav
from live_e2e.turbo_ws import MAX_PCM_BYTES, TurboError
from live_e2e.elevenlabs_account import CreditLimitError
from live_e2e.video_source import CaptureCardVideoSource, CaptureSignalError, RealtimeFileVideoSource, directshow_video_devices
from live_e2e.elevenlabs_account import API, account_state
from .elevenlabs_credentials import effective_key, load_credentials as load_env

from .startup_diagnostics import StartupDiagnostics
from .cache import AudioCache, CacheRequest, CACHE_ENABLED_KEY, use_tts_cache
from .offline_cache import OfflineAudioCache, enabled as offline_enabled
from .paths import APP_ROOT, CREDENTIALS, DATA, FROZEN, LOGS, RESOURCES, USER_ROOT
from .profile_transaction import session_operation
from .build_info import read_build_info
from .dialogue import (LIVE_MAX_AGE_S, DialoguePolicy, DialogueScheduler, OfflineCacheMiss,
                       StaleBeforeTTS, SynthesisCancelled, classify)
from .npc_turbo import synthesize as synthesize_npc_turbo
from .tts_models import selected_model, request_settings
from live_e2e.dialogue_voice_binding import DialogueVoiceBinding
from live_e2e.synthesis_policy import BYPASS, PERSISTENT, READ_WRITE
from .tts_recovery import TTSRecovery, notice_route
from .credit_settings import CREDIT_MESSAGES, LIMIT_KEY, credit_limit
from .tts_admission import LiveTTS, flash_input_trace
from .persistent_turbo import FRESH_CONTEXT, MODE_KEY, PROXY_KEY, PersistentTurbo, turbo_mode
from . import audio_output
from . import cache_trash, config_storage, game_storage
from .character_playback import FILENAME as PLAYBACK_FILENAME, PlaybackPreferences, eligible as playback_eligible

ROOT = APP_ROOT
WORK = LOGS if FROZEN else ROOT / "desktop-app-v04"
CONFIG = DATA / "config.json" if FROZEN else WORK / "config.json"
CACHE = DATA / "tts-cache"


def _open_game(game_id, initial_details=None):
    templates = RESOURCES if FROZEN else ROOT / 'config-templates'
    subtitle_template = (RESOURCES if FROZEN else ROOT / 'packaging' / 'clean') / 'subtitle-profile.json'
    config_template = templates / ('config.json' if FROZEN else 'desktop-config.json')
    return game_storage.open_game(DATA, CONFIG, config_template, templates / 'characters.json',
                                  subtitle_template, _prepare_config, game_id=game_id,
                                  initial_details=initial_details)


def active_game_profile(*, game_id=None):
    from .build_info import read_build_info
    from live_e2e.game_profile import GameProfile, UNCONFIGURED

    games = DATA / 'games'
    if read_build_info().get('mode') == 'CLEAN':
        from .profile_transaction import recover

        recover(games)
        if game_id is None:
            game_id = game_storage.active_id(games, fallback=None)
            if game_id is None:
                available = dict(game_storage.list_games(games))
                if game_storage.LEGACY_GAME in available or (
                        not available and (DATA / 'characters.json').is_file()):
                    game_id = game_storage.LEGACY_GAME
                else:
                    game_id = next(iter(available), None)
            if game_id is None:
                # The shell uses the existing per-game widgets, with a read-only empty context.
                return GameProfile(UNCONFIGURED, games / UNCONFIGURED / 'characters.json')
        elif game_id not in dict(game_storage.list_games(games)):
            raise ValueError('Игровой профиль не найден.')
    elif game_id is None:
        game_id = game_storage.active_id(games)
    profile = _open_game(game_id)
    cache_trash.recover(profile.root)
    return profile


def create_game_profile(name, ocr_tag, tts_code):
    return _open_game(game_storage.new_game_id(), (name, ocr_tag, tts_code))


def existing_game_profile(games, game_id):
    profile = game_storage.existing_game(games, game_id)
    game_storage.ensure_shared_config(CONFIG, profile.shared_config, _prepare_config)
    return profile


def _config_files(game_profile):
    if game_profile is None or game_profile.shared_config is None:
        return ((CONFIG, _prepare_config),)
    return ((game_profile.root / game_storage.CONFIG_NAME, _prepare_config),
            (game_profile.shared_config, game_storage.validate_shared))


def read_config(game_profile=None) -> dict:
    game_file, *shared_files = _config_files(game_profile)
    config = config_storage.read(*game_file)
    if shared_files:
        config = game_storage.split_config(config)[0]
        config.update(config_storage.read(*shared_files[0]))
    config['model'] = selected_model(config)
    config['character_scope_mode']=configured_mode(config.get('character_scope_mode')).value
    config[CACHE_ENABLED_KEY] = use_tts_cache(config)
    config[CACHE_SCOPE_KEY] = configured_cache_scope(config).value
    config.setdefault('audio_output_device',audio_output.SYSTEM_DEFAULT)
    return config


def _prepare_config(config: dict) -> dict:
    config=dict(config)
    config[CACHE_ENABLED_KEY] = use_tts_cache(config)
    config[CACHE_SCOPE_KEY] = configured_cache_scope(config).value
    config[LIMIT_KEY] = credit_limit(config)
    config['character_scope_mode']=configured_mode(config.get('character_scope_mode')).value
    config['model'] = selected_model(config)
    if PROXY_KEY in config:
        config[PROXY_KEY] = socks_proxy(config[PROXY_KEY]) or ''
    if MODE_KEY in config:
        config[MODE_KEY] = turbo_mode(config)
    if config["speed"] != 1.0:
        raise ValueError("Application speech speed must remain 1.0")
    if config["adaptive_speed"] or config["previous_text"]:
        raise ValueError("Adaptive speed and previous_text are disabled in v0.4")
    validate_ocr_region(config["ocr_region"])
    if any(not v["voice_id"].strip() or not v["name"].strip() for v in config["voices"].values()):
        raise ValueError("Each character needs a voice ID and name")
    return config


def validate_ocr_region(region):
    if len(region) != 4 or any(not isinstance(n, int) or n < 0 for n in region) or region[2] < 100 or region[3] < 30:
        raise ValueError("OCR region must be x,y,width,height in pixels")
    if region[0] + region[2] > 1920 or region[1] + region[3] > 1080:
        raise ValueError("OCR region lies outside 1920×1080")


def save_config(config: dict, game_profile=None, *, update_shared=True) -> None:
    config = _prepare_config(config)
    files = _config_files(game_profile)
    if len(files) == 1:
        config_storage.save(CONFIG, config, _prepare_config)
        return
    game_config, shared = game_storage.split_config(config)
    game_path, validate_game = files[0]
    shared_path, validate_shared = files[1]
    if update_shared:
        validate_shared(shared)
        previous_shared = config_storage.read(shared_path, validate_shared)
    if config_storage.read(game_path, validate_game) != game_config:
        config_storage.save(game_path, game_config, validate_game)
    if update_shared and previous_shared != shared:
        config_storage.save(shared_path, shared, validate_shared)


def recover_config(game_profile=None) -> dict:
    for path, validate in _config_files(game_profile):
        try:
            config_storage.read(path, validate)
        except config_storage.ConfigReadError:
            config_storage.recover(path, validate)
            return read_config(game_profile)
    raise ValueError('Рабочие настройки исправны. Восстановление не требуется.')


def device_status(config: dict) -> dict:
    video = config.get("video_file")
    devices = None if video else directshow_video_devices()
    capture = ((USER_ROOT / video).is_file() if video else config["capture_device"] in devices)
    try:
        output = sd.query_devices(resolve_config_output(config), "output")
        audio = output["name"]
    except Exception:
        audio = None
    key = None if offline_enabled(config) else load_env(CREDENTIALS).get("ELEVENLABS_API_KEY")
    return {"capture": capture, "capture_devices": devices, "audio": audio, "api_key_configured": bool(key)}


def confirmed_balance(account):
    return dict(balance_status='verified', plan=account['tier'], remaining=account['remaining'],
                balance_checked_at=datetime.now(timezone.utc).isoformat(timespec='milliseconds'))


def check_balance(config):
    """Read subscription state only, independently of the audio worker."""
    if offline_enabled(config):
        return dict(balance_status='offline')
    env = load_env(CREDENTIALS)
    key = env.get('ELEVENLABS_API_KEY')
    if not key:
        return dict(balance_status='unavailable')
    proxy = socks_proxy(config.get(PROXY_KEY,''))
    with httpx.Client(base_url=API, headers={'xi-api-key':key}, timeout=4,
                      **http_route(proxy)) as client:
        return confirmed_balance(account_state(client,env))


def check_connection(config):
    """Authenticate using the existing read-only endpoint, without a TTS admission."""
    if offline_enabled(config):
        return 'offline'
    key = effective_key(CREDENTIALS)
    if not key:
        return 'missing'
    proxy = socks_proxy(config.get(PROXY_KEY, ''))
    with httpx.Client(base_url=API, headers={'xi-api-key': key}, timeout=4,
                      **http_route(proxy)) as client:
        response = client.get('/v1/user/subscription')
        if response.status_code in (401, 403):
            return 'rejected'
        response.raise_for_status()
    return 'verified'


def resolve_output_device(name: str, hostapi=None) -> int:
    return audio_output.resolve(name,hostapi)


def resolve_config_output(config):
    selected=audio_output.selection(config)
    if selected['hostapi'] and selected['name']!=audio_output.SYSTEM_DEFAULT:
        return resolve_output_device(selected['name'],selected['hostapi'])
    return resolve_output_device(selected['name'])


def _pcm_from_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (RATE, 1, 2):
            raise ValueError("Cached WAV format mismatch")
        return wav.readframes(wav.getnframes())


class SessionStop(threading.Event):
    """Keep the first stop trigger even if it arrives before logging starts."""

    def __init__(self):
        super().__init__()
        self._request_lock = threading.Lock()
        self._trigger = None
        self._report = None

    def bind(self, report):
        with self._request_lock:
            if self._trigger is None:
                self._report = report
            else:
                report(*self._trigger)

    def record(self, reason, source, has_exception=False, *, stopping=False):
        with self._request_lock:
            if stopping:
                super().set()
            if self._trigger is None:
                self._trigger = (reason, source, has_exception, time.perf_counter())
                report, self._report = self._report, None
                if report is not None:
                    report(*self._trigger)

    def set(self, reason='unexpected_exit', source='stop_event'):
        self.record(reason, source, stopping=True)


def _cache_speaker_type(registry, resolution, pool_selection):
    character = resolution.character_id
    item = registry.characters.get(character)
    if item is not None and item.get('card_group') in ('main', 'additional'):
        profile = getattr(registry, '_profile', None)
        assignment = profile.data['assignments'].get(character, {}) if profile is not None else {}
        if (item.get('identity_status') != 'provisional'
                and assignment.get('identity_status') != 'provisional'
                and assignment.get('status') != 'provisional'
                and (trusted_named(registry, character) or assignment.get('status') in ('approved', 'legacy'))):
            return 'named'
    if (pool_selection is not None and pool_selection.route is not None
            and resolution.status == 'PROFILE_READY' and resolution.evidence == 'explicit_descriptor'
            and resolution.selected_profile in ('masculine', 'feminine')):
        return 'anonymous_npc'
    return 'unknown'


@session_operation
def run_session(config: dict, stop: threading.Event, emit: Callable[[dict], None],
                source_factory: Callable | None = None, ocr_factory: Callable = SubtitleOCR,
                config_path: Path | None = None, game_profile=None, active_cache_tag=None) -> Path:
    """One capture session. `dry_run` makes no HTTP calls, including quota GET."""
    diagnostic = StartupDiagnostics()
    config = dict(config)  # Model selection is frozen for the whole Start/Stop session.
    cache_enabled = use_tts_cache(config)  # Immutable session snapshot, like model selection.
    config[CACHE_ENABLED_KEY] = cache_enabled
    config['model'] = selected_model(config)
    proxy = socks_proxy(config.get(PROXY_KEY,''))
    persistent_pool = None
    diagnostic.mark("startup/config")
    dry = bool(config["dry_run"])
    video = config.get("video_file")
    if video:
        video = str(USER_ROOT / video)
    cache_only = offline_enabled(config)
    if not cache_only and (config.get("u02_test_session") is True or
                           config.get("diagnostic_u01_speed_trace") is True):
        raise ValueError("Экспериментальные режимы U01 и U02 доступны только в dev-инструментах.")
    persistent_configured = (config.get('tts_resilience') is True
                          and config.get('runtime_baseline')=='R1.1'
                          and config['model']==TURBO_MODEL and turbo_mode(config)=='persistent')
    persistent_enabled = not dry and not cache_only and persistent_configured
    diagnostic.mark("startup/registry")
    registry = default_registry(game_profile) if game_profile is not None else default_registry()
    cache_members = cache_character_ids(configured_cache_scope(config), registry)
    language = registry.language
    context = getattr(registry, "context", None)
    game_data = context.root if context else DATA
    game_cache = game_data / 'tts-cache' if game_profile is not None else CACHE
    playback = PlaybackPreferences.open(game_data / PLAYBACK_FILENAME)
    npc_pool = NpcVoicePool.load(game_data / "npc-voice-pools.json")  # optional config; missing/invalid stays inactive
    speaker_resolver = SceneSpeakerResolver(registry,
        story_only=normalized_mode(config.get('character_scope_mode')).value=='story_only',
        infer_gender=config.get('npc_gender_inference',False))
    diagnostic.mark("startup/config")
    if config_path is None:
        if game_profile is None:
            save_config(config)
        else:
            save_config(config, game_profile, update_shared=False)
    else:
        config_storage.save(config_path, _prepare_config(config), _prepare_config)
    import uuid
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")+'-'+uuid.uuid4().hex[:8]
    out = WORK / "runs" / stamp
    out.mkdir(parents=True)
    from .private_speaker_labels import PrivateSpeakerLabels
    private_labels = PrivateSpeakerLabels(stamp)
    from live_e2e.speaker_review import EncounterBatch, FILENAME as REVIEW_FILENAME
    review = EncounterBatch(registry)
    from .session_diagnostics import SessionDiagnostics, bounded, bounded_cue
    origin = time.perf_counter()
    event_lock = threading.RLock()

    def event(kind: str, *, local_only=False, **fields) -> None:
        record = {"time_s": round(time.perf_counter() - origin, 4), "kind": kind,"session_id":stamp, **fields}
        if log_file.warning:record['diagnostic_warning']=log_file.warning
        with event_lock:
            if not log_file.closed:
                log_file.submit(record)
                if not local_only:
                    emit(record)

    offline_counts = dict(hits=0, misses=0, excluded=0)

    def offline_outcome(result=None):
        with event_lock:
            if result is not None:
                offline_counts[result] += 1
            event('offline_cache', **offline_counts)

    diagnostic.sink = lambda kind, **fields: event(kind, local_only=True, **fields)

    def diagnostic_json(name, value, *, encode=bounded):
        if isinstance(value, list):
            value = [encode(row, diagnostic.clean) for row in value]
        else:
            value = encode(value, diagnostic.clean)
        try:(out/name).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
        except OSError:event('diagnostic_warning',local_only=True,reason='artifact_write_failed',artifact=name)
    scope_filter=ScopeFilter(config.get('character_scope_mode'),registry)
    focus_filter=DialogueFocus(registry)
    voice_binding=DialogueVoiceBinding()
    visible_resolutions={}
    recovery=None
    engine = None
    cache = None
    usage = None
    audio_closed = False
    recording_exported = False
    record_audio = config.get('record_session_audio') is True
    trace_audio = os.environ.get('ROKOVOX_AUDIO_TRACE') == '1'
    scheduler = None
    client = None
    live_tts = None
    tempo = None
    tempo_warm = None
    frames = None
    ocr = None
    from .resource_monitor import ResourceMonitor,NA
    def resource_context():
        health=log_file.snapshot()
        data=dict(diagnostic_queue=log_file.queue.qsize(),dropped_events=health['dropped_events'],
                  recovery_state=recovery.breaker.snapshot()['state'] if recovery else 'DISABLED',active_jobs=NA,backlog_age_s=NA)
        if scheduler is not None and scheduler.condition.acquire(blocking=False):
            try:
                active=[j for j in scheduler.jobs if j.state not in {'PLAYED','SKIPPED','ERROR','STOPPED'}]
                data.update(active_jobs=len(active),backlog_age_s=max((scheduler.clock()-j.row['frame_received_s'] for j in active),default=0))
            finally:scheduler.condition.release()
        return data
    resources=ResourceMonitor(out,lambda kind,**fields:event(kind,local_only=True,**fields),resource_context)
    session_state = 'starting'

    def report_stop(reason, source, has_exception, requested_at):
        now = monotonic()
        last_frame = resources.last_frame
        if reason == 'capture_failure':
            capture_state = 'signal_lost'
        elif resources.capture_started_s is None:
            capture_state = 'WAITING'
        else:
            gap = now - (last_frame if last_frame is not None else resources.capture_started_s)
            capture_state = 'NO_FRAME' if gap >= 15 else 'FRAME_RECENT' if last_frame is not None else 'WAITING'
        tts_state = ('DISABLED' if dry else recovery.breaker.state if recovery else
                     'scheduler_active' if scheduler is not None else 'WAITING')
        event('stop_requested', local_only=True, time_s=round(max(0, requested_at-origin), 4),
              reason=reason, source=source, capture_state=capture_state, session_state=session_state,
              tts_state=tts_state, has_exception=has_exception)

    stop_trace = stop if isinstance(stop, SessionStop) else SessionStop()

    def export_recording():
        nonlocal recording_exported
        if engine is None or recording_exported:
            return
        recording_exported = True
        try:
            statistics = engine.recording_statistics() if record_audio else dict(mode='disabled', complete=True)
            statistics['file'] = 'live_output.wav' if record_audio and (out / 'live_output.wav').exists() else None
            (out / 'audio_recording.json').write_text(json.dumps(statistics, indent=2), encoding='utf-8')
            event('audio_recording', **statistics)
        except Exception:
            # Diagnostics must not make an otherwise successful live session fail.
            event('audio_recording', complete=False, warning='recording_export_error')

    def record_cue_audio(row, pcm):
        if record_audio:
            target = out / 'generated' / f'{row["number"]:03}_{row.get("speaker_file_key", row["speaker"])}.wav'
            try:
                write_wav(target, pcm)
            except (OSError, ValueError, wave.Error):
                event('audio_recording', number=row['number'], complete=False, warning='recording_export_error')

    def close_resource(close, reason):
        try:
            return close()
        except Exception:
            event('diagnostic_warning', local_only=True, reason=reason)
            return False

    log_file = SessionDiagnostics(out, stamp, diagnostic.clean)
    try:
        import hashlib
        build_metadata=read_build_info(APP_ROOT) or dict(availability='NOT_AVAILABLE')
        event('session_identity',build=config.get('runtime_baseline','legacy'),diagnostics_version='R1.3',
              build_metadata=build_metadata,
              config_summary=dict(model=config['model'],scope=config.get('character_scope_mode'),session_credit_limit=credit_limit(config),
                                  dry_run=dry,turbo_connection_mode=turbo_mode(config),use_tts_cache=cache_enabled),
              config_sha256=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest(),
              profile_sha256=hashlib.sha256((game_data/'subtitle-profile.json').read_bytes()).hexdigest() if (game_data/'subtitle-profile.json').is_file() else None,
              voice_profile_sha256=hashlib.sha256((game_data/'voice-profile.json').read_bytes()).hexdigest() if (game_data/'voice-profile.json').is_file() else None,
              clocks=dict(time_s='perf_counter minus session origin',frame_s='capture source clock; not guaranteed subtitle first visible'),
              audible_onset='NOT_MEASURED; DAC output is not physical speech onset')
        event('tts_model', model=config['model'], fallback='verified_voices_only' if config.get('tts_resilience') else 'manual_only')
        event('npc_pool', enabled=npc_pool.config['enabled'], model=npc_pool.config['model'],
              reason=npc_pool.error or ('configured' if npc_pool.config['enabled'] else 'npc_pool_inactive'))
        diagnostic.mark("startup/config")
        stop_trace.bind(report_stop)
        resources.start()
        if not cache_only and config.get('tts_resilience') is True:
            # Turbo casting does not establish Flash compatibility. Empty by default.
            recovery=TTSRecovery(clock=lambda:time.perf_counter()-origin,emit=event,quarantine_matching_text=False,
                                 flash_voices=config.get('verified_flash_fallback',{}))
        from .voice_access import voice_access_diagnostic
        event('voice_access', **voice_access_diagnostic(registry))
        session_char_cap=config['max_new_chars_per_session']
        if session_char_cap is not None and (type(session_char_cap) is not int or session_char_cap<0):
            raise ValueError('Invalid technical session character cap')
        adaptive_tempo = config.get('streaming_tempo') is True and not dry
        if not dry:
            from .streaming_tempo import WarmTempo,TempoSession
            from .paths import ffmpeg_executable
            if adaptive_tempo:
                tempo_warm=WarmTempo(ffmpeg_executable,stop)
            tempo=TempoSession(tempo_warm,stop,lambda:time.perf_counter()-origin,ffmpeg_executable)
        try:
            lexicon_mode = LexiconMode(config.get("lexicon_mode", "original"))
        except (ValueError, TypeError):
            lexicon_mode = LexiconMode.ORIGINAL
            event("lexicon_mode", mode="original", status="invalid_config_fallback")
        lexicon_policy = None
        policy = DialoguePolicy.load(game_data / "dialogue-scheduler.json")
        if source_factory is None and not video:
            diagnostic.mark("startup/capture-device-check")
            devices = directshow_video_devices()
            if config["capture_device"] not in devices:
                raise RuntimeError(f"Карта захвата {config['capture_device']} не найдена")
        if not dry:
            if cache_only:
                env = {}
                offline_outcome()
                event("tts", source="cache_only_no_network")
            else:
                event('quota',balance_status='checking')
                diagnostic.mark("startup/env")
                env = load_env(CREDENTIALS)
                diagnostic.protect(env.values())
                if not env.get("ELEVENLABS_API_KEY") or not any(env.get(flag, "").lower() == "true" for flag in
                        ("ELEVENLABS_FREE_ONLY_CONFIRMED", "ELEVENLABS_CREATOR_CONFIRMED")):
                    event('quota',balance_status='unavailable')
                    raise RuntimeError("Нужен ElevenLabs API key и явное подтверждение free/creator")
                diagnostic.mark("startup/budget-init")
                client = httpx.Client(base_url=API, headers={"xi-api-key": env["ELEVENLABS_API_KEY"]}, timeout=30,
                                      **http_route(proxy))
                try:
                    account = account_state(client, env, startup_stage=diagnostic.mark)
                except (httpx.HTTPError, ValueError, RuntimeError):
                    event('quota',balance_status='unavailable')
                    raise CreditLimitError('credit_balance_unavailable') from None
                event('quota',**confirmed_balance(account))
                live_tts = LiveTTS(config, account, stop, game_data, registry)
                if stop.is_set():
                    return out
                if recovery:
                    recovery.breaker.preflight_complete(new_session=True)
                diagnostic.mark("startup/voice-settings-client-init")
                settings_by_voice = {}
                if recovery:settings_by_voice.update(recovery.flash_voices)
                # Turbo uses server defaults, not Flash voice-settings GETs.
                for character_id in (registry.characters if config['model'] == FLASH_MODEL else ()):
                    # NPC settings come from the selected pool entry.
                    if is_npc_speaker(character_id):
                        continue
                    route = registry.resolve(character_id)
                    vid = route.voice_id
                    if not vid or vid in settings_by_voice or not scope_filter.admits_possible_route(character_id, route):
                        continue
                    if stop.is_set():
                        return out
                    diagnostic.mark("startup/voice-settings-request")
                    response = client.get(f"/v1/voices/{vid}/settings")
                    response.raise_for_status()
                    settings_by_voice[vid] = response.json()
            diagnostic.mark("startup/audio-init")
            try:
                output_device = resolve_config_output(config)
                sd.query_devices(output_device, "output")
            except Exception as exc:
                event('audio_output',action='failed',**audio_output.diagnostic_selection(config),
                      audio_output_reason=getattr(exc,'reason','audio_output_query_failed'))
                raise
            if cache_enabled:
                cache_cls = OfflineAudioCache if cache_only else AudioCache
                cache = cache_cls(game_cache)
                cache.start_counter_writer()
                if game_profile is not None:
                    from .cache_metadata import UsageWriter
                    usage = UsageWriter(game_data, active_cache_tag, session_id=stamp)
                event("cache", imported={"new_entries": 0},
                       statistics=cache.statistics(index_compatible=cache_only or persistent_configured,
                                                   verify_audio=False))
            else:
                event('cache',status='BYPASS',cache_mode='BYPASS',reason='user_disabled')
            trace_options = {'trace_timing': True} if trace_audio else {}
            engine = AudioEngine(("dialogue",), output_device=output_device, recording_seconds=0,
                                 **trace_options,
                                 recording_path=out / 'live_output.wav' if record_audio else None)
            engine.trace_status=True  # existing hardware-underflow counter only
            try:
                engine.start()
            except Exception:
                event('audio_output',action='failed',**audio_output.diagnostic_selection(config),
                      audio_output_reason='audio_output_open_failed')
                raise audio_output.OutputSelectionError('audio_output_open_failed',config['audio_output_device']) from None
            event('audio_output',action='opened',**audio_output.diagnostic_selection(config),
                  **audio_output.opened_details(getattr(engine,'stream',None)))
            engine.set_origin(origin)
            if persistent_enabled:
                persistent_pool = PersistentTurbo(registry, proxy,
                    emit=lambda **fields: event('turbo_persistent', local_only=True, **fields),
                    idle_error=recovery.observe_idle_error)

            replay_contexts = {}

            def note_cache(job, path, source=None):
                if usage is not None:
                    row = job.row
                    speaker = row['speaker']
                    kind = row['cache_speaker_type']
                    usage.stored(job, path, speaker if kind == 'named' else None,
                                 speaker_type=kind, source=source)

            def on_playback(job):
                if persistent_configured or cache_only:
                    speaker = job.row['speaker']
                    key = getattr(job, 'persistent_replay_key', None)
                    if key is None:
                        replay_contexts.pop(speaker, None)
                    else:
                        replay_contexts[speaker] = key
                if usage is not None:
                    usage.played(job)

            def offline_pcm(job):
                row = job.row
                speaker, voice, model = row['speaker'], row['voice_id'], row['tts_model']
                policy = registry.synthesis_policy(speaker)
                persistent = (model == TURBO_MODEL and persistent_configured
                              and policy.connection == PERSISTENT and registry.resolve(speaker).source == 'dedicated')
                row.update(provider_called=False, cache_hit=False, cache_mode='BYPASS', persistent_turn=False)
                if cache is None or policy.cache_for(persistent) == BYPASS:
                    offline_outcome('excluded')
                    reason = 'cache_disabled' if cache is None else 'character_policy'
                    event('cache', speaker=speaker, number=row['number'], status='BYPASS', cache_mode='BYPASS',
                          reason=reason, provider_called=False)
                    raise OfflineCacheMiss(reason)
                row['cache_mode'] = 'MISS'
                request = CacheRequest('elevenlabs', model, voice, row['tts_text'], {},
                                       language_code=language.tts_code,
                                       persistent_context=FRESH_CONTEXT if persistent else None)
                flash_voice = config.get('verified_flash_fallback', {})
                fallback = (row.get('normalized_ocr_text', row['ocr_text']), flash_voice[voice]) if (
                    model == TURBO_MODEL and config.get('tts_resilience') is True
                    and isinstance(flash_voice, dict) and voice in flash_voice) else None
                bases = config.get('offline_voice_settings', {})
                base = None
                if model == FLASH_MODEL:
                    base = row.get('npc_voice_settings')
                    if base is None and isinstance(bases, dict):
                        base = bases.get(voice)
                    if base is None and config.get('tts_resilience') is True and isinstance(flash_voice, dict):
                        base = flash_voice.get(voice)
                started = time.perf_counter()
                hit, match = cache.find_hit(request, base, policy.voice_overrides(), fallback=fallback,
                    replay=replay_contexts.get(speaker), one_shot=policy.cache_for(False) != BYPASS,
                    persistent=model == TURBO_MODEL and policy.cache_for(True) != BYPASS)
                row['cache_lookup_s'] = round(time.perf_counter() - started, 6)
                if hit is None:
                    row['audio_source'] = 'cache_miss'
                    offline_outcome('misses')
                    event('cache', speaker=speaker, number=row['number'], status='MISS', cache_mode='MISS',
                          provider_called=False)
                    raise OfflineCacheMiss('cache_only_miss')
                if stop.is_set() or job.cancel.is_set():
                    raise OfflineCacheMiss('session_stop' if stop.is_set() else 'cache_only_cancelled')
                path = hit.path
                row.update(cache_hit=True, cache_mode='HIT', cache_key=path.stem, audio_source='cache',
                           source='cache', tts_model=match.model, tts_text=match.tts_text,
                           voice_settings=match.voice_settings, language_code=match.language_code,
                           estimated_characters_saved=len(match.tts_text))
                if match.model == TURBO_MODEL:
                    job.persistent_replay_key = path.stem
                note_cache(job, path)
                offline_outcome('hits')
                event('tts', speaker=speaker, number=row['number'], source='cache', cache_mode='HIT')
                return hit.pcm

            def synthesize_raw(job, deliver, persistent) -> None:
                row = job.row
                speaker, voice_id = row["speaker"], row["voice_id"]
                request_model=row.get('tts_model',config['model'])
                turbo = request_model == TURBO_MODEL
                source_settings = (row['npc_voice_settings'] if 'npc_voice_settings' in row
                                   else {} if turbo else settings_by_voice[voice_id])
                policy = registry.synthesis_policy(speaker)
                settings = request_settings(request_model, speaker, row['ocr_text'], source_settings,
                                            **policy.voice_overrides())
                row["voice_settings"] = settings
                row["language_code"] = language.tts_code
                request = CacheRequest("elevenlabs", request_model, voice_id, row["tts_text"], settings,
                                       language_code=language.tts_code)
                persistent_cache = persistent is not None
                replay = None
                if persistent_cache:
                    request = replace(request, persistent_context=(
                        persistent.cache_context if persistent is not None else FRESH_CONTEXT))
                    previous = replay_contexts.get(speaker)
                    if previous is not None:
                        replay = replace(request, persistent_context=previous)
                cache_policy = policy.cache_for(persistent_cache)
                bypass_reason = None
                if not cache_enabled:
                    bypass_reason = 'user_disabled'
                elif cache_members is not None and speaker not in cache_members:
                    bypass_reason = 'cache_scope_excluded'
                elif cache_policy == BYPASS:
                    bypass_reason = 'character_policy'
                row['cache_mode'] = 'BYPASS' if bypass_reason else 'MISS'
                write_cache = cache_policy == READ_WRITE and row['cache_speaker_type'] != 'unknown'

                def create_audio() -> bytes:
                    def reject_credit(exc):
                        code = str(exc)
                        row['provider_suppressed'] = True
                        event('credit_admission', status='rejected', number=row['number'], safe_error_code=code)
                        if recovery:
                            recovery.reject_local_credit(row, code, CREDIT_MESSAGES[code])
                        raise SynthesisCancelled(code) from None

                    def prepare():
                        live_tts.check_active(job.cancel)
                        if not video and time.perf_counter()-origin-row['frame_received_s'] >= LIVE_MAX_AGE_S:
                            raise StaleBeforeTTS('stale_before_tts')
                        try:
                            live_tts.validate(row, job.cancel)
                        except CreditLimitError as exc:
                            reject_credit(exc)
                        if recovery:
                            recovery.before_provider(row)
                        event('tts', speaker=speaker, number=row['number'], source='elevenlabs',
                              chars=len(row['tts_text']), model=request_model, cache_mode=row['cache_mode'])

                    def submit_text(send):
                        def send_tracked():
                            row.update(source='elevenlabs', chars=len(row['tts_text']), provider_called=True,
                                       provider_attempts=row.get('provider_attempts', 0)+1,
                                       tts_request_start_s=time.perf_counter()-origin)
                            return send()
                        try:
                            return live_tts.submit(row, job.cancel, send_tracked)
                        except CreditLimitError as exc:
                            reject_credit(exc)
                    if turbo:
                        def cleanup_event(**fields):
                            event('fast_skip_cleanup', local_only=True, number=row['number'], **fields)

                        completed = None
                        completed_key = None

                        def deliver_persistent(pcm):
                            nonlocal completed, completed_key
                            # The transport has confirmed the final and checked
                            # the turn boundary. Publish the key before PCM.
                            completed = replace(request, persistent_context=persistent.input_context)
                            completed_key = completed.key()
                            if row['cache_mode'] != 'BYPASS':
                                job.persistent_replay_key = completed_key
                            deliver(pcm)

                        try:
                            pcm=synthesize_npc_turbo(row,api_key=env['ELEVENLABS_API_KEY'],reserve=prepare, submit_text=submit_text,
                                stop=stop,cancel=job.cancel,
                                deliver=deliver_persistent if persistent is not None else deliver,origin=origin,
                                proxy=proxy,persistent=persistent,
                                **({'emit_open_cleanup':cleanup_event} if recovery else {}))
                        finally:
                            event('npc_turbo' if 'npc_profile' in row else 'tts_turbo',number=row['number'],
                                  diagnostics=row.get('turbo_diagnostics',{}), **notice_route(row))
                        if stop.is_set() or job.cancel.is_set() or len(pcm)<1000:
                            raise SynthesisCancelled('Incomplete Turbo audio; not cached')
                        if recovery is None:
                            event('tts_recovery', status='success', reason='confirmed_provider_complete',
                                  number=row['number'], **notice_route(row))
                        if persistent is not None:
                            persistent.complete_context(completed_key)
                            if bypass_reason is None and write_cache:
                                row['cache_key'] = completed_key
                                cache.store_pcm_later(pcm, completed, lambda path: note_cache(job, path),
                                    record=(lambda audio: record_cue_audio(row, audio)) if record_audio else None,
                                    published=lambda path: note_cache(job, path, 'turbo_persistent'))
                                return pcm
                        record_cue_audio(row, pcm)
                        return pcm
                    prepare()
                    body = {"text": row["tts_text"], "model_id": request_model,
                            "voice_settings": settings}
                    if request.language_code is not None:
                        body["language_code"] = request.language_code
                    parts, pending = [], b""
                    pcm_bytes = 0
                    timeout = httpx.Timeout(connect=5, read=10, write=5, pool=5)
                    with httpx.Client(base_url=API, headers={"xi-api-key": env["ELEVENLABS_API_KEY"]},
                                      timeout=timeout, **http_route(proxy)) as tts_client:
                        def mark_input():
                            row['http_input_started'] = True

                        stream = tts_client.stream("POST", f"/v1/text-to-speech/{voice_id}/stream",
                                                    params={"output_format": "pcm_24000"}, json=body,
                                                    extensions=flash_input_trace(lambda: submit_text(mark_input)))
                        live_tts.check_active(job.cancel)
                        with stream as response:
                            if response.status_code != 200:
                                from live_e2e.turbo_ws import provider_status_error
                                raise provider_status_error(response.status_code)
                            for chunk in response.iter_bytes():
                                if stop.is_set() or job.cancel.is_set():
                                    raise SynthesisCancelled("Dialogue cancelled during synthesis")
                                pcm_bytes += len(chunk)
                                if pcm_bytes > MAX_PCM_BYTES:
                                    row.update(tts_safe_error_code='audio_limit', tts_request_stage='receiving')
                                    if recovery is None:
                                        event('tts_recovery', status='dropped', reason='audio_limit',
                                              safe_error_code='audio_limit', request_stage='receiving',
                                              uncertain_billing=True, number=row['number'], **notice_route(row))
                                    raise TurboError('audio_limit')
                                data = pending + chunk
                                pending, data = (data[-1:], data[:-1]) if len(data) % 2 else (b"", data)
                                if data:
                                    if row.get("tts_first_pcm_s") is None:
                                        row["tts_first_pcm_s"] = time.perf_counter()-origin
                                    parts.append(data)
                                    deliver(data)
                    if pending:
                        raise RuntimeError("Incomplete PCM sample")
                    pcm = b"".join(parts)
                    if stop.is_set() or job.cancel.is_set() or len(pcm) < 1000:
                        raise SynthesisCancelled("Incomplete audio; not cached")
                    if recovery is None:
                        event('tts_recovery', status='success', reason='confirmed_provider_complete',
                              number=row['number'], **notice_route(row))
                    record_cue_audio(row, pcm)
                    return pcm

                row["provider_called"] = False
                if row['cache_mode'] == 'BYPASS':
                    # Explicit bypass never opens the exact cache.
                    row.update(cache_hit=False,audio_source='provider')
                    event('cache',speaker=speaker,number=row['number'],status='BYPASS',cache_mode='BYPASS',
                          reason=bypass_reason)
                    create_audio()
                    return
                result = cache.get_or_create(request, create_audio,
                    store_miss=persistent is None and write_cache,
                    replay=replay, compatible=persistent_cache, allow_one_shot=policy.cache_for(False) != BYPASS,
                    published=lambda path: note_cache(job, path, 'turbo_one_shot' if turbo else 'flash'))
                if result.path is not None and result.path.parent == cache.root:
                    note_cache(job, result.path)
                if result.cache_hit and persistent is not None:
                    row['persistent_turn'] = False
                row.update(cache_hit=result.cache_hit, cache_lookup_s=round(result.cache_lookup_s, 6),
                           cache_mode='HIT' if result.cache_hit else 'MISS',
                           cache_key=row.get('cache_key', result.key), estimated_characters_saved=result.estimated_characters_saved,
                           audio_source="cache" if result.cache_hit else "provider")
                event("cache", speaker=speaker, number=row["number"],
                      status=row['cache_mode'],cache_mode=row['cache_mode'], lookup_s=row["cache_lookup_s"],
                      provider_called=row["provider_called"], characters_saved=result.estimated_characters_saved)
                if stop.is_set() or job.cancel.is_set():
                    raise SynthesisCancelled("Dialogue cancelled after cache lookup")
                if result.cache_hit:
                    pcm = result.pcm
                    if persistent_cache:
                        job.persistent_replay_key = result.key
                    row["source"] = "cache"
                    event("tts", speaker=speaker, number=row["number"], source="cache",cache_mode='HIT')
                    deliver(pcm)
                    record_cue_audio(row, pcm)

            def synthesize(job,deliver):
                gain_db=job.row.get('personal_gain_db',0)
                if gain_db:
                    job.audio.playback_gain=10 ** (gain_db / 20)
                if cache_only:
                    row = job.row
                    pcm = offline_pcm(job)
                    def local_source(_, feed):
                        feed(pcm)
                        record_cue_audio(row, pcm)
                    adaptive = adaptive_tempo and row['tts_model'] == TURBO_MODEL
                    if adaptive or row.get('personal_speed_percent', 0):
                        return tempo.wrap(job, deliver, local_source, scheduler, adaptive=adaptive)
                    return local_source(job, deliver)
                job.row['tts_breaker_state'] = recovery.breaker.state if recovery else 'DISABLED'
                if recovery:
                    effective=recovery.model(job.row)
                    if effective!=job.row['tts_model']:
                        job.row.update(tts_model=effective,
                            tts_text=job.row.get('normalized_ocr_text', job.row['ocr_text']),
                            tempo_native_rushed=False,npc_voice_settings=recovery.flash_voices[job.row['voice_id']],
                            prosody='neutral_verified_flash_fallback')
                    event('tts_model_effective',model=job.row['tts_model'],number=job.row['number'],
                          fallback=effective!=config['model'])
                def source(job,deliver):
                    def action():
                        row=job.row
                        if stop.is_set() or job.cancel.is_set():
                            raise SynthesisCancelled("Dialogue cancelled before opening a TTS route")
                        lease=(persistent_pool.borrow(row['speaker'],row['voice_id'],row['number'])
                               if persistent_pool is not None and row['tts_model']==TURBO_MODEL
                               else nullcontext(None))
                        with lease as persistent:
                            row['persistent_turn']=persistent is not None
                            row['route_slot'] = persistent.slot.notice_slot if persistent is not None else None
                            try:
                                return synthesize_raw(job,deliver,persistent)
                            except Exception:
                                if not recovery:
                                    diag=row.get('turbo_diagnostics',{})
                                    if (diag.get('input_send_attempts') or diag.get('input_send_attempt_s') is not None or diag.get('input_sent_s') is not None or
                                            row.get('http_input_started')):
                                        row['uncertain_billing'] = True
                                raise
                    return recovery.run(job,action) if recovery else action()
                adaptive=adaptive_tempo and job.row['tts_model']==TURBO_MODEL
                if adaptive or job.row.get('personal_speed_percent',0):
                    return tempo.wrap(job,deliver,source,scheduler,adaptive=adaptive)
                return source(job,deliver)

            scheduler = DialogueScheduler(registry, engine, synthesize, recovery.scheduler_event if recovery else event, policy,
                                          clock=lambda:time.perf_counter()-origin, stop=stop,
                                          abandon_synthesis=recovery.abandon_no_pcm if recovery else None, live=not video,
                                          on_playback=on_playback if usage is not None or (
                                              (persistent_configured or cache_only) and cache_enabled) else None)
            scheduler.start()
        else:
            event("tts", source="disabled_in_dry_run")

        diagnostic.mark("startup/capture-init")
        capture = (source_factory(config, stop) if source_factory else RealtimeFileVideoSource(
            Path(video), fps=config["ocr_fps"], region=tuple(config["ocr_region"]), stop_event=stop) if video else CaptureCardVideoSource(
            config["capture_device"], width=config["capture_width"], height=config["capture_height"],
            input_fps=config["capture_input_fps"], ocr_fps=config["ocr_fps"],
            stop_event=stop, region=tuple(config["ocr_region"])))
        if ocr_factory is SubtitleOCR:
            from live_e2e.subtitle_gate import SubtitleProfile
            ocr = SubtitleOCR(SubtitleProfile.load(game_data / "subtitle-profile.json"), registry=registry)
        else:
            ocr = ocr_factory()
        event('subtitle_profile',local_only=True,profile_id=getattr(getattr(ocr,'profile',None),'profile_id','injected_ocr'))
        state = SubtitleState(stable_s=config["stabilize_s"], min_frames=2, language=language)
        prosody = ProsodyPolicy()
        from collections import deque
        rows = deque(maxlen=2048)
        cue_number=0
        diagnostic.mark("startup/running")
        resources.capture_started()
        session_state = 'running'
        event("capture", status="running", device=config["capture_device"])
        previous_rejections = None
        diagnostic_frame_s=-10
        consecutive_ocr_errors = 0
        frames = iter(capture.frames(origin))
        for frame in frames:
            resources.frame()
            if stop.is_set():
                break
            try:
                readings = read_subtitle_blocks(ocr, frame.image)
            except TemporaryOCRError as exc:
                consecutive_ocr_errors += 1
                event('ocr_frame_error', frame_s=frame.scene_s,
                      consecutive_ocr_errors=consecutive_ocr_errors, ocr_error_limit=5,
                      ocr_hresult=exc.hresult, reason='temporary_ocr_backend_error')
                if consecutive_ocr_errors > 5:
                    event('ocr_recovery', action='failed', reason='ocr_frame_error_limit',
                          consecutive_ocr_errors=consecutive_ocr_errors, ocr_error_limit=5)
                    raise OCRFrameFailureLimit() from None
                continue
            if consecutive_ocr_errors:
                event('ocr_recovery', action='recovered', reason='ocr_frame_processing_resumed',
                      consecutive_ocr_errors=consecutive_ocr_errors)
                consecutive_ocr_errors = 0
            if frame.scene_s-diagnostic_frame_s>=1:
                event('frame_health',local_only=diagnostic_frame_s >= 0,frame_s=frame.scene_s,accepted_blocks=len(readings),
                      subtitle_continuity=state.continuity_counts.copy())
                diagnostic_frame_s=frame.scene_s
            speaker_resolver.observe_frame(readings, frame.scene_s)
            rejected = getattr(ocr, "last_diagnostics", [])
            if rejected and rejected != previous_rejections:
                event("ocr_rejected", profile=ocr.profile.profile_id, frame_s=frame.scene_s, samples=rejected)
            previous_rejections = rejected
            accepted=list(state.observe_many(readings, time.perf_counter() - origin, frame.scene_s,
                rejected_observations=getattr(ocr,'last_rejected_observations',())))
            for transition in state.track_events:
                event('subtitle_track',local_only=True,frame_s=frame.scene_s,**transition)
            visible=state.visible_speakers()
            visible_resolutions={k:v for k,v in visible_resolutions.items() if k in visible}
            now=time.perf_counter()-origin
            focus_filter.observe_visible([v.speaker_key for v in visible_resolutions.values()],now)
            voice_binding.observe_visible([v.speaker_key for v in visible_resolutions.values()],now)
            resolved={}
            for cue in accepted:
                resolution, route = speaker_resolver.resolve_cue(
                    cue, source_language=config.get('subtitle_source_language'),
                    allow_fallback=getattr(getattr(ocr, 'profile', None), 'allow_unknown_label_fallback', False))
                resolved[cue.speaker] = resolution, route
                private_labels.observe(diagnostic.clean(cue.speaker_text), cue.frame_seen_s, resolution)
                if isinstance(cue.speaker, str) and cue.speaker.startswith('npc-named:'):
                    review.observe(cue, resolution)
            visible_profiles={v.speaker_key:v.selected_profile for v in visible_resolutions.values()
                              if v.status=='PROFILE_READY'}
            visible_profiles.update({v[0].speaker_key:v[0].selected_profile for v in resolved.values()
                                     if v[0].status=='PROFILE_READY'})
            for cue in accepted:
                speaker = cue.speaker
                resolution, route = resolved[speaker]
                visible_resolutions[speaker]=resolution
                lane=int((cue.bounds[1]+cue.bounds[3])/2//48) if cue.bounds else 0
                focus=None
                if scope_filter.mode not in LEGACY_MODES:
                    focus=focus_filter.decide(resolution.speaker_key,time.perf_counter()-origin,
                        scene_key=str(speaker_resolver.epoch),known_named=trusted_named(registry,speaker),
                        reliable_identity=(resolution.status=='PROFILE_READY' and
                            (':npc-named:' in resolution.speaker_key or
                             (':npc-generic:' in resolution.speaker_key and '@' in resolution.speaker_key
                              and ':unbound:' not in resolution.speaker_key))),
                        voice_profile=resolution.selected_profile,lane=lane,
                        competing_npc=':npc-generic:' in resolution.speaker_key and any(k!=resolution.speaker_key and p==resolution.selected_profile
                            for k,p in visible_profiles.items()))
                allowed,scope,reason=scope_filter.admit(speaker,cue.text,bool(route.voice_id),focus=focus,
                                                       dedicated=route.source=='dedicated')
                event('admission_decision',local_only=True,speaker=speaker,identity_status=resolution.status,
                      appearance_id=cue.appearance_id,
                      allowed=allowed,scope=scope,reason=reason,focus_state=focus.state.value if focus else 'LEGACY',
                      focus_reason=focus.reason if focus else None,frame_s=cue.frame_seen_s)
                if is_npc_speaker(speaker):
                    event('speaker_resolution', **asdict(resolution),
                          label=cue.speaker_text, frame_s=cue.frame_seen_s)
                if not allowed:
                    event('scope_skip',speaker=speaker,scope=scope,reason=reason,characters=len(cue.text),
                          focus_state=focus.state.value if focus else 'LEGACY')
                    continue
                pool_selection = None
                cue_model=config['model']
                if is_npc_speaker(speaker):
                    binding_key,binding_reason=voice_binding.choose(resolution,now_s=time.perf_counter()-origin,
                        episode=focus_filter.episode,lane=lane,visible_profiles=visible_profiles)
                    if binding_key is None:
                        event('speaker_skip',speaker=speaker,reason=binding_reason)
                        continue
                    # Optional explicit NPC model, independent of unchanged Registry/Flash default.
                    pool_selection = npc_pool.select(resolution, model=npc_pool.config['model'],voice_binding_key=binding_key)
                    if pool_selection.route is None:
                        event('speaker_skip', speaker=resolution.speaker_key,
                              reason=pool_selection.reason, selected_profile=resolution.selected_profile,
                              characters=len(cue.text))
                        continue
                    route = pool_selection.route
                    review.voice(cue.speaker_text, route.voice_id)
                    cue_model=pool_selection.model
                    event('npc_voice', speaker_key=resolution.speaker_key,
                          profile=resolution.selected_profile, voice_id=route.voice_id,
                          source=route.source,model=cue_model)
                if scope_filter.mode not in LEGACY_MODES and not route.voice_id:
                    event('speaker_skip',speaker=speaker,reason='no_voice_assigned',characters=len(cue.text))
                    continue
                lexicon_text = cue.text
                lexical_result = None
                if lexicon_mode is not LexiconMode.ORIGINAL:
                    try:
                        if lexicon_policy is None:
                            from live_e2e.lexicon import LexiconPolicy
                            lexicon_policy = LexiconPolicy()
                        lexical_result = lexicon_policy.transform(
                            cue.text, speaker=speaker, mode=lexicon_mode)
                        lexicon_text = lexical_result.text
                    except Exception as exc:
                        # Only the lexical boundary falls back; never hide core errors.
                        event("lexicon", mode=lexicon_mode.value, status="source_fallback",
                              error_type=type(exc).__name__)
                raw_ocr_text = cue.raw_ocr_text or cue.text
                try:
                    presentation = prosody.prepare_for_model(
                        speaker, lexicon_text, model_id=cue_model, raw_ocr_text=raw_ocr_text)
                except CueFormatError:
                    event('cue_format_skip', local_only=True, speaker=speaker, model=cue_model,
                          frame_s=cue.frame_seen_s, reason='unsupported_subtitle_markup')
                    continue
                synthesis = registry.synthesis_policy(speaker)
                settings_rule = ('character_similarity' if synthesis.similarity_boost is not None
                                 else 'character_stability' if synthesis.stability is not None
                                 else 'server_defaults' if cue_model == TURBO_MODEL else 'default')
                cue_number+=1
                row = {"number": cue_number, "appearance_id": cue.appearance_id, "speaker": speaker, "ocr_text": raw_ocr_text,
                       "tts_text": presentation.tts_text, "tts_model":cue_model,"voice_id": route.voice_id,
                       "voice_name": route.voice_name, "voice_status": route.voice_status,
                       "voice_source": route.source, "tier": route.tier,
                       "character_scope":scope,
                       "prosody": presentation.rule, "settings_rule": settings_rule,
                       "subtitle_bounds": cue.bounds,
                       "frame_received_s": cue.frame_seen_s, "committed_s": time.perf_counter() - origin,
                       "status": ("NO_VOICE_ASSIGNED" if not route.voice_id else
                                  "WOULD_SPEAK" if dry else "QUEUED")}
                if cue.raw_ocr_text is not None:
                    row['normalized_ocr_text'] = cue.text
                if focus is not None:
                    row.update(focus_state=focus.state.value,focus_reason=focus.reason)
                if pool_selection is not None:
                    row.update(speaker_key=resolution.speaker_key,
                               speaker_file_key=audio_file_key(resolution.speaker_key),
                               npc_voice_settings=pool_selection.settings,
                               npc_profile=resolution.selected_profile,npc_voice_binding=binding_key,
                               npc_binding_reason=binding_reason)
                if lexical_result is not None:
                    row.update(lexicon_mode=lexicon_mode.value, lexicon_text=lexicon_text,
                               lexicon_rule_id=lexical_result.rule_id,
                               lexicon_rule_version=lexical_result.rule_version,
                               lexicon_skip_reason=lexical_result.skip_reason)
                if playback_eligible(registry,speaker):
                    gain, speed = playback.get(speaker)
                    if gain:row['personal_gain_db']=gain
                    if speed and not dry:row['personal_speed_percent']=speed
                if adaptive_tempo and cue_model==TURBO_MODEL:tempo.prepare(row)
                if focus is not None and not trusted_named(registry,speaker):
                    # Reuse B1's existing explicit priorities, without changing ordering.
                    if len(policy.priority_overrides)>256:
                        for k in list(policy.priority_overrides):
                            if is_npc_speaker(k):policy.priority_overrides.pop(k,None)
                    policy.priority_overrides[speaker] = 'P1' if focus.state.value in {'ACTIVE', 'PROVISIONAL'} else 'P2'
                priority, priority_source, uncertain = classify(speaker, registry, policy)
                row.update(priority=f"P{priority}", priority_source=priority_source,
                           classification_uncertain=uncertain, detected_s=cue.frame_seen_s,
                           ocr_first_seen_s=cue.ocr_first_seen_s, ocr_stable_s=cue.stable_ready_s)
                rows.append(row)
                row['tts_breaker_state'] = recovery.breaker.state if recovery else 'DISABLED'
                event("cue", number=row["number"], speaker=speaker, text=raw_ocr_text,
                      tts_text=row['tts_text'], voice=route.voice_name or "Не назначен",
                      prosody=presentation.rule, settings=settings_rule,
                      dry_run=dry, latency_s=round(row["committed_s"] - cue.frame_seen_s, 3), queue_s=0)
                if not route.voice_id:
                    event("voice", speaker=speaker, status="no_voice_assigned", number=row["number"])
                if not dry and cache_only and cache_members is not None and speaker not in cache_members:
                    offline_outcome('excluded')
                    row.update(status='SKIPPED', scheduler_status='SKIPPED', skip_reason='cache_scope_excluded',
                               cache_hit=False, cache_mode='BYPASS', provider_called=False)
                    event('cache', speaker=speaker, number=row['number'], status='BYPASS', cache_mode='BYPASS',
                          reason='cache_scope_excluded', provider_called=False)
                    continue
                if not dry:
                    row['cache_speaker_type'] = _cache_speaker_type(registry, resolution, pool_selection)
                    if not video and state.confirmed_ends:
                        row['confirmed_ends'] = tuple(state.confirmed_ends)
                    if not video and cue.replaces:
                        row['same_lane_replaces'] = cue.replaces
                    scheduler.submit(row)
                elif uncertain:
                    event("scheduler", action="classification_uncertain", number=row["number"],
                          speaker=speaker, priority=f"P{priority}", treatment="preserve_as_P1")
        if stop.is_set():
            stop_trace.record('unexpected_exit', 'stop_event')
        elif video or source_factory is not None:
            stop_trace.record('internal_shutdown', 'capture_complete')
        else:
            stop_trace.record('unexpected_exit', 'capture_complete')
        session_state = 'stopping'
        close_frames = getattr(frames, 'close', None)
        frames = None
        if close_frames is not None:
            close_resource(close_frames, 'capture_close_error')
        event("capture", status="stopped", cues=cue_number,
              duplicates=state.duplicate_count, uncertain=state.uncertain_count,
              subtitle_continuity=state.continuity_counts.copy())
        if scheduler is not None:
            scheduler.close(drain=not stop.is_set())
            engine.close()
            audio_closed = True
            export_recording()
            if cache is not None:
                event("cache_stats", **cache.statistics(verify_audio=False))
            statistics = scheduler.statistics()
            statistics['subtitle_continuity'] = state.continuity_counts.copy()
            diagnostic_json('scheduler.json',statistics)
            event("scheduler_summary", **statistics)
        diagnostic_json('cues.json', list(rows), encode=bounded_cue)
        event("finished", cues=cue_number, dry_run=dry, folder=str(out))
        return out
    except Exception as exc:
        capture_failure = isinstance(exc, CaptureSignalError)
        stop_trace.record('capture_failure' if capture_failure else 'worker_exception',
                          'capture_worker' if capture_failure else 'session_worker', True)
        diagnostic.failure(exc)
        if capture_failure:
            event('capture', status='signal_lost', reason=exc.reason)
        code = str(exc) if isinstance(exc, CreditLimitError) else None
        if code in CREDIT_MESSAGES:
            event("error", message=CREDIT_MESSAGES[code], safe_error_code=code)
        else:
            event("error", message=diagnostic.clean(str(exc)))
        raise
    finally:
        stop_trace.record('unexpected_exit', 'session_worker', sys.exc_info()[0] is not None)
        stop.set()
        if persistent_pool is not None:
            persistent_pool.stopped.set()
        close_frames = getattr(frames, 'close', None)
        if close_frames is not None:
            close_resource(close_frames, 'capture_close_error')
        close_ocr = getattr(ocr, 'close', None)
        if close_ocr is not None:
            close_resource(close_ocr, 'ocr_close_error')
        if scheduler is not None and not scheduler.closed:
            try:
                scheduler.close(drain=False, timeout=15)
            except Exception:
                event('audio_recording', complete=False, warning='scheduler_shutdown_error')
        if persistent_pool is not None:
            close_resource(persistent_pool.close, 'persistent_close_error')
        if cache is not None:
            persisted = close_resource(cache.close, 'cache_close_error')
            event('cache_counter_persistence', persisted=persisted, **cache.counter_persistence())
        if usage is not None and not close_resource(usage.close, 'cache_metadata_close_error'):
            event('diagnostic_warning', local_only=True, reason='cache_metadata_write_failed')
        if engine is not None and not audio_closed:
            try:
                engine.close()
            except Exception:
                event('audio_recording', complete=False, warning='audio_close_error')
        export_recording()
        if engine is not None and trace_audio:
            report = engine.timing_report()
            if report is not None:
                # The trace schema contains numeric counters and cue numbers only.
                diagnostic_json('audio_timing.json', report, encode=lambda value, _: value)
        if tempo_warm:
            try:tempo_warm.close()
            except Exception:event('tempo',status='ERROR',reason='warm_cleanup_failed')
        if client is not None:
            close_resource(client.close, 'http_client_close_error')
        try:
            try:
                try:
                    private_labels.save(WORK)
                except OSError:
                    event('diagnostic_warning',local_only=True,reason='private_speaker_labels_write_failed')
                if config_path is None and hasattr(registry, 'path'):
                    try:
                        review.publish(registry.path.with_name(REVIEW_FILENAME))
                    except (OSError, ValueError, TypeError, KeyError, RecursionError):
                        event('diagnostic_warning',local_only=True,reason='speaker_review_write_failed')
                summary=scope_filter.summary()
                diagnostic_json('scope.json',summary)
                event('scope_summary',**summary)
            finally:
                if 'rows' in locals():
                    from .tts_diagnostics import cue_telemetry, voice_summary
                    diagnostic_json('tts-cues.json',[cue_telemetry(row) for row in rows])
                    diagnostic_json('tts-voice-summary.json',voice_summary(rows,total_cues=cue_number))
                    for r in list(rows)[-128:]:
                        event('cue_diagnostics',local_only=True,**{k:v for k,v in r.items() if k not in ('turbo_diagnostics',)})
                event('session_end',local_only=True,stopped=stop.is_set(),cues=cue_number if 'rows' in locals() else 0,retained_cues=len(rows) if 'rows' in locals() else 0,
                      audio=engine.recording_statistics() if engine and record_audio else None,
                      output_underflows=getattr(engine,'output_underflows',None))
        finally:
            try:
                close_resource(resources.close, 'resource_monitor_close_error')
                event('resource_summary', local_only=True, **resources.summary())
            finally:
                log_file.close()
        emit(dict(kind='diagnostic_summary', **log_file.snapshot()))
