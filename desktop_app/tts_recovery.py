"""Bounded provider recovery shared by both models; no network of its own."""
import threading
import time
from collections import OrderedDict
from live_e2e.prosody import TURBO_MODEL,FLASH_MODEL
from .dialogue import SynthesisCancelled
from live_e2e.turbo_ws import safe_error_code
from live_e2e.turbo_connector import FAST_SKIP_REASONS
from .persistent_turbo import UNSAFE_BOUNDARIES


TRANSIENT={'timeout','premature_close','transport_error','socket_failure','connection_error','connect_failure','transient_server_error','rate_limit'}
RECOVERY_TICKETS={'HALF_OPEN','EARLY_P0'}
WARM_PERSISTENT='WARM_PERSISTENT'
EARLY_P0_DELAY_S=1.
MESSAGES={'authentication':'Проверьте API key ElevenLabs и разрешение Text to Speech.',
          'entitlement':'У аккаунта нет доступа к выбранной модели или голосу.',
          'budget':'Внутренняя проверка учёта кредитов отклонила запрос. Проверьте диагностику и перезапустите сессию.',
          'quota':'Квота ElevenLabs исчерпана. Проверьте аккаунт.',
          'permanent':'TTS остановлен до ручной проверки настроек/доступа. Захват продолжает работать.'}
UNKNOWN_PROVIDER_MESSAGE = ('ElevenLabs вернул нераспознанную ошибку. '
                            'Проверьте журнал и перезапустите сессию вручную. Захват продолжает работать.')


def notice_route(row):
    if row['tts_model'] == FLASH_MODEL:
        return {'tts_route': 'http_stream'}
    if row.get('persistent_turn') is False:
        return {'tts_route': 'one_shot'}
    if row.get('persistent_turn') is True and row.get('route_slot') is not None:
        return {'tts_route': 'persistent', 'route_slot': row['route_slot']}
    return {}


def classify_failure(exc):
    import httpx
    if isinstance(exc,(httpx.TimeoutException,httpx.TransportError)):return 'transient'
    code=str(exc)
    if code in TRANSIENT:return 'transient'
    if code in {'invalid_credentials','authentication_error'}:return 'authentication'
    if code in {'entitlement_denied','permission_denied'}:return 'entitlement'
    if code=='budget_rejected':return 'budget'
    if code=='quota_exhausted':return 'quota'
    return 'permanent'


def confirmed_pre_input_open_failure(row, exc):
    """An open failed before the connector returned a socket to the sender."""
    diag=row.get('turbo_diagnostics',{})
    code=safe_error_code(exc)
    return (row['tts_model']==TURBO_MODEL and diag.get('failure_stage')=='connection'
            and diag.get('connection_phase')=='websocket_open'
            and not diag.get('received_pcm_bytes') and row.get('tts_first_pcm_s') is None
            and not diag.get('input_send_attempts')
            and all(diag.get(k) is None for k in ('connection_complete_s','input_send_attempt_s','input_sent_s'))
            and (code in {'fast_skip_open_timeout','connect_failure'} or
                 (code=='timeout' and diag.get('safe_exception_class')=='TimeoutError')))


class CircuitBreaker:
    def __init__(self,clock=time.perf_counter):
        self.clock=clock;self.lock=threading.Lock();self.state='CLOSED';self.failures=0
        self.until=0;self.recoveries=0;self.manual=False;self.half_busy=False;self.last_success=None
        self.opened_at=None
        self.permanent=False
        self.recheck_requested=False
        self.connection_failures=0;self.connection_recovery=False
        self.one_shot_open_failures=0;self.one_shot_open_recovery=False
        self.early_available_at=None
        self.early_used=False
    def request_recheck(self):
        with self.lock:
            self.recheck_requested=True
            if self.permanent:return False  # requires fresh Start/preflight
            if self.half_busy:return False
            self.early_available_at=None
            self.one_shot_open_recovery=False
            self.state='HALF_OPEN';self.manual=False;self.until=0
            return True
    def preflight_complete(self, *, new_session=False):
        """Called after account and available-credit checks, never by automatic retry."""
        with self.lock:
            if not self.half_busy and (self.recheck_requested or (new_session and self.permanent)):
                self.early_available_at=None
                self.one_shot_open_recovery=False
                self.state='HALF_OPEN';self.manual=False;self.permanent=False;self.until=0
                self.recheck_requested=False
    def snapshot(self):
        with self.lock:
            if self.state=='OPEN' and not self.manual and not self.half_busy and self.clock()>=self.until:
                self.state='HALF_OPEN';self.early_available_at=None
            return dict(state=self.state,consecutive_failures=self.failures,cooldown_s=max(0,self.until-self.clock()),
                        pre_input_connection_recovery=self.connection_recovery,
                        recovery_attempts=self.recoveries,manual_action=self.manual,last_success_s=self.last_success,
                        downtime_s=0 if self.opened_at is None else max(0,self.clock()-self.opened_at))
    def acquire(self,*,cue_age=None,priority=None,warm_persistent=False):
        self.snapshot()
        with self.lock:
            # A checked live socket does not need the failing one-shot open.
            if (warm_persistent and self.state in {'OPEN','HALF_OPEN'} and self.one_shot_open_recovery
                    and not self.manual and not self.permanent):
                return WARM_PERSISTENT
            if (self.state=='OPEN' and not self.manual and not self.half_busy
                    and self.early_available_at is not None and not self.early_used and priority=='P0'
                    and cue_age is not None):
                now=self.clock()
                if self.early_available_at<=now<self.until and cue_age<=now-self.opened_at:
                    self.early_used=True;self.half_busy=True
                    return 'EARLY_P0'
            if self.state=='OPEN' or (self.state=='HALF_OPEN' and self.half_busy):return None
            if (self.state=='HALF_OPEN' and self.connection_recovery and
                    cue_age is not None and cue_age>max(0,self.clock()-self.until)):return None
            ticket=self.state
            if ticket=='HALF_OPEN':self.half_busy=True
            return ticket
    def success(self,ticket):
        with self.lock:
            self.last_success=self.clock()
            # An in-flight success proves reachability, not recovery from a
            # permanent account/budget failure. Permit one fresh recovery cue.
            if self.manual or ticket==WARM_PERSISTENT:return
            self.failures=0
            self.connection_failures=0
            self.one_shot_open_failures=0
            if ticket=='CLOSED' and self.state=='OPEN':
                if self.half_busy or self.connection_recovery or self.early_used:return
                self.state='HALF_OPEN';self.half_busy=False;self.until=0
                self.early_available_at=None
            elif ticket in RECOVERY_TICKETS:
                if ticket=='EARLY_P0' and not self.connection_recovery:
                    self.half_busy=False
                    return
                self.state='CLOSED';self.half_busy=False;self.recoveries=0;self.manual=False
                self.opened_at=None
                self.connection_recovery=False
                self.one_shot_open_recovery=False
                self.early_available_at=None
                self.early_used=False
    def failure(self,ticket,category,*,pre_input_connection=False,one_shot=False):
        with self.lock:
            self.failures+=1
            opening=pre_input_connection is True and category=='transient'
            self.connection_failures=self.connection_failures+1 if opening else 0
            one_shot_open=opening and one_shot is True
            self.one_shot_open_failures=self.one_shot_open_failures+1 if one_shot_open else 0
            if not one_shot_open:
                self.one_shot_open_recovery=False
            if self.opened_at is None and (category!='transient' or ticket in RECOVERY_TICKETS or self.failures>=3):
                self.opened_at=self.clock()
            if category!='transient':
                self.early_available_at=None
                self.state='OPEN';self.manual=True;self.permanent=True;self.half_busy=False;self.connection_recovery=False;return
            if self.permanent:return
            if self.state=='OPEN' and self.connection_recovery and not pre_input_connection:
                self.early_available_at=None;self.connection_recovery=False
                self.until=max(self.until,self.clock()+30)
            if ticket=='EARLY_P0':
                self.half_busy=False
                return  # Keep the normal cooldown. The early permit is spent.
            if ticket=='HALF_OPEN':
                self.recoveries+=1;self.half_busy=False;self.state='OPEN'
                self.manual=self.recoveries>=3
                self.connection_recovery=self.connection_recovery and pre_input_connection is True
                self.until=self.clock()+((10 if self.recoveries==1 else 20) if self.connection_recovery else (60 if self.recoveries==1 else 120))
            elif self.state=='CLOSED' and self.failures>=3:
                self.connection_recovery=self.connection_failures>=3
                self.one_shot_open_recovery=self.connection_recovery and self.one_shot_open_failures==self.failures
                now=self.clock()
                self.state='OPEN';self.opened_at=now
                self.until=now+(5 if self.connection_recovery else 30)
                self.early_available_at=now+EARLY_P0_DELAY_S if self.connection_recovery else None
                self.early_used=False

    def cancel_probe(self,ticket):
        if ticket=='EARLY_P0':
            with self.lock:self.half_busy=False
        elif ticket=='HALF_OPEN':
            self.failure(ticket,'transient')

    def release_unsubmitted_probe(self, ticket):
        if ticket in RECOVERY_TICKETS:
            with self.lock:
                self.half_busy = False


_GLOBAL=CircuitBreaker()
_CREDIT_LOCK=threading.Lock()
_CREDIT_LEFT={}
_UNCERTAIN_INPUTS=set()

def input_identity(row):
    import hashlib
    return hashlib.sha256(repr((row['tts_model'],row['voice_id'],row.get('tts_text',''))).encode()).digest()

def input_quarantined(row):
    with _CREDIT_LOCK:
        return input_identity(row) in _UNCERTAIN_INPUTS or len(_UNCERTAIN_INPUTS)>=4096


def quarantine_input(row):
    with _CREDIT_LOCK:
        _UNCERTAIN_INPUTS.add(input_identity(row))

def carry_budget(budget,key, *, allow_below_reserve=False):
    """Carry account reservations across sessions, including uncertain charges."""
    import hashlib
    identity=hashlib.sha256(key.encode()).digest()
    with _CREDIT_LOCK:
        if identity not in _CREDIT_LEFT and len(_CREDIT_LEFT)>=32:
            raise RuntimeError('credit_session_capacity_reached')
        left,epoch=_CREDIT_LEFT.get(identity,(budget.left,0))
        if budget.left<left:
            # A newer, lower verified balance may already include old holds.
            epoch+=1
        budget.left=min(budget.left,left)
        _CREDIT_LEFT[identity]=(budget.left,epoch)
        if budget.left<getattr(budget,'reserve_floor',0) and not allow_below_reserve:
            raise RuntimeError('credit_reserve_insufficient_after_carry')
    original=budget.claim
    def claim(text):
        with _CREDIT_LOCK:
            budget.left,current_epoch=_CREDIT_LEFT[identity]
            original(text)
            _CREDIT_LEFT[identity]=(budget.left,current_epoch)
    budget.claim=claim
    original_refund=getattr(budget,'refund_unsubmitted',None)
    if original_refund is not None:
        def refund(characters):
            with _CREDIT_LOCK:
                left,current_epoch=_CREDIT_LEFT[identity]
                budget.left=left
                units=original_refund(characters)
                if epoch!=current_epoch:
                    budget.left=left
                    return 0
                _CREDIT_LEFT[identity]=(budget.left,current_epoch)
                return units
        budget.refund_unsubmitted=refund


class TTSRecovery:
    def __init__(self,*,clock,emit,flash_voices=None,breaker=None,quarantine_matching_text=True):
        self.clock=clock;self.emit=emit;self.flash_voices=flash_voices or {};self.breaker=breaker or _GLOBAL
        self.quarantine_matching_text = quarantine_matching_text
        import math,re
        for voice,settings in self.flash_voices.items():
            if (not isinstance(voice,str) or not re.fullmatch(r'[A-Za-z0-9_-]+',voice) or not isinstance(settings,dict)
                    or not {'stability','similarity_boost','style','use_speaker_boost'}<=settings.keys()
                    or settings.keys()-{'stability','similarity_boost','style','use_speaker_boost','speed'}
                    or type(settings['use_speaker_boost']) is not bool
                    or settings.get('speed',1)!=1
                    or any(type(settings[k]) not in (int,float) or not math.isfinite(settings[k]) or
                           not 0<=settings[k]<=1 for k in ('stability','similarity_boost','style'))):
                raise ValueError('invalid_verified_flash_configuration')
        self.turbo_failures=0;self.fallback_until=-1;self.lock=threading.Lock();self.notices=OrderedDict()
        self.previous_state=self.breaker.snapshot()['state']
        self.blocked_voices=set()
    def notice(self,row,**fields):
        fields.update(notice_route(row))
        row['tts_recovery_status']=fields.get('status')
        row['tts_recovery_reason']=fields.get('reason')
        snapshot=self.breaker.snapshot()
        row['tts_breaker_state']=snapshot['state']
        if fields.get('request_stage'):
            row['tts_request_stage']=fields['request_stage']
        if fields.get('safe_error_code'):
            row['tts_safe_error_code']=fields['safe_error_code']
        if fields.get('uncertain_billing') is True:
            row['uncertain_billing']=True
        with self.lock:
            self.notices[row['number']]=fields
            while len(self.notices)>128:self.notices.popitem(last=False)
            previous=self.previous_state;self.previous_state=snapshot['state']
        self.emit('tts_recovery',number=row['number'],active_model=row['tts_model'],
                  retries=max(0,row.get('recovery_attempt',1)-1),
                  previous_state=previous,reconnections=max(0,row.get('recovery_attempt',1)-1),
                  **snapshot,**{k:v for k,v in fields.items() if k!='retries'})
    def model(self,row):
        if row['tts_model']!=TURBO_MODEL:return row['tts_model']
        state=self.breaker.snapshot()
        with self.lock:
            fallback=self.clock()<self.fallback_until and row['voice_id'] in self.flash_voices
        return FLASH_MODEL if fallback and state['state']=='CLOSED' else TURBO_MODEL
    def scheduler_event(self,kind,**fields):
        if kind=='error':
            with self.lock:notice=self.notices.get(fields.get('number'))
            if notice and notice.get('status') != 'success':
                safe={k:v for k,v in fields.items() if k!='message'}
                self.emit('tts_recovery',**safe,**{k:v for k,v in notice.items() if k not in safe})
                return
        self.emit(kind,**fields)
    def before_provider(self,row):
        if row.get('uncertain_billing') or (self.quarantine_matching_text and input_quarantined(row)
                                             and not row.get('attempt_session')):
            row['provider_suppressed']=True
            self.notice(row,status='suppressed_no_billing',reason='previous_input_billing_uncertain')
            raise SynthesisCancelled('previous_input_billing_uncertain')
        with self.lock:blocked=(row['tts_model'],row['voice_id']) in self.blocked_voices
        if blocked:
            row['provider_suppressed']=True
            self.notice(row,status='voice_unavailable',reason='voice_specific_failure')
            raise SynthesisCancelled('voice_unavailable')
        # The process-global breaker and session-relative cue clocks have
        # different origins. Compare elapsed durations, never their timestamps.
        age=max(0,self.clock()-row['frame_received_s']) if 'frame_received_s' in row else float('inf')
        warm_persistent=(row['tts_model']==TURBO_MODEL and row.get('persistent_turn') is True and
                         row.get('turbo_diagnostics',{}).get('persistent_reused') is True)
        ticket=self.breaker.acquire(cue_age=age,priority=row.get('priority'),warm_persistent=warm_persistent)
        if ticket is None:
            row['provider_suppressed']=True
            self.notice(row,status='suppressed_no_billing',reason='circuit_breaker')
            raise SynthesisCancelled('provider_circuit_open')
        row['_recovery_ticket']=ticket
        if ticket=='HALF_OPEN':self.notice(row,status='recovering',reason='one_fresh_half_open_request')
        if ticket=='EARLY_P0':self.notice(row,status='recovering',reason='one_fresh_early_p0_request')
    def reject_local_credit(self, row, code, message):
        self.breaker.release_unsubmitted_probe(row.pop('_recovery_ticket', None))
        row['provider_suppressed'] = True
        self.notice(row, status='credit_rejected', reason=code, safe_error_code=code,
                    request_stage='connection_or_reservation', actionable_message=message)
    def abandon_no_pcm(self,row):
        # Called before B1 releases later audio. Even a send racing cancellation
        # is quarantined conservatively; no refund or paid retry is permitted.
        if self.quarantine_matching_text:
            quarantine_input(row)
        row.update(recovery_cancel_reason='head_of_line_no_pcm',uncertain_billing=True)
    def provider_failure(self,row,exc,ticket,*,pre_input_connection=False,observed=False):
        if safe_error_code(exc)=='voice_unavailable':
            with self.lock:self.blocked_voices.add((row['tts_model'],row['voice_id']))
            if ticket in RECOVERY_TICKETS:
                with self.breaker.lock:self.breaker.half_busy=False
            self.notice(row,status='voice_unavailable',reason='voice_specific_failure')
            return
        category=classify_failure(exc)
        if ticket or observed:
            self.breaker.failure(ticket,category,pre_input_connection=pre_input_connection,
                                 one_shot=row.get('persistent_turn') is False)
        if category=='transient' and row['tts_model']==TURBO_MODEL:
            with self.lock:
                self.turbo_failures+=1
                if self.turbo_failures>=2:self.fallback_until=self.clock()+30
        return category
    def observe_idle_error(self,voice,exc,diag):
        row=dict(number=None,tts_model=TURBO_MODEL,voice_id=voice,
                 persistent_turn=True, route_slot=diag.get('route_slot'))
        category=self.provider_failure(row,exc,None,observed=True)
        if category:
            code=safe_error_code(exc)
            self.notice(row,status='failure',reason=category,safe_error_code=code,
                        request_stage=diag['persistent_error_stage'],uncertain_billing=False,
                        actionable_message=UNKNOWN_PROVIDER_MESSAGE if code=='server_error' else MESSAGES.get(category))
    def run(self,job,action):
        row=job.row
        deadline=row['frame_received_s']+(3 if job.priority==2 else 10)
        for attempt in (1,2):
            if job.cancel.is_set():raise SynthesisCancelled('cancelled_before_attempt')
            if self.clock()>=deadline:
                self.notice(row,status='dropped',reason='stale_cue');raise SynthesisCancelled('stale_tts_cue')
            row['recovery_attempt']=attempt;row['provider_suppressed']=False
            row['recovery_timeout_s']=max(.1,min(15,deadline-self.clock()))
            row.pop('_recovery_ticket',None)
            row.pop('tts_safe_error_code',None)
            row.pop('tts_request_stage',None)
            try:
                result=action()
                if row.get('recovery_cancel_reason')=='head_of_line_no_pcm':
                    raise SynthesisCancelled('head_of_line_no_pcm')
                ticket=row.pop('_recovery_ticket',None)
                if ticket:
                    self.breaker.success(ticket)
                    if row['tts_model']==TURBO_MODEL:
                        with self.lock:self.turbo_failures=0
                    self.notice(row,status='success',reason='confirmed_provider_complete')
                return result
            except Exception as exc:
                ticket=row.pop('_recovery_ticket',None)
                if row.get('provider_suppressed'):raise
                fast_reason = safe_error_code(exc)
                if fast_reason in FAST_SKIP_REASONS:
                    if ticket and fast_reason=='fast_skip_open_timeout':
                        self.breaker.failure(ticket,'transient',pre_input_connection=confirmed_pre_input_open_failure(row,exc),
                                             one_shot=row.get('persistent_turn') is False)
                    self.notice(row,status='dropped',reason=fast_reason,safe_error_code=fast_reason,
                                request_stage='connection',no_pcm=True,uncertain_billing=False)
                    raise  # This cue never reaches provider input and is never retried.
                diag=row.get('turbo_diagnostics',{})
                account_failure=fast_reason in {'invalid_credentials','authentication_error',
                    'entitlement_denied','permission_denied','quota_exhausted','budget_rejected','rate_limit'}
                if ((isinstance(exc,SynthesisCancelled) or job.cancel.is_set())
                        and not account_failure and not diag.get('persistent_error_stage')):
                    sent=bool(diag.get('input_send_attempts') or diag.get('input_send_attempt_s') is not None or diag.get('input_sent_s') is not None or
                              row.get('http_input_started'))
                    if sent:
                        if self.quarantine_matching_text:
                            quarantine_input(row)
                        row['uncertain_billing']=True
                    if row.get('recovery_cancel_reason')=='head_of_line_no_pcm':
                        # One bounded receive deadline failure, never a retry.
                        # Count it once so repeated stalls cannot evade the
                        # existing global transient-failure protection.
                        if ticket:self.breaker.failure(ticket,'transient')
                        self.notice(row,status='dropped',reason='head_of_line_no_pcm',
                            uncertain_billing=True,no_pcm=True,request_stage='receiving')
                        raise
                    # Cancellation of the sole HALF_OPEN request must not strand
                    # the global in-flight permit.
                    self.breaker.cancel_probe(ticket)
                    raise
                pcm=row.get('tts_first_pcm_s') is not None or diag.get('received_pcm_bytes',0)>0
                uncertain=bool(diag.get('input_send_attempts') or diag.get('input_send_attempt_s') is not None or diag.get('input_sent_s') is not None or
                    row.get('http_input_started'))
                if uncertain:
                    if self.quarantine_matching_text:
                        quarantine_input(row)
                    row['uncertain_billing']=True
                if row['tts_model'] == FLASH_MODEL and fast_reason == 'audio_limit':
                    self.breaker.cancel_probe(ticket)
                    self.notice(row, status='dropped', reason='audio_limit', safe_error_code='audio_limit',
                                request_stage='receiving', uncertain_billing=uncertain,
                                no_pcm=not pcm, partial_audio_not_replayed=pcm)
                    raise
                phase=('receiving' if diag.get('input_sent_s') is not None else
                       'input_send' if diag.get('connection_complete_s') is not None else 'connection_or_reservation')
                row.update(tts_safe_error_code=fast_reason,tts_request_stage=phase)
                if row.get('persistent_turn') and fast_reason in UNSAFE_BOUNDARIES and uncertain:
                    # A bad turn boundary disables reuse for this voice. It
                    # also ends the narrow exception for a one-shot-only outage.
                    if ticket in RECOVERY_TICKETS or ticket==WARM_PERSISTENT:
                        self.breaker.failure(ticket,'transient')
                    self.notice(row,status='dropped',reason=fast_reason,uncertain_billing=True)
                    raise
                pre_input_connection=confirmed_pre_input_open_failure(row,exc)
                category=self.provider_failure(row,exc,ticket,pre_input_connection=pre_input_connection,
                                               observed=bool(diag.get('persistent_error_stage')))
                if category is None:
                    raise
                message=UNKNOWN_PROVIDER_MESSAGE if fast_reason=='server_error' else MESSAGES.get(category)
                self.notice(row,status='failure',reason=category,request_stage=phase,
                            safe_error_code=safe_error_code(exc),
                            transport_stage=diag.get('failure_stage'),
                            transport_exception=diag.get('safe_exception_class'),
                            exception_stage=diag.get('exception_stage'),
                            cleanup_elapsed_s=diag.get('cleanup_elapsed_s'),
                            provider_error_code=diag.get('provider_error_code'),
                            provider_http_status=diag.get('provider_http_status'),
                            provider_response_shape=diag.get('provider_response_shape'),
                            timeout_s=row.get('recovery_timeout_s'),
                            connection_timeout_s=diag.get('connection_timeout_s'),
                            connection_phase=diag.get('connection_phase'),
                            tls_context_s=diag.get('tls_context_s'),
                            websocket_open_s=diag.get('websocket_open_s'),
                            connection_teardown_s=diag.get('connection_teardown_s'),
                            received_pcm_bytes=diag.get('received_pcm_bytes',0),
                            server_final_received=diag.get('server_final_received',False),
                            no_pcm=not pcm,retries=attempt-1,
                            uncertain_billing=uncertain,
                            actionable_message=message,partial_audio_not_replayed=pcm)
                if (not row.get('persistent_turn') and category=='transient' and not pcm and not uncertain
                        and attempt==1 and ticket not in RECOVERY_TICKETS
                        and self.clock()+.5<deadline and self.breaker.snapshot()['state']=='CLOSED'):
                    self.notice(row,status='reconnecting',reason='one_fresh_transport_retry',retries=1)
                    continue
                self.notice(row,status='dropped' if category=='transient' else 'manual_action_required',
                    reason=category,actionable_message=message)
                from live_e2e.turbo_ws import TurboError
                raise TurboError(category+'_cue_failed') from None
