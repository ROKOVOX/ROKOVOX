"""Text-free local timing summaries for admitted dialogue cues."""

from collections import defaultdict
from math import ceil
from statistics import median

from live_e2e.prosody import TURBO_MODEL


def cue_telemetry(row):
    transport = row.get('turbo_diagnostics', {})
    attempted = row.get('provider_called') is True
    mode = None
    is_turbo = row.get('tts_model') == TURBO_MODEL
    if is_turbo and 'persistent_turn' in row:
        mode = 'one_shot'
        if row['persistent_turn']:
            mode = 'persistent_reused' if transport.get('persistent_reused') else 'persistent_fresh'
    elif attempted:
        mode = 'http_stream'
    first_pcm = transport.get('first_pcm_s')
    if first_pcm is None and row.get('tts_first_pcm_s') is not None and row.get('tts_request_start_s') is not None:
        first_pcm = max(0., row['tts_first_pcm_s'] - row['tts_request_start_s'])
    skip = row.get('skip_reason')
    stage = transport.get('failure_stage') or transport.get('persistent_error_stage') or row.get('tts_request_stage')
    if stage is None and skip:
        stage = 'playback_queue' if row.get('tts_first_pcm_s') is not None else 'before_provider'
    if row.get('provider_suppressed'):
        stage = 'before_provider'
    return dict(
        number=row['number'], speaker=row.get('speaker'), speaker_key=row.get('speaker_key'),
        voice_id=row.get('voice_id'), voice_name=row.get('voice_name'),
        tts_model=row.get('tts_model'), transport_mode=mode,
        connection_s=transport.get('connection_complete_s', transport.get('open_elapsed_s')),
        first_pcm_s=first_pcm,
        generation_s=transport.get('final_audio_s') if is_turbo else row.get('generation_latency_s'),
        attempt_elapsed_s=row.get('generation_latency_s'),
        playback_queue_wait_s=row.get('playback_queue_wait_s'), total_lag_s=row.get('total_lag_s'),
        scheduler_status=row.get('scheduler_status'), tts_recovery_status=row.get('tts_recovery_status'),
        tts_recovery_reason=row.get('tts_recovery_reason'),
        safe_error_code=transport.get('safe_error_code') or row.get('tts_safe_error_code'),
        provider_error_code=transport.get('provider_error_code'), provider_http_status=transport.get('provider_http_status'),
        provider_response_shape=transport.get('provider_response_shape'), failure_stage=stage,
        skip_reason=skip, tts_breaker_state=row.get('tts_breaker_state'),
        uncertain_billing=bool(row.get('uncertain_billing')), provider_attempted=attempted,
        provider_attempts=row.get('provider_attempts', int(attempted)),
        input_sent=transport.get('input_sent_s') is not None if is_turbo else None,
    )


def _latency(values):
    if not values:
        return dict(n=0, small_sample=True, median_s=None, p95_s=None, max_s=None)
    values = sorted(values)
    return dict(n=len(values), small_sample=len(values) < 20, median_s=median(values),
                p95_s=values[ceil(.95 * len(values)) - 1], max_s=values[-1])


def voice_summary(rows, *, total_cues):
    groups = defaultdict(list)
    for row in rows:
        metric = cue_telemetry(row)
        if metric['voice_id']:
            groups[metric['voice_id'], metric['tts_model'], metric['transport_mode']].append(metric)
    result = []
    for (voice, model, mode), metrics in groups.items():
        requests = [m for m in metrics if m['provider_attempted']]
        result.append(dict(
            voice_id=voice, voice_name=metrics[-1]['voice_name'], model=model, transport_mode=mode,
            cues=len(metrics), retained_cues=len(rows), omitted_cues=max(0, total_cues - len(rows)),
            request_cues=len(requests), provider_attempts=sum(m['provider_attempts'] for m in metrics),
            confirmed_input_sent_cues=sum(m['input_sent'] is True for m in requests),
            errors=sum(m['safe_error_code'] is not None or m['scheduler_status'] == 'ERROR' for m in requests),
            timeouts=sum(m['safe_error_code'] in ('timeout', 'fast_skip_open_timeout')
                         or m['skip_reason'] == 'head_of_line_no_pcm' for m in requests),
            suppressed=sum(m['tts_recovery_status'] == 'suppressed_no_billing' for m in metrics),
            first_pcm=_latency([m['first_pcm_s'] for m in requests if m['first_pcm_s'] is not None]),
            generation=_latency([m['generation_s'] for m in requests if m['generation_s'] is not None]),
        ))
    return result
