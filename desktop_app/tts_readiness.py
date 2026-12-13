"""Explicit, bounded Turbo synthesis check, independent of playback and cache."""
from datetime import datetime, timezone
import json
import time

import httpx
from live_e2e.prosody import TURBO_MODEL
from live_e2e.elevenlabs_route import http_route, socks_proxy
from live_e2e.registry import default_registry
from live_e2e.elevenlabs_account import CreditLimitError
from live_e2e.turbo_ws import TurboError, safe_error_code
from live_e2e.elevenlabs_account import API, account_state
from .elevenlabs_credentials import load_credentials as load_env

from .credit_settings import CREDIT_MESSAGES
from .dialogue import SynthesisCancelled
from .npc_turbo import synthesize
from .offline_cache import enabled as offline_enabled
from .paths import DATA, LOGS, USER_ROOT
from .tts_admission import LiveTTS
from .persistent_turbo import PROXY_KEY
from .tts_recovery import TTSRecovery, classify_failure

MAX_ATTEMPTS = 5
STAGES = ('connection_start_s', 'connection_complete_s', 'connection_timeout_s',
          'connection_phase', 'tls_context_s', 'websocket_open_s', 'connection_teardown_s',
          'input_send_attempt_s', 'input_send_attempts', 'input_sent_s', 'received_pcm_bytes',
          'final_audio_s', 'server_final_received', 'failure_stage', 'safe_exception_class',
          'cleanup_status', 'provider_http_status')
MESSAGES = {
    **CREDIT_MESSAGES,
    'cancelled': 'проверка отменена',
    'wrong_model': 'выберите Eleven v4 Turbo',
    'no_key': 'укажите ключ ElevenLabs и подтверждение Creator',
    'no_voice': 'назначьте утверждённый голос Джейсону или Люсии',
    'account': 'проверьте Happ, доступ Creator, запрет перерасхода и баланс',
    'budget_rejected': 'защита бюджета отклонила запрос',
    'provider_circuit_open': 'действует защитная пауза TTS',
    'previous_input_billing_uncertain': 'предыдущая отправка не подтверждена, повтор заблокирован',
    'uncertain_input': 'результат отправки не подтверждён, повтора не будет',
    'timeout': 'истекло время ожидания, проверьте Happ',
    'invalid_result': 'ответ не подтверждён полностью',
    'success_streak_not_met': 'за пять попыток не получено двух полных ответов подряд',
    'voice_unavailable': 'выбранный голос недоступен',
    'authentication_error': 'проверьте ключ и разрешения ElevenLabs',
    'entitlement_denied': 'у аккаунта нет доступа к Turbo',
    'quota_exhausted': 'квота ElevenLabs исчерпана',
    'rate_limit': 'ElevenLabs временно ограничил частоту запросов',
}


def check(config, stop, progress, *, root=USER_ROOT, data=DATA, logs=LOGS, registry=None,
          connector=None):
    origin = time.perf_counter()
    report = dict(started_utc=datetime.now(timezone.utc).isoformat(), model=TURBO_MODEL,
                  attempts=[], consecutive_successes=0, ready=False, reason='account',
                  actual_debit='UNKNOWN')
    try:
        _check(config, stop, progress, report, origin, root, data, registry, connector)
    except CreditLimitError as exc:
        report['reason'] = 'cancelled' if stop.is_set() else str(exc)
    except Exception:
        # Account/HTTP exceptions can include credentials or private response text.
        report['reason'] = 'cancelled' if stop.is_set() else 'account'
    report['elapsed_s'] = time.perf_counter()-origin
    report['successes'] = sum(a['status'] == 'success' for a in report['attempts'])
    report['failures'] = len(report['attempts'])-report['successes']
    try:
        logs.mkdir(parents=True, exist_ok=True)
        temporary = logs/'tts-readiness.tmp'
        temporary.write_text(json.dumps(report, indent=2), encoding='utf-8')
        temporary.replace(logs/'tts-readiness.json')
    except OSError:
        report['diagnostic_write_failed'] = True
    return report


def _check(config, stop, progress, report, origin, root, data, registry, connector):
    if config['model'] != TURBO_MODEL or offline_enabled(config):
        report['reason'] = 'wrong_model'
        return
    env = load_env(root/'.env')
    key = env.get('ELEVENLABS_API_KEY')
    if not key or env.get('ELEVENLABS_CREATOR_CONFIRMED', '').lower() != 'true':
        report['reason'] = 'no_key'
        return
    registry = registry if registry is not None else default_registry()
    language = registry.language
    if stop.is_set():
        report['reason'] = 'cancelled'
        return
    recovery = TTSRecovery(clock=lambda: time.perf_counter()-origin, emit=lambda *a, **kw: None,
                           quarantine_matching_text=False)
    if recovery.breaker.snapshot()['state'] == 'OPEN':
        report['reason'] = 'provider_circuit_open'
        return
    proxy = socks_proxy(config.get(PROXY_KEY,''))
    with httpx.Client(base_url=API, headers={'xi-api-key':key}, timeout=20,
                      **http_route(proxy)) as client:
        account = account_state(client,env,startup_stage=lambda stage: report.update(account_stage=stage))
    live_tts = LiveTTS(config,account,stop,data,registry)
    from live_e2e.character_group import protagonist_ids
    voice = next((route.voice_id for route in (registry.resolve(key) for key in protagonist_ids(registry))
                  if route.voice_id in live_tts.approved_voices), None)
    if voice is None:
        report['reason'] = 'no_voice'
        return
    for number in range(1, MAX_ATTEMPTS+1):
        if stop.is_set():
            report['reason'] = 'cancelled'
            return
        progress(number)
        started = time.perf_counter()
        row = dict(number=number, frame_received_s=started-origin, tts_model=TURBO_MODEL,
                   voice_id=voice, tts_text=language.readiness_phrase, ocr_text=language.readiness_phrase,
                   prosody='unchanged', language_code=language.tts_code)

        def prepare():
            live_tts.validate(row,stop)
            recovery.before_provider(row)

        def submit_text(send):
            try:
                return live_tts.submit(row,stop,send)
            except CreditLimitError as exc:
                recovery.breaker.release_unsubmitted_probe(row.pop('_recovery_ticket', None))
                raise SynthesisCancelled(str(exc)) from None

        reason = 'ok'
        category = None
        try:
            pcm = synthesize(row, api_key=key, reserve=prepare, submit_text=submit_text, stop=stop, cancel=stop,
                             deliver=lambda pcm: None, origin=origin, connector=connector, proxy=proxy)
            diag = row['turbo_diagnostics']
            if not (pcm and diag.get('input_sent_s') is not None and diag.get('server_final_received')):
                raise TurboError('invalid_result')
        except SynthesisCancelled as exc:
            reason = str(exc) if str(exc) in MESSAGES else 'cancelled'
        except Exception as exc:
            reason = 'invalid_result' if str(exc) == 'invalid_result' else safe_error_code(exc)
            category = classify_failure(exc)

        diag = row.get('turbo_diagnostics', {})
        ticket = row.get('_recovery_ticket')
        sent = bool(diag.get('input_send_attempts') or diag.get('input_send_attempt_s') is not None
                    or diag.get('input_sent_s') is not None)
        uncertain = reason != 'ok' and sent
        if stop.is_set():
            reason = 'cancelled'
        success = reason == 'ok'
        if ticket:
            if success:
                recovery.breaker.success(ticket)
            elif reason == 'voice_unavailable':
                # An explicitly voice-specific error must not stop unrelated voices.
                if ticket == 'HALF_OPEN':
                    with recovery.breaker.lock:
                        recovery.breaker.half_busy = False
            elif reason != 'cancelled' or ticket == 'HALF_OPEN':
                recovery.breaker.failure(ticket, category if reason != 'cancelled' else 'transient',
                    pre_input_connection=(not sent and diag.get('failure_stage') == 'connection'
                                          and diag.get('safe_exception_class') == 'TimeoutError' and reason == 'timeout'))
        report['attempts'].append(dict(number=number, elapsed_s=time.perf_counter()-started,
            status='success' if success else 'failure', reason=reason, uncertain_input=uncertain,
            first_pcm_s=row.get('tts_first_pcm_s'),
            **{field: diag[field] for field in STAGES if field in diag}))
        report['consecutive_successes'] = report['consecutive_successes']+1 if success else 0
        report['reason'] = 'uncertain_input' if uncertain and reason != 'cancelled' else reason
        if report['consecutive_successes'] == 2:
            report['ready'] = True
            return
        # Repeat only after confirmed completion or a transient failure before any text send.
        if not success and not (category == 'transient' and not sent and
                                diag.get('failure_stage') == 'connection' and not stop.is_set()):
            return
    report['reason'] = 'success_streak_not_met'
