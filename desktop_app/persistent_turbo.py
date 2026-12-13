"""Session-owned Turbo sockets, one exclusive turn per character."""
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import json
from itertools import count
import threading
import time

from live_e2e.turbo_connector import FastOpen, RealTurboConnector
from live_e2e.synthesis_policy import PERSISTENT
from live_e2e.turbo_ws import MAX_PCM_BYTES, TurboError, is_provider_error_message, provider_message_error, safe_error_code

MODE_KEY = 'turbo_connection_mode'
PROXY_KEY = 'elevenlabs_socks5h'
KEEP_ALIVE_S = 8.
RECURRING_IDLE_S = 24.
FRESH_CONTEXT = 'turbo-persistent-v1'
UNSAFE_BOUNDARIES = {'missing_turn_final', 'unexpected_session_final', 'timeout',
                      'invalid_turn_boundary', 'invalid_completion', 'invalid_json',
                      'invalid_message', 'invalid_base64', 'non_pcm_audio', 'empty_audio',
                      'audio_after_turn'}


def turbo_mode(config):
    return 'persistent' if config.get(MODE_KEY) == 'persistent' else 'legacy'


@dataclass
class _Slot:
    notice_slot: int
    lock: threading.Lock = field(default_factory=threading.Lock)
    socket: object = None
    activity: float = 0.
    last_turn: float = 0.
    disabled: bool = False
    connection_id: int | None = None
    cache_context: str = FRESH_CONTEXT


def _boundary_error(raw, diag, stage):
    """Recognize provider errors without retaining arbitrary server payloads."""
    if isinstance(raw, str) and len(raw) <= MAX_PCM_BYTES * 2:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if isinstance(message, dict) and is_provider_error_message(message):
            error = provider_message_error(message, diag)
            diag.update(persistent_error_stage=stage, safe_error_code=safe_error_code(error))
            raise error


def _shutdown(ws, graceful):
    status = 'CLEANUP_COMPLETE'
    try:
        if graceful:
            ws.send('{"close_socket":true}', timeout=.25)
            raw = ws.recv(timeout=.25)
            message = json.loads(raw) if isinstance(raw, str) and len(raw) <= MAX_PCM_BYTES * 2 else None
            if not isinstance(message, dict) or message.get('is_final') is not True or is_provider_error_message(message):
                status = 'CLEANUP_WARNING'
    except Exception:
        status = 'CLEANUP_WARNING'
    finally:
        try:
            ws.close(timeout=.5)
        except Exception:
            status = 'CLEANUP_WARNING'
    return status


class _Turn:
    def __init__(self, pool, voice, slot, turn_id, number, settings):
        self.pool, self.voice, self.slot = pool, voice, slot
        self.turn_id, self.number = turn_id, number
        self.diag = {}
        self.used_socket = False
        self.settings = settings
        self.input_context = None

    @property
    def cache_context(self):
        return self.slot.cache_context

    def complete_context(self, request_key):
        if self.slot.socket is not None:
            self.slot.cache_context = request_key

    @contextmanager
    def prepare(self, diag, emit_cleanup):
        self.diag = diag
        diag['turn_id'] = self.turn_id
        if self.slot.socket is not None:
            diag['connection_id'] = self.slot.connection_id
        try:
            self.pool.clear_stale(self.slot, diag, 'before_turn')
            diag['persistent_reused'] = self.slot.socket is not None
            with ExitStack() as permits:
                self.permits = permits
                if self.slot.socket is None:
                    diag['connection_id'] = next(self.pool.connection_ids)
                    def cleanup(**fields):
                        if emit_cleanup is not None:
                            emit_cleanup(**fields)
                        self.event('socket_cleanup', **fields)
                    self.opening = permits.enter_context(FastOpen(diag, cleanup))
                yield
        except Exception as exc:
            diag['safe_error_code'] = safe_error_code(exc)
            raise
        finally:
            status = 'playback_ready' if 'playback_ready_pcm_s' in diag else 'turn_failed'
            self.event('turn_result', status=status, **{k: diag[k] for k in (
                'persistent_reused', 'session_input_sent_s', 'session_flush_sent_s', 'network_first_pcm_s',
                'session_turn_final_s', 'turn_final_received', 'playback_ready_pcm_s', 'safe_error_code',
                'persistent_error_stage', 'provider_error_code', 'provider_http_status', 'provider_response_shape',
                'received_pcm_bytes', 'connection_phase', 'open_elapsed_s', 'pending_cleanup_count',
                'fast_skip_reason') if k in diag})

    def event(self, action, **fields):
        self.pool.emit(action=action, number=self.number, turn_id=self.turn_id,
                       connection_id=self.diag.get('connection_id'), **fields)

    def connect(self, url, *, headers, timeout):
        if self.slot.socket is None:
            connector = self.pool.connector_factory(diagnostics=self.diag, fast_open=self.opening, proxy=self.pool.proxy)
            try:
                self.slot.socket = connector.connect(url, headers=headers, timeout=timeout)
            except Exception as exc:
                self.event('socket_open_failed', safe_error_code=safe_error_code(exc),
                           connection_phase=self.diag.get('connection_phase'),
                           connection_teardown_s=self.diag.get('connection_teardown_s'))
                raise
            self.permits.close()
            self.slot.connection_id = self.diag['connection_id']
            self.event('socket_opened', websocket_open_s=self.diag.get('websocket_open_s'))
            registration = {'voices': [self.voice]}
            if self.settings:
                registration['voice_settings'] = self.settings
            self.slot.socket.send(json.dumps(registration), timeout=min(timeout, 1.))
        else:
            self.event('socket_reused')
        self.used_socket = True
        self.input_context = self.slot.cache_context
        return self.slot.socket

    def check_boundary(self):
        try:
            raw = self.slot.socket.recv(timeout=.015)
        except TimeoutError:
            return
        except EOFError:
            # The turn is already complete. A clean boundary can outlive
            # its socket, but the next cue must establish a fresh connection.
            self.pool.close_slot(self.slot, 'peer_closed')
            return
        _boundary_error(raw, self.diag, 'after_turn_final')
        raise TurboError('audio_after_turn')


class PersistentTurbo:
    def __init__(self, registry, proxy=None, *, clock=time.perf_counter, connector_factory=RealTurboConnector,
                 emit=lambda **fields: None, idle_error=lambda voice, exc, diag: None):
        self.voices = {}
        self.settings = {}
        self.recurring = set()
        for speaker, policy in registry.synthesis_policies.items():
            if policy.connection != PERSISTENT:
                continue
            route = registry.resolve(speaker)
            if route.source == 'dedicated' and route.voice_id:
                self.voices[speaker] = route.voice_id
                self.settings[speaker] = policy.voice_overrides()
                if policy.idle_after_turn:
                    self.recurring.add(speaker)
        self.slots = {speaker: _Slot(index) for index, speaker in enumerate(self.voices, 1)}
        self.proxy, self.clock, self.connector_factory = proxy, clock, connector_factory
        self.emit, self.idle_error = emit, idle_error
        self.connection_ids, self.turn_ids = count(1), count(1)
        self.stopped = threading.Event()
        self.worker = threading.Thread(target=self._keep_alive, name='turbo-idle', daemon=True)
        self.worker.start()

    @contextmanager
    def borrow(self, speaker, voice, number=None):
        slot = self.slots.get(speaker) if self.voices.get(speaker) == voice else None
        reason = None
        if self.stopped.is_set():
            reason = 'pool_stopped'
        elif slot is None:
            reason = 'voice_not_in_pool'
        elif not slot.lock.acquire(blocking=False):
            reason = 'voice_slot_busy'
        if reason:
            self.emit(action='legacy_fallback', number=number, reason=reason)
            yield None
            return
        turn = None
        try:
            if slot.disabled or self.stopped.is_set():
                self.emit(action='legacy_fallback', number=number,
                          reason='voice_slot_disabled' if slot.disabled else 'pool_stopped')
                yield None
                return
            turn = _Turn(self, voice, slot, next(self.turn_ids), number, self.settings[speaker])
            try:
                yield turn
            except Exception as exc:
                if safe_error_code(exc) in UNSAFE_BOUNDARIES and turn.diag.get('input_send_attempts'):
                    slot.disabled = True
                self.close_slot(slot, 'turn_failed')
                raise
        finally:
            if turn is not None and turn.used_socket:
                slot.last_turn = self.clock()
                slot.activity = slot.last_turn
            elif speaker not in self.recurring:
                slot.activity = self.clock()
            if self.stopped.is_set():
                self.close_slot(slot, 'session_stop', graceful=True)
            slot.lock.release()

    def close_slot(self, slot, reason, *, graceful=False):
        ws, slot.socket = slot.socket, None
        connection_id, slot.connection_id = slot.connection_id, None
        slot.cache_context = FRESH_CONTEXT
        if ws is not None:
            self.emit(action='socket_closed', connection_id=connection_id, reason=reason,
                      cleanup_status=_shutdown(ws, graceful))

    def clear_stale(self, slot, diag, stage):
        if slot.socket is None:
            return
        try:
            raw = slot.socket.recv(timeout=.015)
        except TimeoutError:
            return
        except Exception:
            self.close_slot(slot, 'peer_closed')
            return
        try:
            _boundary_error(raw, diag, stage)
        finally:
            self.close_slot(slot, 'stale_frame')

    def _keep_alive(self):
        while not self.stopped.wait(.5):
            self.keep_alive_due()

    def keep_alive_due(self):
        for speaker, slot in self.slots.items():
            if self.stopped.is_set():
                return
            if not slot.lock.acquire(blocking=False):
                continue
            try:
                now = self.clock()
                expired = speaker in self.recurring and now-slot.last_turn >= RECURRING_IDLE_S
                if slot.socket is not None and (expired or now-slot.activity >= KEEP_ALIVE_S):
                    diag = {'connection_id': slot.connection_id}
                    try:
                        self.clear_stale(slot, diag, 'idle')
                    except TurboError as exc:
                        self.emit(action='idle_server_error', **diag)
                        self.idle_error(self.voices[speaker], exc, {**diag, 'route_slot': slot.notice_slot})
                        continue
                    if slot.socket is not None:
                        if expired:
                            self.close_slot(slot, 'idle_timeout', graceful=True)
                            continue
                        self.emit(action='keep_alive_attempt', connection_id=slot.connection_id)
                        try:
                            slot.socket.send('{"keep_alive":true}', timeout=.25)
                            slot.activity = self.clock()
                        except Exception:
                            self.emit(action='keep_alive_failed', connection_id=slot.connection_id)
                            self.close_slot(slot, 'keep_alive_failed')
            finally:
                if self.stopped.is_set():
                    self.close_slot(slot, 'session_stop', graceful=True)
                slot.lock.release()

    def close(self):
        self.stopped.set()
        self.worker.join(2)
        for slot in self.slots.values():
            if slot.lock.acquire(blocking=False):
                try:
                    self.close_slot(slot, 'session_stop', graceful=True)
                finally:
                    slot.lock.release()
