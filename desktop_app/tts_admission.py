"""Paid send boundary for live sessions and explicit readiness checks."""

import math
import re
import threading
from fractions import Fraction

from live_e2e.npc_voice_pool import NpcVoicePool
from live_e2e.prosody import FLASH_MODEL, TURBO_MODEL
from live_e2e.elevenlabs_account import CreditLimitError, MAX_TTS_REQUEST_CHARS

from .credit_settings import credit_limit
from .dialogue import SynthesisCancelled
from .voice_access import approved_character_routes


def flash_input_trace(before_body):
    """Run after connection setup, immediately before httpcore writes text."""
    def trace(event, _):
        if event in ('http11.send_request_body.started', 'http2.send_request_body.started'):
            before_body()
    return {'trace': trace}


class LiveTTS:
    def __init__(self, config, account, stop, data, registry):
        self.stop = stop
        self.model = config['model']
        self.tier = account['tier']
        remaining = account.get('remaining')
        if type(remaining) is not int:
            raise CreditLimitError('credit_balance_unavailable')
        if remaining <= 0:
            raise CreditLimitError('verified_credit_exhausted')
        if (account['overage_enabled'] or
                (self.tier, account['status']) not in {('creator','active'), ('free','active'), ('free','free')}
                or self.tier == 'free' and self.model != FLASH_MODEL):
            raise ValueError('Unsupported account/model policy')
        self.credit_limit = credit_limit(config)
        self.char_limit = config.get('max_new_chars_per_session') or 0
        self.credits_used = self.chars_used = 0
        self.lock = threading.Lock()
        rates = config.get('verified_turbo_voice_credit_rates', {}) if self.credit_limit else {}
        if (not isinstance(rates, dict) or any(
                not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',key)
                or type(value) not in (int,float) or not 1 <= value <= 100 for key,value in rates.items())):
            raise ValueError('invalid_verified_turbo_credit_rate')
        self.rates = {key: Fraction(str(value)) for key,value in rates.items()}
        self.flash_voices = config.get('verified_flash_fallback', {})
        self.approved_voices = set(approved_character_routes(registry).values())
        pool = NpcVoicePool.load(data/'npc-voice-pools.json')
        for profile in ('masculine','feminine'):
            self.approved_voices.update(voice['voice_id'] for voice in pool.approved(profile))

    def check_active(self, cancel):
        if self.stop.is_set() or cancel.is_set():
            raise SynthesisCancelled('cancelled_before_paid_submit')

    def validate(self, row, cancel):
        self.check_active(cancel)
        model, voice, text = row['tts_model'], row['voice_id'], row['tts_text']
        if self.tier == 'creator' and voice not in self.approved_voices:
            raise ValueError('runtime_voice_not_approved')
        if model != self.model and not (model == FLASH_MODEL and voice in self.flash_voices):
            raise ValueError('runtime_model_not_selected')
        if not isinstance(text,str) or not text.strip():
            raise ValueError('runtime_empty_text')
        if len(text) > MAX_TTS_REQUEST_CHARS:
            raise CreditLimitError('tts_request_too_long')

    def submit(self, row, cancel, send):
        # Crossing this gate starts a provider attempt. Stop and job cancellation
        # are checked here, after connection setup, before the transport call.
        # The lock covers admission/counters only, never the socket or HTTP.
        with self.lock:
            self.check_active(cancel)
            attempt = row.get('recovery_attempt', 1)
            if row.get('_submitted_attempt') == attempt or row.get('uncertain_billing'):
                raise SynthesisCancelled('duplicate_or_uncertain_submit')
            credits = chars = 0
            if self.char_limit or self.credit_limit:
                chars = len(row['tts_text'])
                if self.char_limit and self.chars_used + chars > self.char_limit:
                    raise CreditLimitError('session_character_cap')
                if self.credit_limit:
                    rate = (self.rates.get(row['voice_id'],1) if row['tts_model'] == TURBO_MODEL
                            else 1 if self.tier == 'free' else 10)
                    credits = math.ceil(chars*rate)
                    if self.credits_used + credits > self.credit_limit:
                        raise CreditLimitError('session_credit_limit')
            self.check_active(cancel)
            self.credits_used += credits
            if self.char_limit:
                self.chars_used += chars
            row['_submitted_attempt'] = attempt
        return send()
