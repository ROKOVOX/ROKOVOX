"""Experimental one-cue TTD contract. No default network client or live wiring.

PCM_24000 server support remains CONTRACT UNVERIFIED. Tests use injected fakes.
The budget guard must include account authorization AND the session character cap.
"""
from __future__ import annotations

import base64
import binascii
import json
import math
import re
import time
from dataclasses import dataclass, replace
from threading import Event
from typing import Protocol
from urllib.parse import urlencode

from .prosody import ModelProsodyResult, TURBO_MODEL
from .synthesis_policy import VOICE_OVERRIDE_FIELDS, valid_voice_setting
from .language import valid_tts_code

ENDPOINT = "wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input"
PCM_CONTRACT = "CONTRACT UNVERIFIED"
_ALLOWED_TAGS = {'sarcastic', 'mischievously', 'annoyed', 'curious',
                 'whispers', 'sighs', 'excited', 'angry'}
_TAG = re.compile(r"^\[([a-z]+)\] ")
MAX_PCM_BYTES = 24000 * 2 * 60  # One cue; bounded memory, no silent truncation.


class TurboError(RuntimeError):
    """Stable sanitized code; never expose server/transport/budget exception text."""


SAFE_TURBO_ERROR_CODES=frozenset('invalid_model one_voice_required unsupported_pcm_format unsupported_language unverified_voice_settings invalid_credentials empty_text unsupported_experiment unsupported_audio_tag invalid_formatted_text cancelled timeout budget_rejected premature_close invalid_message invalid_json invalid_completion audio_after_turn invalid_base64 non_pcm_audio audio_limit invalid_turn_boundary incomplete_pcm_sample empty_audio transport_error cleanup_error authentication_error entitlement_denied quota_exhausted rate_limit transient_server_error server_error voice_unavailable unsafe_tls invalid_endpoint connect_failure socket_failure'.split())
SAFE_TURBO_ERROR_CODES |= {'fast_skip_open_timeout', 'fast_skip_cleanup_capacity'}
SAFE_TURBO_ERROR_CODES |= {'missing_turn_final', 'unexpected_session_final'}
SAFE_EXCEPTION_CLASSES = frozenset({
    'TimeoutError', 'EOFError', 'TurboError', 'OSError', 'ConnectionAbortedError',
    'ConnectionRefusedError', 'ConnectionResetError', 'BrokenPipeError', 'SSLError',
    'SSLCertVerificationError', 'InvalidHandshake', 'InvalidMessage', 'InvalidStatus',
    'RuntimeError', 'ValueError', 'TypeError', 'AttributeError', 'BufferError',
    'SynthesisCancelled', 'StaleBeforeTTS',
})
SAFE_EXCEPTION_STAGES = frozenset({
    'connect', 'register', 'input_send', 'flush', 'close_input', 'receive',
    'decode', 'stream_observer', 'pcm_delivery',
})


def safe_exception_class(exc):
    name = type(exc).__name__
    return name if name in SAFE_EXCEPTION_CLASSES else 'OtherError'


def safe_error_code(exc):
    """Only locally defined codes; arbitrary exceptions/provider strings stay private."""
    code=str(exc) if isinstance(exc,TurboError) else None
    return code if code in SAFE_TURBO_ERROR_CODES else 'other_error'


def provider_status_error(status):
    """Classify numeric HTTP status only, never copy response/error payloads."""
    code={401:'authentication_error',403:'entitlement_denied',402:'quota_exhausted',429:'rate_limit'}.get(status)
    if code is None:code='transient_server_error' if type(status) is int and 500<=status<600 else 'server_error'
    return TurboError(code)


PROVIDER_ERROR_CODES = {
    'invalid_api_key': 'authentication_error', 'missing_api_key': 'authentication_error',
    'invalid_authorization_header': 'authentication_error', 'unauthorized': 'authentication_error',
    'permission_denied': 'entitlement_denied', 'insufficient_permissions': 'entitlement_denied',
    'forbidden': 'entitlement_denied', 'model_not_available': 'entitlement_denied',
    'model_access_denied': 'entitlement_denied', 'workspace_access_denied': 'entitlement_denied',
    'feature_not_available': 'entitlement_denied', 'subscription_required': 'entitlement_denied',
    'quota_exceeded': 'quota_exhausted', 'insufficient_credits': 'quota_exhausted',
    'voice_not_found': 'voice_unavailable', 'voice_not_available': 'voice_unavailable',
    'voice_access_denied': 'voice_unavailable',
    'rate_limit_exceeded': 'rate_limit', 'concurrent_limit_exceeded': 'rate_limit',
    'too_many_concurrent_requests': 'rate_limit', 'system_busy': 'rate_limit',
    'internal_server_error': 'transient_server_error', 'internal_error': 'transient_server_error',
    'service_unavailable': 'transient_server_error', 'maintenance': 'transient_server_error',
}
_PERMANENT_PROVIDER_CODES = ('authentication_error', 'quota_exhausted', 'entitlement_denied', 'voice_unavailable')


def is_provider_error_message(message):
    detail = message.get('detail')
    return 'error' in message or (isinstance(detail, dict) and ('code' in detail or 'status' in detail))


def provider_message_error(message,diagnostics=None):
    error, detail = message.get('error'), message.get('detail')
    shape = ('nested_error' if isinstance(error, dict) else
             'nested_detail' if isinstance(detail, dict) else 'top_level_error')
    envelopes = [value for value in (error, detail, message) if isinstance(value, dict)]
    codes = [obj.get(key) for key in ('code', 'status') for obj in envelopes] + [error]
    known = [code for code in codes if isinstance(code, str) and code in PROVIDER_ERROR_CODES]
    statuses = [value for obj in envelopes for key in ('status_code', 'status')
                if type(value := obj.get(key)) is int and 400 <= value < 600]
    # A transient hint cannot override a confirmed account or voice failure.
    # Conflicting numeric status fields are treated conservatively as well.
    permanent = next((code for category in _PERMANENT_PROVIDER_CODES for code in known
                      if PROVIDER_ERROR_CODES[code] == category), None)
    blocking_status = next((value for value in (401, 402, 403) if value in statuses), None)
    if blocking_status is None:
        blocking_status = next((value for value in statuses if value < 500 and value != 429), None)
    status = blocking_status or next(iter(statuses), None)
    code = permanent or next(iter(known), None)
    if diagnostics is not None:
        diagnostics['provider_http_status'] = status
        diagnostics['provider_error_code'] = code or 'provider_error_unrecognized'
        diagnostics['provider_response_shape'] = shape
    if status in (401, 402, 403):
        if status == 403 and permanent and PROVIDER_ERROR_CODES[permanent] == 'voice_unavailable':
            return TurboError('voice_unavailable')
        return provider_status_error(status)
    if permanent:
        return TurboError(PROVIDER_ERROR_CODES[permanent])
    if status is not None:
        return provider_status_error(status)
    return TurboError(PROVIDER_ERROR_CODES.get(code, 'server_error'))


class ReleasedCloseTimeout(TurboError):
    """Driver attests handshake timed out but abort AND Runner.close succeeded."""


class Socket(Protocol):
    def send(self, message: str, *, timeout: float) -> None: ...
    def recv(self, *, timeout: float) -> str | None: ...
    def close(self, *, timeout: float) -> None: ...


class Connector(Protocol):
    # Connect failures must clean up their own partially acquired handles.
    def connect(self, url: str, *, headers: dict, timeout: float) -> Socket: ...


class BudgetGuard(Protocol):
    # Atomic account/overage/confirmation/session-cap check + reserve. No retry.
    def claim(self, final_text: str) -> None: ...


@dataclass(frozen=True)
class TurboAudio:
    chunks: tuple[bytes, ...]
    chunk_received_s: tuple[float, ...]
    first_pcm_s: float
    turn_finished_s: float | None
    finished_s: float
    pcm_contract: str = PCM_CONTRACT
    cleanup_status: str = 'CLEANUP_COMPLETE'
    completion_status: str = 'AUDIO_COMPLETE'

    @property
    def pcm(self) -> bytes:
        return b"".join(self.chunks)


class TurboTransport:
    def __init__(self, connector: Connector, *, timeout_s: float = 15,
                 connect_timeout_s: float = 5, clock=time.perf_counter, persistent=False):
        if any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0
               for x in (timeout_s, connect_timeout_s)):
            raise ValueError("Invalid transport timeout")
        self.connector = connector
        self.timeout_s = timeout_s
        self.connect_timeout_s = connect_timeout_s
        self.clock = clock
        self.persistent = persistent

    def synthesize(self, prepared: ModelProsodyResult, *, voice_id: str,
                   api_key: str, budget: BudgetGuard, cancel: Event,
                   output_format: str = "pcm_24000", language_code: str | None = None,
                   voice_settings: dict | None = None, diagnostics: dict | None = None,
                   on_pcm=None, on_chunk=None, experimental_tags=(), submit_text=None) -> TurboAudio:
        diag = diagnostics if diagnostics is not None else {}
        diag.update(server_final_received=False, received_pcm_bytes=0,
                    safe_error_code=None,provider_error_code=None,provider_http_status=None,
                    first_pcm_observed=False, first_pcm_s=None, final_audio_s=None,
                    cleanup_failure_stage=None, cleanup_error_category=None,
                    audio_state='AUDIO_INCOMPLETE', cleanup_status=None)
        # Validate everything before connect/claim. No production config reads.
        if not isinstance(prepared, ModelProsodyResult) or prepared.model_id != TURBO_MODEL:
            raise TurboError("invalid_model")
        if not isinstance(voice_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", voice_id):
            raise TurboError("one_voice_required")
        if output_format != "pcm_24000":
            raise TurboError("unsupported_pcm_format")
        if not valid_tts_code(language_code):
            raise TurboError("unsupported_language")
        if voice_settings is not None and (
                not isinstance(voice_settings, dict) or voice_settings.keys() - VOICE_OVERRIDE_FIELDS
                or not all(map(valid_voice_setting, voice_settings.values()))):
            raise TurboError("unverified_voice_settings")
        if not isinstance(api_key, str) or not api_key.strip() or '\r' in api_key or '\n' in api_key:
            raise TurboError("invalid_credentials")
        text = prepared.tts_text
        if not isinstance(text, str) or not text.strip():
            raise TurboError("empty_text")
        body = text
        if set(experimental_tags)-{'rushed'}:
            raise TurboError('unsupported_experiment')
        tag = _TAG.match(body)
        if tag:
            if tag[1] not in _ALLOWED_TAGS and tag[1] not in experimental_tags:
                raise TurboError("unsupported_audio_tag")
            body = body[tag.end():]
        if any(char in body for char in '<>[]'):
            raise TurboError("invalid_formatted_text")
        if not body.strip():
            raise TurboError("empty_text")

        origin = self.clock()
        diag['monotonic_origin'] = origin
        deadline = origin + self.timeout_s
        ws = None
        failed = True

        def remaining():
            if cancel.is_set():
                raise TurboError("cancelled")
            left = deadline - self.clock()
            if left <= 0:
                raise TurboError("timeout")
            return left

        class LocalRefusal(Exception):
            pass

        def send(message, *, input_text=False):
            payload = json.dumps(message, ensure_ascii=False)

            def mark_input():
                diag.update(input_send_attempt_s=self.clock()-origin, input_send_attempts=1)

            def wire_send():
                timeout = remaining()
                if input_text:
                    mark_input()
                ws.send(payload, timeout=timeout)

            if input_text and submit_text is not None:
                try:
                    send_input = getattr(ws, 'send_input', None)
                    if send_input is None:
                        submit_text(wire_send)
                    else:
                        def before_send():
                            remaining()
                            submit_text(mark_input)
                        send_input(payload, timeout=remaining(), before_send=before_send)
                except Exception as exc:
                    if not diag.get('input_send_attempts') and not isinstance(exc, TurboError):
                        raise LocalRefusal(exc) from None
                    raise
            else:
                wire_send()
            remaining()

        exception_stage = 'connect'
        try:
            diag['connection_start_s'] = self.clock()-origin
            diag['connection_timeout_s'] = min(self.connect_timeout_s, remaining())
            query = {'model_id': TURBO_MODEL, 'output_format': output_format}
            if language_code is not None:
                query['language_code'] = language_code
            ws = self.connector.connect(ENDPOINT + '?' + urlencode(query),
                headers={'xi-api-key': api_key},
                timeout=diag['connection_timeout_s'])
            diag['connection_complete_s'] = self.clock()-origin
            remaining()
            if not self.persistent:
                exception_stage = 'register'
                registration = {'voices': [voice_id]}
                if voice_settings:
                    registration['voice_settings'] = voice_settings
                send(registration)
            try:
                budget.claim(text)
            except Exception:
                raise TurboError("budget_rejected") from None
            remaining()
            exception_stage = 'input_send'
            send({'inputs': [{'text': text, 'voice_id': voice_id, 'new_turn': self.persistent}]},
                 input_text=True)
            diag['input_sent_s'] = self.clock()-origin
            exception_stage = 'flush'
            send({'flush': True})
            diag['flush_sent_s'] = self.clock()-origin
            # Single cue only; closing input flushes and requests a final event.
            if not self.persistent:
                exception_stage = 'close_input'
                send({'close_socket': True})
            chunks, times, pending = [], [], b''
            turn_end = None
            total = 0
            delivered = 0
            prefix = b''
            while True:
                exception_stage = 'receive'
                try:
                    raw = ws.recv(timeout=min(.1, remaining()))
                except TimeoutError:
                    if self.persistent and not cancel.is_set() and self.clock() >= deadline:
                        raise TurboError('missing_turn_final') from None
                    remaining()  # Poll cancellation/deadline, never resend inputs.
                    continue
                remaining()
                if raw is None:
                    raise TurboError("premature_close")
                if not isinstance(raw, str) or len(raw) > MAX_PCM_BYTES * 2:
                    raise TurboError("invalid_message")
                exception_stage = 'decode'
                try:
                    message = json.loads(raw)
                except (ValueError, TypeError):
                    raise TurboError("invalid_json") from None
                if not isinstance(message, dict):
                    raise TurboError("invalid_message")
                if is_provider_error_message(message):
                    raise provider_message_error(message,diag)
                for flag in ('is_final', 'is_final_audio_for_turn'):
                    if flag in message and type(message[flag]) is not bool:
                        raise TurboError("invalid_completion")
                if 'audio' in message:
                    if turn_end is not None:
                        raise TurboError("audio_after_turn")
                    try:
                        if not isinstance(message['audio'], str):
                            raise ValueError()
                        data = base64.b64decode(message['audio'], validate=True)
                    except (ValueError, binascii.Error):
                        raise TurboError("invalid_base64") from None
                    # No implicit decoder/resampler. Reject common container headers.
                    if not chunks and pending + data and (pending + data).startswith((b'RIFF', b'ID3', b'OggS', b'fLaC')):
                        raise TurboError("non_pcm_audio")
                    total += len(data)
                    diag['received_pcm_bytes'] = total
                    if total > MAX_PCM_BYTES:
                        raise TurboError("audio_limit")
                    data = pending + data
                    pending = data[-1:] if len(data) % 2 else b''
                    data = data[:len(data) - len(pending)]
                    if data:
                        chunks.append(data)
                        times.append(self.clock() - origin)
                        diag.update(first_pcm_observed=True, first_pcm_s=times[0])
                        if on_chunk is not None:
                            exception_stage = 'stream_observer'
                            on_chunk(data, origin+times[-1])
                            exception_stage = 'decode'
                    # Hold at least four initial bytes: container signatures may
                    # be split across WS messages. Never emit an odd PCM sample.
                    prefix = (prefix + data)[:4]
                    if prefix.startswith((b'RIFF', b'ID3', b'OggS', b'fLaC')):
                        raise TurboError('non_pcm_audio')
                    if not self.persistent and on_pcm is not None and len(prefix) >= 4:
                        exception_stage = 'pcm_delivery'
                        for part in chunks[delivered:]:
                            on_pcm(part)
                        delivered = len(chunks)
                        exception_stage = 'decode'
                if message.get('is_final_audio_for_turn'):
                    if turn_end is not None or pending:
                        raise TurboError("invalid_turn_boundary")
                    turn_end = self.clock() - origin
                if self.persistent and message.get('is_final'):
                    raise TurboError('unexpected_session_final')
                if (self.persistent and turn_end is not None) or message.get('is_final'):
                    if self.persistent:
                        diag['turn_final_received'] = True
                        diag['turn_final_s'] = turn_end
                        if total < 1000:
                            raise TurboError('empty_audio')
                    else:
                        diag['server_final_received'] = True
                    if pending:
                        raise TurboError("incomplete_pcm_sample")
                    if not chunks:
                        raise TurboError("empty_audio")
                    remaining()
                    if on_pcm is not None:
                        exception_stage = 'pcm_delivery'
                        for part in chunks[delivered:]:
                            on_pcm(part)
                    result = TurboAudio(tuple(chunks), tuple(times), times[0],
                                        turn_end, self.clock() - origin)
                    diag['final_audio_s'] = result.finished_s
                    diag['audio_state'] = 'AUDIO_COMPLETE'
                    failed = False
                    break
        except LocalRefusal as exc:
            raise exc.args[0] from None
        except TurboError as exc:
            diag['safe_error_code']=safe_error_code(exc)
            diag['failure_stage']=('connection' if ws is None else 'receive' if diag.get('input_sent_s') is not None else 'input_or_reservation')
            name = getattr(exc, 'safe_exception_class', 'TurboError')
            diag['safe_exception_class'] = name if isinstance(name, str) and name in SAFE_EXCEPTION_CLASSES else 'OtherError'
            if diag['safe_error_code'] in ('connect_failure', 'socket_failure', 'transport_error'):
                diag['exception_stage'] = exception_stage
            raise
        except TimeoutError:
            diag['safe_error_code']='timeout'
            diag['failure_stage']='connection' if ws is None else 'receive_or_send'
            diag['safe_exception_class']='TimeoutError'
            raise TurboError("timeout") from None
        except EOFError:
            diag['safe_error_code']='premature_close'
            diag['failure_stage']='connection' if ws is None else 'receive_or_send'
            diag['safe_exception_class']='EOFError'
            raise TurboError("premature_close") from None
        except Exception as exc:
            diag['safe_error_code']='transport_error'
            diag['failure_stage']='connection' if ws is None else 'receive_or_send'
            diag['safe_exception_class']=safe_exception_class(exc)
            diag['exception_stage']=exception_stage
            raise TurboError("transport_error") from None
        finally:
            if ws is not None and not self.persistent:
                close_started = self.clock()
                try:
                    ws.close(timeout=.5)
                    diag['cleanup_status'] = 'CLEANUP_COMPLETE'
                except Exception as exc:
                    stages = {'close_handshake', 'transport_abort', 'close_runner_run', 'runner_teardown'}
                    categories = {'timeout', 'close_failure', 'abort_failure', 'runner_failure'}
                    stage = getattr(exc, 'cleanup_stage', None)
                    category = getattr(exc, 'cleanup_category', None)
                    diag['cleanup_failure_stage'] = stage if stage in stages else 'socket_close'
                    diag['cleanup_error_category'] = category if category in categories else 'close_failure'
                    if isinstance(exc, ReleasedCloseTimeout) and not failed:
                        diag['cleanup_status'] = 'CLEANUP_WARNING'
                    else:
                        diag['cleanup_status'] = 'ERROR'
                    if not failed and not isinstance(exc, ReleasedCloseTimeout):
                        diag['safe_error_code']='cleanup_error'
                        raise TurboError("cleanup_error") from None
                finally:
                    diag['cleanup_elapsed_s'] = self.clock() - close_started
        if diag['cleanup_status'] == 'CLEANUP_WARNING':
            return replace(result, cleanup_status='CLEANUP_WARNING',
                           completion_status='AUDIO_COMPLETE_CLEANUP_WARNING')
        return result
