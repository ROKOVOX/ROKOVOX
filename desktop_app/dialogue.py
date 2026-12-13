"""Dialogue admission, bounded TTS concurrency and ordered serial playback.

The provider/cache callback is injected; this module never contacts a service.
Important dialogue is ordered. Pending P0 defers new NPC playback and a ready
P0 can end an already playing NPC turn with a short fade.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

from live_e2e.audio import CueAudio, RATE
from live_e2e.character_group import is_main_character
from live_e2e.ocr import SubtitleState
from live_e2e.language import legacy_language
from live_e2e.turbo_connector import FAST_SKIP_REASONS
from live_e2e.turbo_ws import safe_error_code
from .paths import DATA
from .tts_diagnostics import cue_telemetry


class SynthesisCancelled(RuntimeError):
    pass


class StaleBeforeTTS(SynthesisCancelled):
    pass


class OfflineCacheMiss(SynthesisCancelled):
    pass


LIVE_MAX_AGE_S = 3.0
LIVE_MAX_WAITING = 8
LIVE_DEDUP_WINDOW_S = 2.0


@dataclass(frozen=True)
class DialoguePolicy:
    max_tts_requests: int = 2
    max_background_jobs: int = 2
    background_max_age_s: float = 3.0
    lag_threshold_s: float = 10.0
    priority_overrides: dict[str, str] = field(default_factory=dict)
    head_no_pcm_grace_s: float = 2.0

    def __post_init__(self):
        if (type(self.max_tts_requests) is not int or not 1 <= self.max_tts_requests <= 8
                or type(self.max_background_jobs) is not int or not 0 <= self.max_background_jobs <= 10
                or not 0 < self.background_max_age_s <= 60
                or not 0 < self.lag_threshold_s <= 300
                or not 0 < self.head_no_pcm_grace_s <= 10
                or any(p not in {'P0', 'P1', 'P2'} for p in self.priority_overrides.values())):
            raise ValueError('Invalid dialogue scheduler policy')

    @classmethod
    def load(cls, path: Path | None = None):
        path = path or DATA / 'dialogue-scheduler.json'
        return cls(**json.loads(path.read_text(encoding='utf-8'))) if path.exists() else cls()


def classify(character_id: str, registry, policy: DialoguePolicy) -> tuple[int, str, bool]:
    if is_main_character(registry, character_id):
        return 0, 'main_character', False
    character = registry.characters.get(character_id, {})
    tier = character.get('tier')
    override = policy.priority_overrides.get(character_id)
    if tier in {'main', 'important'} and override == 'P2':
        return 1, 'conflicting_background_override_preserve_important', True
    if override is not None:
        return int(override[1]), 'explicit_override', False
    if tier in {'main', 'important'}:
        return 1, 'registry.important', False
    if tier == 'minor':
        return 2, 'registry.minor', False
    return 1, 'uncertain_preserve_as_important', True


@dataclass
class DialogueJob:
    row: dict
    priority: int
    sequence: int
    audio: CueAudio
    cancel: threading.Event = field(default_factory=threading.Event)
    state: str = 'QUEUED'
    generation_done: bool = False
    error: str | None = None
    samples: int = 0
    warned: bool = False
    started: bool = False
    inflight: bool = False
    fading_for_p0: bool = False

    @property
    def provisional(self) -> bool:
        return self.priority == 1 and self.row.get('focus_state') == 'PROVISIONAL'

    @property
    def npc(self) -> bool:
        return self.priority > 0 and (self.priority == 2 or self.provisional or bool(self.row.get('npc_profile')))


@dataclass(slots=True)
class RecentAdmission:
    speaker: str
    appearance: int | None
    key: str
    text: str
    bounds: tuple | None
    seen: float


TERMINAL = {'PLAYED', 'SKIPPED', 'ERROR', 'STOPPED'}
NPC_TAIL_BUDGET_S = 1.2
NPC_FADE_FRAMES = RATE // 100


class DialogueScheduler:
    """One session, N synthesis workers and one audio lane.

    `synthesize(job, deliver_pcm)` streams PCM16 bytes into the private cue.
    Ordinary important cues retain their playback order. A stalled
    zero-PCM Turbo head can be explicitly abandoned with billing quarantine.
    Background cannot occupy all synthesis workers.
    """

    def __init__(self, registry, engine, synthesize: Callable, emit: Callable,
                 policy: DialoguePolicy | None = None, clock: Callable = time.perf_counter,
                 stop: threading.Event | None = None, abandon_synthesis: Callable | None = None,
                 *, live=False, on_playback=None):
        self.registry, self.engine, self.synthesize, self.emit = registry, engine, synthesize, emit
        self.language = getattr(registry, "language", None) or legacy_language()
        self.policy = policy or DialoguePolicy()
        self.clock = clock
        self.stop = stop or threading.Event()
        self.abandon_synthesis=abandon_synthesis
        self.live = live
        self.on_playback = on_playback
        self.recent_admissions = deque(maxlen=24)
        self.max_waiting = 0
        self.max_waiting_age = 0.
        self.condition = threading.Condition(threading.RLock())
        self.jobs: list[DialogueJob] = []
        self._sequence=0
        self._archived=Counter()
        self.current: DialogueJob | None = None
        self.workers: list[threading.Thread] = []
        self.dispatcher = None
        self.accepting = True
        self.closed = False
        self.running = 0
        self.max_running = 0
        self.max_background = 0
        self.max_lag = None
        self.skips = Counter()

    def _event(self, action, job=None, **fields):
        if not self.closed:
            reason = fields.get('reason') or fields.get('fast_skip_reason')
            private_skip = reason in ('stale_before_playback', 'fast_skip_open_timeout')
            if job and reason == 'fast_skip_open_timeout':
                transport = job.row.get('turbo_diagnostics', {})
                fields['open_elapsed_s'] = fields.get('open_elapsed_s', transport.get(
                    'open_elapsed_s', transport.get('websocket_open_s')))
                fields['connection_phase'] = self._connection_phase(transport)
            if job and not private_skip and action in ('playback_finished','skipped','synthesis_finished'):
                fields['diagnostics']={k:job.row.get(k) for k in ('frame_received_s','committed_s','tts_request_start_s','tts_first_pcm_s','audio_playback_start_s','audio_playback_end_s','local_tempo','tempo_prediction_s','tempo_prediction_evidence','tempo_native_rushed','tempo_backlog_s','tempo_warning','tempo_failure','cache_hit','voice_id','tts_model')}
                fields['diagnostics'].update(cue_telemetry(job.row))
            if job:
                fields.update(number=job.row['number'], priority=f'P{job.priority}')
                if not private_skip:
                    fields['speaker'] = job.row['speaker']
            self.emit('scheduler', action=action, **fields)

    def start(self):
        with self.condition:
            if self.closed or self.workers:
                raise RuntimeError('Dialogue scheduler already started or closed')
            self.workers = [threading.Thread(target=self._worker, daemon=True, name=f'dialogue-tts-{n}')
                            for n in range(self.policy.max_tts_requests)]
            self.dispatcher = threading.Thread(target=self._dispatch, daemon=True, name='dialogue-playback')
            for worker in self.workers:
                worker.start()
            self.dispatcher.start()

    def submit(self, row: dict) -> DialogueJob:
        with self.condition:
            if not self.accepting or self.closed:
                raise RuntimeError('Dialogue scheduler no longer accepts events')
            priority, source, uncertain = classify(row['speaker'], self.registry, self.policy)
            row.update(priority=f'P{priority}', priority_source=source, classification_uncertain=uncertain,
                       scheduler_submitted_s=self.clock(), scheduler_status='QUEUED')
            for key in ('tts_worker_start_s', 'tts_request_start_s', 'tts_first_pcm_s', 'tts_complete_s',
                        'audio_available_s', 'audio_ready_s', 'audio_playback_start_s', 'audio_playback_end_s',
                        'total_lag_s', 'playback_queue_wait_s', 'generation_latency_s'):
                row.setdefault(key, None)
            job = DialogueJob(row, priority, self._sequence, CueAudio(row['number']))
            self._sequence+=1
            # Finished history is diagnostic only: never prune active work.
            finished=[j for j in self.jobs if j.state in TERMINAL and j.generation_done and not j.inflight]
            for old in finished[:-128]:
                self._archived['jobs']+=1
                self._archived['played']+=old.state=='PLAYED'
                self._archived['errors']+=old.state=='ERROR'
                self._archived['lag_threshold_exceeded']+=old.warned
                self._archived['classification_uncertain']+=old.row['classification_uncertain']
                self.jobs.remove(old)
            self.jobs.append(job)
            if not self.live:
                self._event('admitted', job, classification_source=source)
            if uncertain:
                self._event('classification_uncertain', job, treatment='preserve_as_P1')
            ended = row.pop('confirmed_ends', ())
            replaced = row.pop('same_lane_replaces', ())
            if not self.accepting or self.stop.is_set():
                self._skip(job, 'session_stop')
            elif not row.get('voice_id'):
                self._skip(job, 'no_voice_assigned')
            elif self.live and self._stale(job, self.clock()):
                self._skip(job, 'stale_before_tts')
            elif self.live and self._duplicate(job, ended, replaced):
                self._skip(job, 'duplicate_scheduler_guard')
            elif job.provisional and sum(
                j.provisional and (j.state not in TERMINAL or j.inflight) for j in self.jobs
            ) > 2:
                self._skip(job, 'provisional_queue_full')
            elif priority < 2:
                foreground = next((j for j in self.jobs if j.priority == 0 and j.state not in TERMINAL), None)
                current = self.current
                if priority == 0 and current and current.npc:
                    if self.engine.unqueue_if_unplayed('dialogue', current.audio):
                        current.state = 'READY' if current.generation_done else 'SYNTHESIZING'
                        current.row['scheduler_status'] = current.state
                        self.current = None
                for background in self.jobs:
                    if background.priority == 2 and background.state not in TERMINAL:
                        if foreground and background is self.current:
                            continue
                        self._skip(background, 'foreground_arrived')
            elif self.policy.max_tts_requests == 1:
                self._skip(job, 'background_disabled_with_single_tts_slot')
            elif any(j.priority < 2 and j.state not in TERMINAL for j in self.jobs):
                self._skip(job, 'foreground_pending')
            else:
                background = [j for j in self.jobs if j.priority == 2 and j.state not in TERMINAL]
                if len(background) > self.policy.max_background_jobs:
                    self._skip(job, 'background_queue_full')
            self.max_background = max(self.max_background,
                                      sum(j.priority == 2 and j.state not in TERMINAL for j in self.jobs))
            if self.live and job.state not in TERMINAL:
                self._bound_live_queue()
                if job.state not in TERMINAL:
                    self._event('admitted', job, classification_source=source)
                    self.recent_admissions.append(RecentAdmission(
                        SubtitleState._speaker_identity(row['speaker']), row.get('appearance_id'),
                        self.language.text_key(row['ocr_text']), row['ocr_text'], row.get('subtitle_bounds'),
                        row['frame_received_s']))
            self.condition.notify_all()
            return job

    def _duplicate(self, job, ended, replaced=()):
        row = job.row
        appearance = row.get('appearance_id')
        identity = SubtitleState._speaker_identity(row['speaker'])
        raw, bounds = row['ocr_text'], row.get('subtitle_bounds')
        key, seen = self.language.text_key(raw), row['frame_received_s']
        for old in reversed(self.recent_admissions):
            replaces_old = old.appearance in replaced
            if identity != old.speaker or (old.appearance in ended and not replaces_old):
                continue
            if appearance is not None and appearance == old.appearance:
                return True
            if seen < old.seen or not key:
                continue
            exact = key == old.key and SubtitleState._same_prefix_geometry(old.bounds, bounds)
            retained = old.appearance is not None and SubtitleState.named_lane(identity, bounds)
            if (exact and (retained or seen-old.seen <= LIVE_DEDUP_WINDOW_S)
                    or (replaces_old or seen-old.seen <= LIVE_DEDUP_WINDOW_S) and SubtitleState.same_prefixed_variant(
                        old.key, key, old.text, raw, old.bounds, bounds, language=self.language)):
                old.seen = seen
                if replaces_old:
                    old.appearance = appearance
                return True
        return False

    @staticmethod
    def _stale(job, now):
        return now - job.row['frame_received_s'] >= LIVE_MAX_AGE_S

    def _expire_live_queue(self, now):
        for job in self.jobs:
            if job.state in TERMINAL or job.started or not self._stale(job, now):
                continue
            if job is self.current and not self.engine.unqueue_if_unplayed('dialogue', job.audio):
                continue
            self._skip(job, 'stale_before_tts' if job.state == 'QUEUED' else 'stale_before_playback')

    def _bound_live_queue(self):
        now = self.clock()
        self._expire_live_queue(now)
        waiting = [j for j in self.jobs if j.state not in TERMINAL and j is not self.current]
        if len(waiting) > LIVE_MAX_WAITING:
            oldest = min(waiting, key=lambda j: (-j.priority, j.sequence))
            self._skip(oldest, 'dropped_backlog')
        remaining = [j for j in waiting if j.state not in TERMINAL]
        self.max_waiting = max(self.max_waiting, len(remaining))
        if remaining:
            self.max_waiting_age = max(self.max_waiting_age,
                                       now-min(j.row['frame_received_s'] for j in remaining))

    @staticmethod
    def _connection_phase(transport):
        phase = transport.get('connection_phase')
        if phase in ('tls_context', 'websocket_open', 'connected'):
            return phase
        if transport.get('persistent_reused') is True:
            return 'connected'
        return None

    def _stale_playback_context(self, job):
        row = job.row
        transport = row.get('turbo_diagnostics', {})
        ready = row.get('audio_available_s')
        has_pcm = (ready is not None or row.get('tts_first_pcm_s') is not None
                   or transport.get('first_pcm_observed') is True
                   or transport.get('network_first_pcm_s') is not None)
        if ready is not None:
            phase = 'pcm_ready'
        elif has_pcm:
            phase = 'preparing_audio'
        elif any(transport.get(key) is not None for key in ('input_sent_s', 'session_input_sent_s')):
            phase = 'awaiting_pcm'
        elif row.get('tts_request_start_s') is not None:
            phase = 'input_started'
        else:
            phase = 'before_input'
        owner = self.current if self.current is not job else None
        waiting_p0 = next((candidate.row['number'] for candidate in self.jobs
                           if candidate is not job and candidate is not owner
                           and candidate.priority == 0 and candidate.state not in TERMINAL
                           and not candidate.started), None)
        return dict(first_pcm_ready_s=ready, no_pcm=not has_pcm, tts_phase=phase,
                    connection_phase=self._connection_phase(transport),
                    frame_received_s=row['frame_received_s'], committed_s=row.get('committed_s'),
                    tts_request_start_s=row.get('tts_request_start_s'), tts_first_pcm_s=row.get('tts_first_pcm_s'),
                    audio_owner_number=owner.row['number'] if owner else None,
                    audio_owner_priority=f'P{owner.priority}' if owner else None,
                    waiting_p0_number=waiting_p0)

    def _skip(self, job, reason):
        if job.state in TERMINAL:
            return
        context = self._stale_playback_context(job) if reason == 'stale_before_playback' else None
        job.cancel.set()
        snapshot = self.engine.snapshot(job.audio)
        self._record_output(job, snapshot)
        self.engine.discard('dialogue', job.audio)
        job.state = 'STOPPED' if reason == 'session_stop' else 'SKIPPED'
        job.row.update(status=job.state, scheduler_status=job.state, skip_reason=reason,
                       skipped_at_s=self.clock(), played_samples=snapshot['played_samples'],
                       partially_played=snapshot['played_samples'] > 0)
        if self.current is job:
            self.current = None
        self.skips[reason] += 1
        if context is not None:
            context['cue_age_s'] = job.row['skipped_at_s'] - job.row['frame_received_s']
        self._event('skipped', job, reason=reason, important=job.priority < 2,
                    played_samples=snapshot['played_samples'], partially_played=snapshot['played_samples'] > 0,
                    **({'diagnostics': context} if context is not None else {}))

    def _next_work(self):
        important = [j for j in self.jobs if j.priority < 2 and j.state not in TERMINAL]
        provisional_slot = self.running < max(1, self.policy.max_tts_requests - 1)
        queued = [j for j in important if j.state == 'QUEUED' and (not j.provisional or provisional_slot)]
        if queued:
            # Unblock the oldest dialogue first, then give P0 synthesis lookahead.
            head = important[0]
            if head.state == 'QUEUED' and not head.provisional:
                return head
            return min(queued, key=lambda j: (j.priority, j.sequence))
        if important:
            return None
        running_background = sum(j.priority == 2 and j.inflight for j in self.jobs)
        if running_background >= self.policy.max_tts_requests - 1:
            return None
        return next((j for j in self.jobs if j.priority == 2 and j.state == 'QUEUED'), None)

    def _worker(self):
        while True:
            with self.condition:
                job = self._next_work()
                if job is None:
                    if self.closed or (not self.accepting and all(j.state in TERMINAL for j in self.jobs)):
                        return
                    self.condition.wait(.02)
                    continue
                if self.stop.is_set():
                    self._skip(job, 'session_stop')
                    continue
                if self.live and self._stale(job, self.clock()):
                    self._skip(job, 'stale_before_tts')
                    continue
                job.state = 'SYNTHESIZING'
                job.inflight = True
                job.row.update(scheduler_status=job.state, tts_worker_start_s=self.clock())
                job.row['tts_queue_wait_s'] = max(0, self.clock()-job.row['scheduler_submitted_s'])
                self.running += 1
                self.max_running = max(self.max_running, self.running)
                self._event('synthesis_started', job, active=self.running)
            try:
                self.synthesize(job, lambda pcm: self._deliver(job, pcm))
            except Exception as exc:
                with self.condition:
                    if job.state not in TERMINAL and not job.fading_for_p0:
                        reason = safe_error_code(exc)
                        if isinstance(exc, StaleBeforeTTS):
                            self._skip(job, 'stale_before_tts')
                        elif isinstance(exc, OfflineCacheMiss):
                            self._skip(job, str(exc))
                        elif reason in FAST_SKIP_REASONS:
                            self._skip(job, reason)
                            job.row['status'] = 'FAST_SKIP'
                        else:
                            job.error = f'{type(exc).__name__}: {exc}'
                            self._event('tts_error', job, message=job.error)
                            self.emit('error', number=job.row['number'], speaker=job.row['speaker'],
                                      message=f"{job.row['speaker']}: {job.error}")
            finally:
                with self.condition:
                    self.running -= 1
                    job.inflight = False
                    job.generation_done = True
                    job.row['tts_complete_s'] = self.clock()
                    if job.row.get('status') == 'FAST_SKIP':
                        diag = job.row['turbo_diagnostics']
                        job.row['logical_release_s'] = job.row['tts_complete_s']
                        self._event('fast_skip', job, fast_skip_reason=job.row['skip_reason'],
                                    open_elapsed_s=diag['open_elapsed_s'],
                                    pending_cleanup_count=diag['pending_cleanup_count'],
                                    logical_release_s=job.row['logical_release_s'],
                                    tts_queue_wait_s=job.row['tts_queue_wait_s'])
                    job.row['audio_ready_s'] = self.clock() if not job.error and not job.cancel.is_set() else None
                    job.row['synthesis_stage_s'] = self.clock()-job.row['tts_worker_start_s']
                    request_start = job.row.get('tts_request_start_s')
                    job.row['generation_latency_s'] = (self.clock()-request_start if request_start is not None else None)
                    job.row['speech_duration_s'] = job.samples / RATE
                    self.engine.finish(job.audio)
                    if job.state not in TERMINAL and self.current is not job:
                        job.state = 'READY'
                        job.row['scheduler_status'] = job.state
                    self._event('synthesis_finished', job, cancelled=job.cancel.is_set(), error=job.error)
                    self.condition.notify_all()

    def _deliver(self, job, pcm: bytes):
        with self.condition:
            if job.cancel.is_set() or self.stop.is_set() or self.closed:
                raise SynthesisCancelled('Dialogue cancelled')
            if len(pcm) % 2:
                raise ValueError('Incomplete PCM sample')
            if not pcm:
                return
            if not job.samples:
                job.row['audio_available_s'] = self.clock()
            job.samples += len(pcm)//2
            self.engine.append('dialogue', job.audio, np.frombuffer(pcm, dtype='<i2').astype(np.float32)/32768)
            self.condition.notify_all()

    def _record_output(self, job, snapshot):
        start = snapshot['first_output_s']
        if start is not None and not job.started:
            job.started = True
            row = job.row
            row['audio_playback_start_s'] = start
            if self.on_playback is not None:
                self.on_playback(job)
            row['total_lag_s'] = max(0, start-row['frame_received_s'])
            row['playback_queue_wait_s'] = max(0, start-row['audio_available_s'])
            row['queue_wait_s'] = row.get('tts_queue_wait_s', 0) + row['playback_queue_wait_s']
            self.max_lag = max(self.max_lag or 0, row['total_lag_s'])
            if row['total_lag_s'] > self.policy.lag_threshold_s and not job.warned:
                job.warned = True
                self._event('lag_threshold_exceeded', job, actual_start_lag_s=row['total_lag_s'],
                            policy='preserve_important_drop_background_only')
            self._event('playback_started', job, total_lag_s=row['total_lag_s'],
                        playback_start_s=start, tts_queue_wait_s=row.get('tts_queue_wait_s', 0),
                        playback_queue_wait_s=row['playback_queue_wait_s'])
            self.emit('audio', number=row['number'], speaker=row['speaker'], latency_s=row['total_lag_s'],
                      queue_s=row['queue_wait_s'], duration_s=row.get('speech_duration_s'))
        if snapshot['last_output_s'] is not None:
            job.row['audio_playback_end_s'] = snapshot['last_output_s']

    def tick(self):
        """Advance playback using DAC timestamps; also usable with a fake clock."""
        with self.condition:
            if self.stop.is_set():
                for job in self.jobs:
                    self._skip(job, 'session_stop')
                return
            now = self.clock()
            foreground = next((j for j in self.jobs if j.priority == 0 and j.state not in TERMINAL), None)
            if self.current:
                self._record_output(self.current, self.engine.snapshot(self.current.audio))
            if self.live:
                self._bound_live_queue()
                foreground = next((j for j in self.jobs if j.priority == 0 and j.state not in TERMINAL), None)
            for job in self.jobs:
                if job.state in TERMINAL:
                    continue
                if job.provisional and not job.started and now-job.row['frame_received_s'] >= self.policy.lag_threshold_s:
                    self._skip(job, 'provisional_expired')
                elif job.priority == 2 and not job.started and now-job.row['frame_received_s'] > self.policy.background_max_age_s:
                    self._skip(job, 'background_expired')
                elif not job.started and not job.warned and now-job.row['frame_received_s'] > self.policy.lag_threshold_s:
                    job.warned = True
                    self._event('lag_threshold_exceeded', job, pending_age_s=now-job.row['frame_received_s'],
                                policy='preserve_important_drop_background_only')
                    for background in self.jobs:
                        if background.priority == 2 and not (foreground and background is self.current):
                            self._skip(background, 'lag_catchup_background')
            finished_npc = False
            if self.current:
                job = self.current
                snapshot = self.engine.snapshot(job.audio)
                self._record_output(job, snapshot)
                if snapshot.get('expired_before_playback'):
                    self._skip(job, 'stale_before_playback')
                elif snapshot['playback_done'] and job.fading_for_p0:
                    self._skip(job, 'npc_handoff_to_p0')
                    finished_npc = True
                elif snapshot['playback_done']:
                    finished_npc = job.npc
                    job.state = 'ERROR' if job.error else 'PLAYED'
                    job.row.update(status=f'ERROR: {job.error}' if job.error else 'OK',
                                   scheduler_status=job.state, played_samples=snapshot['played_samples'])
                    self._event('playback_finished', job, error=job.error,
                                end_s=snapshot['last_output_s'], partial=bool(job.error))
                    if job.error:
                        job.row['skip_reason'] = 'tts_failed_partial'
                        job.row['partially_played'] = True
                        job.row['skipped_at_s'] = now
                        self.skips['tts_failed_partial'] += 1
                        self._event('skipped', job, reason='tts_failed_partial', important=job.priority < 2,
                                    played_samples=snapshot['played_samples'], partially_played=True)
                    self.current = None
                    self.condition.notify_all()
                elif job.npc and foreground and foreground.samples and not foreground.error and not job.fading_for_p0:
                    budget = max(0.0, NPC_TAIL_BUDGET_S - max(0.0, now - foreground.row['frame_received_s']))
                    queued_output = max(0.0, (snapshot['last_output_s'] or now) - now)
                    remaining = (job.samples - snapshot['played_samples']) / RATE + queued_output
                    if not job.generation_done or remaining > budget:
                        fade_queued = self.engine.fade_out(job.audio, NPC_FADE_FRAMES)
                        if fade_queued is not None:
                            job.fading_for_p0 = True
                            job.cancel.set()
                            if not fade_queued:
                                self._skip(job, 'npc_handoff_to_p0')
                                finished_npc = True
            if self.current is not None:
                return
            important = [j for j in self.jobs if j.priority < 2 and j.state not in TERMINAL]
            candidates = important or [j for j in self.jobs if j.priority == 2 and j.state not in TERMINAL]
            if foreground:
                candidates = [j for j in candidates if not j.npc]
            if not candidates:
                return
            job = foreground if finished_npc and foreground and foreground.samples and not foreground.error else candidates[0]
            # Only abandon an unplayed, zero-PCM paid Turbo head when the next
            # important job is already a complete P0. The callback quarantines
            # billing BEFORE cancellation/releasing later playback.
            diag=job.row.get('turbo_diagnostics',{})
            successor=candidates[1] if len(candidates)>1 else None
            blocked=(self.abandon_synthesis is not None and job.priority<2 and
                job.inflight and not job.started and not job.samples and
                job.row.get('tts_model')=='eleven_v4_turbo' and job.row.get('provider_called') and
                job.row.get('tts_first_pcm_s') is None and not diag.get('received_pcm_bytes',0) and
                not job.row.get('head_abandon_failed') and successor is not None and
                successor.priority==0 and successor.generation_done and successor.samples>0 and not successor.error)
            if blocked:
                since=job.row.setdefault('head_no_pcm_blocked_since_s',now)
                if now-since>=self.policy.head_no_pcm_grace_s:
                    try:self.abandon_synthesis(job.row)
                    except Exception:
                        job.row['head_abandon_failed']=True
                        self._event('head_abandon_failed',job)  # No arbitrary exception text.
                    else:
                        job.row['head_of_line_wait_s']=now-since
                        self._skip(job,'head_of_line_no_pcm')
                        self.condition.notify_all()
                    return
            else:job.row.pop('head_no_pcm_blocked_since_s',None)
            if job.generation_done and (job.error or not job.samples):
                job.error = job.error or 'Empty TTS audio'
                job.state = 'ERROR'
                self.engine.discard('dialogue', job.audio)
                job.row.update(status=f'ERROR: {job.error}', scheduler_status='ERROR', skip_reason='tts_failed',
                               skipped_at_s=now, played_samples=0, partially_played=False)
                self.skips['tts_failed'] += 1
                self._event('skipped', job, reason='tts_failed', important=job.priority < 2, message=job.error)
                self.condition.notify_all()
                return
            if job.samples:
                if self.live and self._stale(job, self.clock()):
                    self._skip(job, 'stale_before_playback')
                    return
                job.state = 'PLAYING'
                job.row['scheduler_status'] = job.state
                self.current = job
                if self.live:
                    job.audio.play_by_s = job.row['frame_received_s'] + LIVE_MAX_AGE_S
                self.engine.enqueue('dialogue', job.audio)

    def _dispatch(self):
        while True:
            with self.condition:
                if self.closed:
                    return
            self.tick()
            with self.condition:
                self.condition.wait(.01)

    def close(self, drain=True, timeout=None):
        with self.condition:
            self.accepting = False
            if not drain:
                for job in self.jobs:
                    self._skip(job, 'session_stop')
            self.condition.notify_all()
        deadline = time.perf_counter()+timeout if timeout is not None else None
        while True:
            self.tick()
            with self.condition:
                if all(j.state in TERMINAL for j in self.jobs):
                    break
                if deadline is not None and time.perf_counter() >= deadline:
                    for job in self.jobs:
                        self._skip(job, 'shutdown_timeout')
                    break
                self.condition.wait(.02)
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        for thread in [*self.workers, self.dispatcher]:
            if thread is not None:
                thread.join(timeout=12)
        alive = [thread.name for thread in self.workers if thread.is_alive()]
        if alive:
            self.emit('scheduler', action='worker_shutdown_timeout', threads=alive)

    def statistics(self):
        with self.condition:
            return {'jobs':len(self.jobs)+self._archived['jobs'], 'played':sum(j.state == 'PLAYED' for j in self.jobs)+self._archived['played'],
                    'errors':sum(j.state == 'ERROR' for j in self.jobs)+self._archived['errors'], 'skips':dict(self.skips),
                    'max_inflight_synthesis':self.max_running, 'max_background_jobs':self.max_background,
                    'max_actual_start_lag_s':self.max_lag,
                    'max_waiting_jobs':self.max_waiting, 'max_waiting_age_s':self.max_waiting_age,
                    'lag_threshold_exceeded':sum(j.warned for j in self.jobs)+self._archived['lag_threshold_exceeded'],
                    'classification_uncertain':sum(j.row['classification_uncertain'] for j in self.jobs)+self._archived['classification_uncertain']}
