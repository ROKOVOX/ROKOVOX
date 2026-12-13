"""Allowlist-only, text-minimized local ZIP export. Never collects media/cache/env."""
import hashlib,json,os,re,tempfile,zipfile
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from .build_info import BUILD_MODES, valid_build_field

MAX_ZIP=5*1024*1024
MAX_PAYLOAD=4*1024*1024
MAX_FILE=512*1024
MAX_INPUT=4*1024*1024
FILES=('session-summary.json','resource-summary.json','scope.json','scheduler.json','budget-summary.json',
       'runtime.3.jsonl','runtime.2.jsonl','runtime.1.jsonl','runtime.jsonl')
KEYS=set('schema_version session_id kind time_s clock status action state previous_state reason safe_error_code request_stage transport_stage transport_exception timeout_s connection_timeout_s no_pcm uncertain_billing received_pcm_bytes server_final_received retries reconnections consecutive_failures cooldown_s recovery_attempts manual_action last_success_s downtime_s counts metadata final_state last_frame_health diagnostics_version build config_sha256 profile_sha256 voice_profile_sha256 diagnostics samples interval_s history_limit recent peaks warnings code monitor_s complete dropped_events written_events queue_high_water queue_capacity warning rotations history_truncated pruned_sessions writer_alive jsonl_limit_bytes stopped cues retained_cues output_underflows frame_s accepted_blocks reserve remaining_estimate planning_credit_units_per_char actual_debit requests_reserved input_characters max_requests max_chars continuous failed number priority allowed scope focus_state focus_reason characters cache_hit tts_model model fallback provider_called latency_s queue_s total_lag_s playback_start_s end_s partial frame_received_s committed_s tts_request_start_s tts_first_pcm_s audio_playback_start_s audio_playback_end_s local_tempo tempo_prediction_s tempo_prediction_evidence tempo_native_rushed tempo_backlog_s tempo_warning tempo_failure cpu_percent rss_bytes threads handles process_uptime_s monitor_uptime_s cpu_basis no_frame_s capture_state diagnostic_queue active_jobs backlog_age_s recovery_state resource_sample resource_warning session_identity session_end capture cue scheduler tts tts_recovery tts_turbo cache quota scope_skip credit_admission credit_policy frame_health admission_decision subtitle_profile profile_id startup startup_exception error resource_summary diagnostic_warning diagnostic_summary'.split())
ENUM=set('R1.1 R1.2 R1.3 legacy NOT_AVAILABLE UNKNOWN NOT_MEASURED CLOSED OPEN HALF_OPEN DISABLED WAITING FRAME_RECENT NO_FRAME ACTIVE BACKGROUND PROVISIONAL IDLE LEGACY running stopped success failure recovering dropped suppressed_no_billing manual_action_required voice_unavailable reserved rejected played skipped timeout connect_failure socket_failure transport_error premature_close rate_limit transient transient_server_error authentication entitlement budget quota permanent authentication_error entitlement_denied quota_exhausted connection receive receive_or_send input_or_reservation connection_or_reservation receiving input_send cleanup_error CLEANUP_WARNING CLEANUP_COMPLETE AUDIO_COMPLETE AUDIO_INCOMPLETE timeout transient_cue_failed confirmed_provider_complete circuit_breaker previous_input_billing_uncertain one_fresh_half_open_request one_fresh_transport_retry diagnostic_disk_error diagnostic_close_timeout prolonged_no_frame large_active_backlog logging_saturation sustained_memory_growth resource_metric_unavailable session_monotonic_seconds eleven_v4_turbo eleven_flash_v2_5 HIT MISS PLAYED ERROR SKIPPED STOPPED P0 P1 P2 main important minor story unknown original neutral trusted_named_character anchored_episode_reply_or_continuation bounded_episode_opening same_voice_model_history conservative_length_only verified_exact_cache'.split())

KEYS.update({'config_summary','dry_run','clocks','audible_onset','build_metadata','build_id','source_commit','exe_sha256','availability'})
KEYS.add('close_warning')
KEYS.update({'ui_rule','ui_context'})
ENUM.update('ui_system_row_rejected mixed_dialogue_ui ambiguous_ui_content non_dialogue_role ui_row_excluded cue_suppressed profile_system_pattern hud_counter ammo_counter item_counter item_quantity menu_controls key_control interaction_control'.split())
ENUM.update({'incompatible_inline_typography','ambiguous_inline_continuation'})
KEYS.update({'use_tts_cache','cache_mode'})
KEYS.update('selected_output selected_output_sha256 selected_hostapi output_selection_mode portaudio_device effective_output effective_output_sha256 effective_hostapi audio_output_reason'.split())
SAFE_AUDIO_ENUMS={'MME','Windows DirectSound','Windows WASAPI','Windows WDM-KS','ASIO',
    'system_default','named','audio_output_missing','audio_output_ambiguous','audio_default_missing',
    'audio_output_query_failed','audio_output_open_failed','opened','failed'}
ENUM.update(SAFE_AUDIO_ENUMS)
KEYS.update(('subtitle_continuity accepted_continuity rejected_label_continuity expiry_frame_count '
             'expiry_elapsed_time new_confirmed_appearance recovered_appearance suppressed_ocr_variant '
             'unattributed_body_continuity npc_full_body_continuity npc_lower_row_continuity appearance_id').split())
KEYS.update(('transport_mode connection_s generation_s attempt_elapsed_s tts_breaker_state '
             'provider_response_shape provider_attempted provider_attempts input_sent tts_recovery_status '
             'tts_recovery_reason scheduler_status').split())
ENUM.update(('one_shot persistent_reused persistent_fresh http_stream nested_error nested_detail '
             'top_level_error playback_queue before_provider missing_api_key invalid_authorization_header '
             'insufficient_permissions forbidden model_access_denied workspace_access_denied feature_not_available '
             'subscription_required insufficient_credits voice_access_denied concurrent_limit_exceeded '
             'too_many_concurrent_requests system_busy internal_error service_unavailable maintenance').split())
ENUM.update({'BYPASS','user_disabled','persistent_context','cache_scope_excluded'})
KEYS.update({'recent_errors','exception_type'})
ENUM.update({'resource_checkpoint_failed','resource_monitor_close_timeout'})
ENUM.add('tts_request_too_long')
from live_e2e.turbo_ws import SAFE_TURBO_ERROR_CODES, SAFE_EXCEPTION_CLASSES, SAFE_EXCEPTION_STAGES
ENUM.update(SAFE_TURBO_ERROR_CODES)
ENUM.update(SAFE_EXCEPTION_CLASSES | SAFE_EXCEPTION_STAGES)
KEYS.update({'exception_stage', 'cleanup_elapsed_s', 'tts_route', 'route_slot'})
ENUM.update('other_error provider_error_unrecognized invalid_api_key unauthorized permission_denied model_not_available quota_exceeded rate_limit_exceeded internal_server_error voice_not_found voice_not_available'.split())
KEYS.update({'provider_error_code','provider_http_status'})
KEYS.update({'head_no_pcm_blocked_since_s','head_of_line_wait_s','recovery_cancel_reason','uncertain_billing','head_abandon_failed'})
KEYS.update({'pre_input_connection_recovery','connection_phase','tls_context_s','websocket_open_s','connection_teardown_s'})
ENUM.update({'tls_context','websocket_open','connected'})
KEYS.update({'fast_skip_reason','open_elapsed_s','logical_release_s','physical_cleanup_s','pending_cleanup_count'})
ENUM.update({'fast_skip','fast_skip_cleanup','FAST_SKIP'})
KEYS.update({'cue_age_s','first_pcm_ready_s','tts_phase','audio_owner_number',
             'audio_owner_priority','waiting_p0_number'})
ENUM.update({'pcm_ready','preparing_audio','awaiting_pcm','input_started','before_input'})
KEYS.update('turbo_connection_mode connection_id turn_id persistent_turn persistent_reused session_input_sent_s session_flush_sent_s network_first_pcm_s session_turn_final_s turn_final_received playback_ready_pcm_s persistent_error_stage cleanup_status'.split())
ENUM.update('legacy persistent turbo_persistent tts_turbo npc_turbo turn_result socket_opened socket_reused socket_closed socket_open_failed socket_cleanup keep_alive_attempt keep_alive_failed idle_server_error legacy_fallback voice_not_in_pool voice_slot_busy voice_slot_disabled pool_stopped peer_closed stale_frame turn_failed playback_ready after_turn_final before_turn idle missing_turn_final unexpected_session_final'.split())
ENUM.update({'head_of_line_no_pcm','head_abandon_failed'})
KEYS.add('verified_remaining')
KEYS.update({'reserved_credits','active_reserved_credits','uncertain_reserved_credits',
             'balance_checked_at','balance_source','reservation_units','request_credit_rate'})
ENUM.update({'elevenlabs_subscription','completed','uncertain','credit_balance_unavailable',
             'credit_journal_unavailable','credit_journal_capacity','credit_snapshot_conflict',
             'credit_input_reserved','credit_admission_failed'})
KEYS.update({'session_credit_limit', 'balance_status', 'remaining'})
ENUM.update({'session_credit_limit', 'credit_backup_unavailable',
             'checking', 'verified', 'unavailable'})
ENUM.update({'verified_credit_exhausted', 'verified_credit_reserve', 'estimated_credit_reserve',
             'session_character_cap', 'tts_request_too_long', 'credit_rejected'})
ENUM.update({'provisional_queue_full', 'provisional_expired', 'npc_handoff_to_p0'})
KEYS.update('cue_diagnostics scheduler_summary scope_summary cache_stats cache_counter_persistence audio_recording ocr_rejected finished npc_pool npc_voice speaker_resolution tts_model tts_model_effective tempo npc_turbo processed_samples capacity_samples retained_samples start_sample generation_latency_s synthesis_stage_s playback_queue_wait_s tts_queue_wait_s'.split())
ENUM.update('budget_rejected invalid_credentials permission_denied socket_timeout connect_timeout cancelled stale_tts_cue server_error OtherError TimeoutError TurboError EOFError OSError SSLError SSLCertVerificationError ConnectionRefusedError ConnectionResetError InvalidHandshake InvalidMessage InvalidStatus connection_or_reservation voice_specific_failure playback_started playback_finished synthesis_finished admitted lag_threshold_exceeded session_stop foreground_arrived background_expired stale_cue foreground_pending background_queue_full'.split())
ENUM.update({'contextual_all','named_characters','leads_only','story_only','all_dialogue',
    'percent of one core; interval process_time/monotonic','perf_counter minus session origin',
    'capture source clock; not guaranteed subtitle first visible','NOT_MEASURED; DAC output is not physical speech onset'})
KEYS.update('active_model request_attempt released_units requests_released released_characters net_input_characters jobs played errors skips max_inflight_synthesis max_background_jobs max_actual_start_lag_s lag_threshold_exceeded classification_uncertain'.split())
KEYS.update('failure_stage safe_exception_class connection_complete_s input_send_attempts input_send_attempt_s input_sent_s flush_sent_s first_pcm_s turn_final_s'.split())
ENUM.update('released one_fresh_early_p0_request confirmed_pre_input_open_failure'.split())
SAFE_KINDS=set('admission_decision audio audio_recording cache cache_counter_persistence cache_stats capture credit_admission credit_policy cue cue_diagnostics diagnostic_summary diagnostic_warning error fast_skip_cleanup finished frame_health npc_pool npc_turbo npc_voice ocr_rejected quota resource_sample resource_summary resource_warning scheduler scheduler_summary scope_skip scope_summary session_end session_identity speaker_resolution startup startup_exception subtitle_profile tts tts_model tts_model_effective tts_recovery tts_turbo turbo_persistent voice_access'.split())
SAFE_KINDS.add('audio_output')
SAFE_ACTIONS=set('admitted fast_skip keep_alive_attempt keep_alive_failed idle_server_error legacy_fallback playback_finished playback_started skipped socket_cleanup socket_closed socket_opened socket_open_failed socket_reused synthesis_finished synthesis_started tts_error turn_result'.split())
SAFE_ACTIONS.update({'opened','failed'})
ENUM.add('idle_timeout')
SAFE_KINDS.update({'ocr_frame_error','ocr_recovery','subtitle_track'})
SAFE_ACTIONS.update({'recovered','confirmed','closed'})
SAFE_ACTIONS.add('suppressed')
ENUM.update(('stable_reading short_dropout rejected_label_continuity unattributed_body_continuity '
             'npc_full_body_continuity npc_lower_row_continuity missing_frame_count missing_elapsed_time '
             'partial_evidence_expired same_lane_replacement track_capacity').split())
KEYS.update({'consecutive_ocr_errors','ocr_error_limit','ocr_hresult'})
ENUM.update({'temporary_ocr_backend_error','ocr_frame_error_limit','ocr_frame_processing_resumed'})
SAFE_SKIP_REASONS=set('fast_skip_open_timeout fast_skip_cleanup_capacity npc_handoff_to_p0 tts_failed head_of_line_no_pcm provisional_queue_full provisional_expired session_stop foreground_arrived background_expired stale_cue foreground_pending background_queue_full'.split())
ENUM.update(SAFE_SKIP_REASONS)
SAFE_SKIP_REASONS.update({'duplicate_scheduler_guard','stale_before_tts','stale_before_playback','dropped_backlog'})
ENUM.update(SAFE_SKIP_REASONS | {'duplicate_same_appearance','duplicate_recent_prefix'})
ENUM.update({'named_lane_retained','confirmed_lane_clear'})
KEYS.update({'max_waiting_jobs','max_waiting_age_s','subtitle_continuity',
             'duplicate_same_appearance','duplicate_recent_prefix'})
KEYS.update({'stop_requested','source','session_state','tts_state','has_exception'})
SAFE_KINDS.add('stop_requested')
ENUM.update({'user_stop','window_close','capture_failure','worker_exception','internal_shutdown',
             'unexpected_exit','stop_button','close_event','stop_event','capture_worker',
             'session_worker','capture_complete','starting','running','signal_lost','scheduler_active',
             'AFTER_DELIVERY_NO_REPLAY','BEFORE_DELIVERY_ORIGINAL_PCM','recording_disk_limit'})

def sanitize(value,key='',depth=0):
    if depth>12:return '[TRUNCATED]'
    if value is None or type(value) in (bool,int):return value
    if type(value) is float:return value if value==value and abs(value)!=float('inf') else None
    if isinstance(value,str):
        if key=='balance_checked_at' and re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{6})?\+00:00',value):return value
        if key=='source_commit' and re.fullmatch('[0-9a-f]{40}',value):return value
        if key=='mode':return value if value in BUILD_MODES else '[REDACTED]'
        if key=='build_id' and re.fullmatch(r'(?:R\d+\.\d+(?:\.\d+)?[a-z]?(?:-RC)?-\d{8}|P1(?:\.2)?-Persistent-Turbo|TR3-1-RC-CAST27)',value):return value
        if key=='kind' and value in SAFE_KINDS:return value
        if key=='action' and value in SAFE_ACTIONS:return value
        if key.endswith('_sha256') and re.fullmatch('[0-9a-f]{64}',value):return value
        if key=='session_id' and re.fullmatch(r'\d{8}-\d{6}-\d{6}(?:-[0-9a-f]{8})?',value):return value
        return value if value in ENUM else '[REDACTED]'
    if isinstance(value,list):return [sanitize(v,key,depth+1) for v in value[:120]]
    if isinstance(value,dict):
        result={}
        for k,v in list(value.items())[:160]:
            if k in ('version','built_at') and key=='build_metadata':
                if valid_build_field(k,v):result[k]=v
            elif k=='voice_id' and isinstance(v,str):result['voice_id_sha256']=hashlib.sha256(v.encode()).hexdigest()
            elif k=='skips' and isinstance(v,dict):
                result[k]={reason:count for reason,count in v.items()
                           if reason in SAFE_SKIP_REASONS and type(count) is int}
            elif k=='source' and value.get('kind')!='stop_requested':
                continue
            elif k=='mode' and key=='build_metadata' and isinstance(v,str):
                result[k]=sanitize(v,k,depth+1)
            elif k in KEYS:result[k]=sanitize(v,k,depth+1)
        return result
    return '[REDACTED]'

def linked(path):return path.is_symlink() or getattr(path,'is_junction',lambda:False)()

def schema_truncates(value,depth=0):
    if depth>12:return True
    if isinstance(value,dict):return len(value)>160 or any(schema_truncates(v,depth+1) for v in value.values())
    if isinstance(value,list):return len(value)>120 or any(schema_truncates(v,depth+1) for v in value)
    return False

@contextmanager
def open_session_file(path,base):
    if linked(path):raise ValueError('linked_input_rejected')
    fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
    try:
        if os.name=='nt':
            import ctypes,msvcrt
            from ctypes import wintypes as w
            buf=ctypes.create_unicode_buffer(32768)
            n=ctypes.WinDLL('kernel32',use_last_error=True).GetFinalPathNameByHandleW(w.HANDLE(msvcrt.get_osfhandle(fd)),buf,len(buf),0)
            if not n or n>=len(buf):raise ValueError('input_path_unverifiable')
            actual=Path(buf.value.removeprefix('\\\\?\\')).resolve()
        else:actual=Path(os.readlink(f'/proc/self/fd/{fd}')).resolve()
        if actual!=base/path.name:raise ValueError('input_escape_rejected')
        with os.fdopen(fd,'rb',closefd=False) as f:
            yield f
    finally:os.close(fd)

def safe_read(path,base,*,tail=False):
    with open_session_file(path,base) as f:
        if tail:
            f.seek(0,2);size=f.tell();f.seek(max(0,size-(MAX_INPUT+1)))
        return f.read(MAX_INPUT+1)

def export_session(runs_root,session,destination,*,overwrite=False):
    root=Path(runs_root);folder=Path(session);dest=Path(destination)
    if dest.suffix.lower()!='.zip':raise ValueError('zip_extension_required')
    if linked(root) or linked(folder) or folder.resolve().parent!=root.resolve():raise ValueError('invalid_session_path')
    base=folder.resolve()
    if linked(dest):raise ValueError('linked_destination_rejected')
    if dest.exists() and not overwrite:raise FileExistsError('export_exists')
    class WarningList(list):
        def append(self,item):
            if len(self)<64 and item not in self:super().append(item)
    warnings=WarningList();payload={};total=0;session_complete=False;resource_complete=False;rotations=0;optional=[]
    for name in FILES:
        p=base/name
        if not p.exists():
            match=re.fullmatch(r'runtime\.([123])\.jsonl',name)
            if match and int(match[1])>rotations:optional.append(name)
            else:warnings.append(dict(file=name,reason='missing'))
            continue
        try:
            raw=safe_read(p,base,tail=name.endswith('.jsonl'))
            if len(raw)>MAX_INPUT:
                warnings.append(dict(file=name,reason='input_truncated'))
                if name.endswith('.jsonl'):
                    # The extra byte reveals whether the retained tail starts
                    # on a line boundary. Never parse a cut line as corrupt.
                    first_boundary=raw.find(b'\n')
                    raw=raw[first_boundary+1:] if first_boundary>=0 else b''
                else:raw=raw[:MAX_INPUT]
            if name.endswith('.jsonl'):
                lines=deque();size=0
                for line in raw.splitlines():
                    if len(line)>65536:warnings.append(dict(file=name,reason='oversized_line'));continue
                    try:record=json.loads(line)
                    except (ValueError,UnicodeError):warnings.append(dict(file=name,reason='invalid_line'));continue
                    if not isinstance(record,dict):warnings.append(dict(file=name,reason='invalid_line'));continue
                    if schema_truncates(record):warnings.append(dict(file=name,reason='schema_truncated'))
                    part=(json.dumps(sanitize(record),ensure_ascii=False)+'\n').encode()
                    while size+len(part)>MAX_FILE and lines:
                        warnings.append(dict(file=name,reason='output_truncated'))
                        size-=len(lines.popleft())
                    if len(part)>MAX_FILE:
                        warnings.append(dict(file=name,reason='output_truncated'));continue
                    lines.append(part);size+=len(part)
                data=b''.join(lines)
            else:
                record=json.loads(raw)
                if schema_truncates(record):warnings.append(dict(file=name,reason='schema_truncated'))
                if not isinstance(record,dict):raise ValueError('invalid_summary')
                if name=='session-summary.json':
                    count=record.get('rotations',0)
                    if type(count) is int and count>=0:rotations=min(count,3)
                    else:warnings.append(dict(file=name,reason='invalid_rotation_count'))
                    session_complete=isinstance(record,dict) and record.get('complete') is True
                    if not session_complete:warnings.append(dict(file=name,reason='partial_checkpoint'))
                    if record.get('history_truncated') or record.get('dropped_events'):warnings.append(dict(file=name,reason='incomplete_history'))
                if name=='resource-summary.json':
                    resource_complete=isinstance(record,dict) and record.get('complete') is True and record.get('samples',0)>0
                    if not resource_complete:warnings.append(dict(file=name,reason='incomplete_or_unsampled'))
                data=json.dumps(sanitize(record),ensure_ascii=False).encode()
                if len(data)>MAX_FILE:warnings.append(dict(file=name,reason='oversized_json'));continue
            if total+len(data)>MAX_PAYLOAD:warnings.append(dict(file=name,reason='payload_limit'));continue
            payload[name]=data;total+=len(data)
        except (OSError,ValueError,UnicodeError,RecursionError):warnings.append(dict(file=name,reason='invalid_or_unreadable'))
    manifest=dict(schema_version=1,export_type='sanitized_diagnostics',privacy='No media, credentials, raw dialogue or raw provider payloads',
        complete_evidence=session_complete and resource_complete and not warnings,
        files=[dict(name=n,bytes=len(d),sha256=hashlib.sha256(d).hexdigest()) for n,d in payload.items()],
        warnings=warnings[:64],max_zip_bytes=MAX_ZIP,max_payload_bytes=MAX_PAYLOAD,max_files=10)
    manifest['absent_optional_segments']=optional
    # Deduplicate repeated corruption warnings; manifest itself stays small.
    manifest['warnings']=list({(w['file'],w['reason']):w for w in manifest['warnings']}.values())
    fd,temp=tempfile.mkstemp(prefix='.sub2voice-export-',suffix='.tmp',dir=dest.parent);os.close(fd)
    try:
        with zipfile.ZipFile(temp,'w',compression=zipfile.ZIP_STORED) as z:
            for name,data in payload.items():z.writestr(name,data)
            z.writestr('manifest.json',json.dumps(manifest,ensure_ascii=False))
        if Path(temp).stat().st_size>MAX_ZIP:raise ValueError('zip_limit_exceeded')
        if dest.exists() and not overwrite:raise FileExistsError('export_exists')
        os.replace(temp,dest)
    finally:
        if Path(temp).exists():Path(temp).unlink()
    return manifest
