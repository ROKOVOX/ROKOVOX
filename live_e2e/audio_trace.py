"""Opt-in PortAudio timing trace. Export only after the stream has stopped."""

from collections import deque
from threading import Lock


TRACE_LIMIT = 4096
SAMPLE_EVERY = 32
LOCK_ALERT_NS = 2_000_000
CALLBACK_FIELDS = (
    'start_ns', 'interval_ns', 'previous_budget_ns', 'budget_ns', 'execution_ns',
    'lock_wait_ns', 'dac_lead_ns', 'late_interval', 'over_budget', 'portaudio_underflow',
    'previous_output_cues', 'cues',
)
CUE_FIELDS = ('number', 'queued_samples', 'rendered_samples', 'starved_samples')
PRODUCER_FIELDS = ('lock_acquired_ns', 'cue_number', 'lock_wait_ns', 'lock_hold_ns',
                   'appended_samples', 'cue_queued_samples', 'channel_queued_samples')


class AudioTrace:
    def __init__(self):
        self.callbacks = deque(maxlen=TRACE_LIMIT)
        self.appends = deque(maxlen=TRACE_LIMIT)
        self.append_lock = Lock()
        self.previous_callback_ns = None
        self.previous_budget_ns = 0
        self.previous_output_cues = ()
        self.callback_count = self.append_count = 0
        self.saved_callbacks = self.saved_appends = 0
        self.late_intervals = self.over_budget = self.underflows = 0
        self.starved_callbacks = self.starved_samples = 0
        self.max_interval_ns = self.max_execution_ns = self.max_callback_wait_ns = 0
        self.max_append_wait_ns = self.max_append_hold_ns = 0

    def callback(self, start, acquired, end, budget, dac_lead, underflow, cues):
        interval = None if self.previous_callback_ns is None else start - self.previous_callback_ns
        previous_budget = self.previous_budget_ns
        late = interval is not None and interval > previous_budget + max(LOCK_ALERT_NS, previous_budget // 4)
        execution = end - start
        wait = acquired - start
        over_budget = execution > budget
        starved = sum(cue[3] for cue in cues)
        self.callback_count += 1
        self.late_intervals += late
        self.over_budget += over_budget
        self.underflows += underflow
        self.starved_callbacks += bool(starved)
        self.starved_samples += starved
        self.max_interval_ns = max(self.max_interval_ns, interval or 0)
        self.max_execution_ns = max(self.max_execution_ns, execution)
        self.max_callback_wait_ns = max(self.max_callback_wait_ns, wait)
        if (late or over_budget or underflow or starved or wait >= LOCK_ALERT_NS
                or self.callback_count % SAMPLE_EVERY == 1):
            self.saved_callbacks += 1
            self.callbacks.append((start, interval, previous_budget, budget, execution, wait, dac_lead,
                                   late, over_budget, underflow, self.previous_output_cues, cues))
        self.previous_callback_ns = start
        self.previous_budget_ns = budget
        self.previous_output_cues = tuple(cue[0] for cue in cues if cue[2])

    def producer(self, acquired, cue, wait, hold, appended, cue_depth, channel_depth):
        with self.append_lock:
            self.append_count += 1
            self.max_append_wait_ns = max(self.max_append_wait_ns, wait)
            self.max_append_hold_ns = max(self.max_append_hold_ns, hold)
            if max(wait, hold) >= LOCK_ALERT_NS or self.append_count % SAMPLE_EVERY == 1:
                self.saved_appends += 1
                self.appends.append((acquired, cue, wait, hold, appended, cue_depth, channel_depth))

    def report(self, origin):
        origin_ns = round(origin * 1_000_000_000) if origin is not None else None
        with self.append_lock:
            appends = list(self.appends)
            producer_summary = {
                'append_count': self.append_count,
                'expired_producer_records': self.saved_appends - len(appends),
                'max_append_wait_ns': self.max_append_wait_ns,
                'max_append_hold_ns': self.max_append_hold_ns,
                'appends': appends,
            }
        return {
            'schema_version': 1,
            'session_origin_ns': origin_ns,
            'sample_every': SAMPLE_EVERY,
            'lock_alert_ns': LOCK_ALERT_NS,
            'callback_fields': CALLBACK_FIELDS,
            'cue_fields': CUE_FIELDS,
            'producer_fields': PRODUCER_FIELDS,
            'callback_count': self.callback_count,
            'expired_callback_records': self.saved_callbacks - len(self.callbacks),
            'late_intervals': self.late_intervals,
            'over_budget': self.over_budget,
            'underflows': self.underflows,
            'starved_callbacks': self.starved_callbacks,
            'starved_samples': self.starved_samples,
            'max_interval_ns': self.max_interval_ns,
            'max_execution_ns': self.max_execution_ns,
            'max_callback_wait_ns': self.max_callback_wait_ns,
            'callbacks': list(self.callbacks),
            **producer_summary,
        }
