"""Shared lead/NPC bridge to accepted TTD transport; module name kept for callers."""
import time
from contextlib import nullcontext
from types import SimpleNamespace

from live_e2e.prosody import ModelProsodyResult, DeliveryIntent, TURBO_MODEL
from live_e2e.turbo_ws import TurboTransport, TurboError
from live_e2e.turbo_connector import FastOpen, RealTurboConnector
from .dialogue import SynthesisCancelled


def synthesize(row, *, api_key, reserve, stop, cancel, deliver, origin, connector=None,
               emit_open_cleanup=None, proxy=None, persistent=None,
               submit_text=None):
    diag = row['turbo_diagnostics'] = {}
    if persistent is not None:
        if persistent.settings != row.get('voice_settings', {}):
            raise TurboError('unverified_voice_settings')
        connector = SimpleNamespace(connect=persistent.connect)
    opening = FastOpen(diag, emit_open_cleanup) if connector is None and emit_open_cleanup else None
    admission = persistent.prepare(diag, emit_open_cleanup) if persistent is not None else opening
    with admission if admission is not None else nullcontext():
        return _synthesize(row, api_key, reserve, stop, cancel, deliver, origin, connector,
                           opening, diag, proxy, persistent, submit_text)


def _synthesize(row, api_key, reserve, stop, cancel, deliver, origin, connector, opening,
                diag, proxy, persistent, submit_text):
    class Cancellation:
        def is_set(self):
            return stop.is_set() or cancel.is_set()
    cancellation=Cancellation()
    if cancellation.is_set():
        raise SynthesisCancelled('Turbo cancelled before connect')
    try:
        reserve()  # Check the live route before opening a connection.
    except SynthesisCancelled:
        raise
        # Exception messages may contain credentials or headers.
        row.update(budget_rejection_stage='before_ws_connect',
                   budget_rejection_category='local_budget_reservation_rejected')
        raise TurboError('budget_rejected') from None
    class ClaimOnce:
        claimed=False
        def claim(self,text):
            if self.claimed or text!=row['tts_text']:
                raise ValueError('Turbo input already reserved or changed')
            self.claimed=True
    def on_pcm(pcm):
        if cancellation.is_set():
            raise SynthesisCancelled('Turbo cancelled during streaming')
        if row.get('tts_first_pcm_s') is None:
            row['tts_first_pcm_s']=time.perf_counter()-origin
        deliver(pcm)
    prepared=ModelProsodyResult(TURBO_MODEL,DeliveryIntent.NEUTRAL,row['ocr_text'],
        row['tts_text'],0,row['prosody'])
    try:
        timeout=row.get('recovery_timeout_s',15)
        audio=TurboTransport(connector if connector is not None else RealTurboConnector(
                                diagnostics=diag,fast_open=opening,proxy=proxy),
                             timeout_s=timeout,connect_timeout_s=min(5,timeout),persistent=persistent is not None).synthesize(
            prepared,voice_id=row['voice_id'],api_key=api_key,budget=ClaimOnce(),
            voice_settings=row.get('voice_settings'), language_code=row.get('language_code'),
            cancel=cancellation,on_pcm=on_pcm if persistent is None else None,diagnostics=diag,
            submit_text=submit_text,
            experimental_tags=('rushed',) if row.get('tempo_native_rushed') else ())
        row['turbo_cleanup_status']=audio.cleanup_status
        if cancellation.is_set():
            raise SynthesisCancelled('Turbo cancelled before cache write')
        if persistent is not None:
            persistent.check_boundary()
            pcm = audio.pcm
            on_pcm(pcm)
            diag['playback_ready_pcm_s'] = row['tts_first_pcm_s']
            return pcm
        return audio.pcm
    finally:
        if persistent is not None and 'monotonic_origin' in diag:
            offset = diag['monotonic_origin'] - origin
            for source, target in (('input_sent_s','session_input_sent_s'),
                                   ('flush_sent_s','session_flush_sent_s'),
                                   ('first_pcm_s','network_first_pcm_s'),
                                   ('turn_final_s','session_turn_final_s')):
                if diag.get(source) is not None:
                    diag[target] = offset + diag[source]
        row['turbo_cleanup_status']=diag.get('cleanup_status')
