"""Image-only WinRT OCR and subtitle state machine."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from functools import cached_property

from PIL import Image, ImageEnhance

from .registry import default_registry
from .language import LanguagePolicy, legacy_language
from .speaker_labels import is_npc_speaker
from .subtitle_gate import RejectedSubtitleObservation, SubtitleGate, SubtitleProfile, TextLine
from .winrt_ocr import WinRtBackend


class TemporaryOCRError(Exception):
    """Known transient WinRT failure, raised only at the backend boundary."""
    def __init__(self, hresult):
        self.hresult = hresult
        super().__init__('temporary_ocr_backend_error')


# OSError.winerror is a signed or unsigned HRESULT in PyWinRT. Do not
# classify generic RuntimeError/OSError, invalid arguments or E_FAIL as transient.
TRANSIENT_OCR_HRESULTS = frozenset((
    0x800700AA,  # HRESULT_FROM_WIN32(ERROR_BUSY)
    0x800704D5,  # HRESULT_FROM_WIN32(ERROR_RETRY)
    0x800705B4,  # HRESULT_FROM_WIN32(ERROR_TIMEOUT)
    0x8001010A,  # RPC_E_SERVERCALL_RETRYLATER
))


class OCRFrameFailureLimit(RuntimeError):
    def __init__(self):
        super().__init__('OCR: превышен предел 5 последовательных временных ошибок. Остановите и повторно запустите сессию.')


def simplify(text: str) -> str:
    return legacy_language().text_key(text)

_SPEECH_END = re.compile(r'[.!?…]["»”)]?$')
_OCR_FRAGMENT = re.compile(r'\S*[•*“‘„]\S*')
_SHORT_TAIL = re.compile(r'["„“«.,]?(\w{1,3})["”»)]?')
_BROKEN_DIGIT_TAIL = re.compile(r'\d[.,:!?]{2,}')
_BROKEN_NUMBER_RANGE = re.compile(r'(?<!\w)(\d+)\s*[-–—]\s*([^\d]{1,14}?)\s*(\d+)(?!\w)')


def identity(speaker_text: str) -> tuple[str | None, float, bool]:
    return default_registry().match(speaker_text)


@dataclass(frozen=True)
class Reading:
    speaker_text: str
    subtitle_text: str
    speaker: str | None
    speaker_confidence: float
    fuzzy_correction: bool
    bounds: tuple[float, float, float, float] | None = None
    last_body_row: TextLine | None = None
    language: LanguagePolicy | None = None
    raw_ocr_text: str | None = None

    @cached_property
    def text_key(self):
        return (self.language or legacy_language()).text_key(self.subtitle_text)


class _UnattributedBody(RejectedSubtitleObservation):
    """A visible body with no recognized header, usable only as negative evidence."""


class _UnverifiedLane(RejectedSubtitleObservation):
    """OCR saw a row; use its geometry only when deciding whether a lane cleared."""


class SubtitleOCR:
    def __init__(self, profile: SubtitleProfile | None = None, backend=None, *, registry=None):
        # The old screen_ocr.Reader initializes desktop capture even for
        # read_image. Its existing WinRT backend works directly on file frames.
        self.profile = profile or SubtitleProfile.load()
        # Resolve files once at reader construction; no polling per OCR row.
        registry = registry if registry is not None else default_registry()
        self.language = getattr(registry, "language", None) or legacy_language()
        self.backend = backend if backend is not None else WinRtBackend(language_tag=self.language.ocr_tag)
        self.gate = SubtitleGate(self.profile, registry.match, language=self.language,
                                 label_matcher=getattr(registry, 'match_label', None))
        self.last_diagnostics: list[dict] = []
        self.last_rejected_observations: list[RejectedSubtitleObservation] = []

    def close(self):
        close = getattr(self.backend, 'close', None)
        if close is not None:
            close()

    def _backend_read(self, image):
        try:
            return self.backend.run_ocr(image)
        except OSError as exc:
            code = getattr(exc, 'winerror', None)
            if type(code) is int and (code & 0xFFFFFFFF) in TRANSIENT_OCR_HRESULTS:
                raise TemporaryOCRError(code & 0xFFFFFFFF) from None
            raise

    def read_blocks(self, image: Image.Image) -> list[Reading]:
        result = self._backend_read(image)
        # Very brief one-word subtitles can yield only the name on the first
        # pass. Retry the same frame with contrast; never infer missing text.
        single = " ".join(w.text for w in result.lines[0].words) if len(result.lines) == 1 else ""
        if len(result.lines) == 1 and (":" not in single or not single.split(":", 1)[1].strip()):
            retry = self._backend_read(ImageEnhance.Contrast(image).enhance(2.0))
            if len(retry.lines) > len(result.lines):
                result = retry
        blocks = self.gate.extract(result, image.size)
        self.last_diagnostics = self.gate.diagnostics.copy()
        self.last_rejected_observations = self.gate.rejected_observations.copy()
        for item in self.last_diagnostics:
            if len(self.last_rejected_observations) >= 8:
                break
            if item['reason'] == 'unattributed_text' and item['bounds']:
                self.last_rejected_observations.append(_UnattributedBody(item['text'], item['bounds']))
            elif item['reason'] == 'subtitle_geometry_mismatch' and item['bounds']:
                self.last_rejected_observations.append(_UnverifiedLane('', item['bounds']))
        readings = []
        replacements = self.language.numeric_interjections
        for block in blocks:
            replacement = replacements.get(block.text)
            readings.append(Reading(block.speaker_text, replacement or block.text, block.speaker,
                                    block.confidence, block.corrected, block.box, block.last_body_row,
                                    self.language, block.text if replacement else None))
        return readings

    def read(self, image: Image.Image) -> Reading | None:
        """Compatibility for single-cue tools: never merge or discard a second voice."""
        blocks = self.read_blocks(image)
        if len(blocks) > 1:
            self.last_diagnostics.append({"reason": "multiple_blocks_require_read_blocks",
                                          "text": [b.subtitle_text for b in blocks], "bounds": None})
        return blocks[0] if len(blocks) == 1 else None


def read_subtitle_blocks(ocr, image: Image.Image) -> list[Reading]:
    """Use the frame API; retain compatibility with existing injected fake OCRs."""
    if hasattr(ocr, "read_blocks"):
        return ocr.read_blocks(image)
    reading = ocr.read(image)
    return [reading] if reading is not None else []


@dataclass
class StableCue:
    speaker: str
    speaker_text: str
    text: str
    confidence: float
    fuzzy_correction: bool
    ocr_first_seen_s: float
    stable_ready_s: float
    frame_seen_s: float
    bounds: tuple[float, float, float, float] | None = None
    appearance_id: int | None = None
    replaces: tuple[int, ...] = ()
    raw_ocr_text: str | None = None


class SubtitleState:
    _DROPOUT_S = .20
    _NAMED_CLEAR_S = .105
    _MAX_MISSING_FRAMES = 2
    _PREFIX_CHARS = 8

    def visible_speakers(self):
        """Read-only accepted current tracks, for observed subtitle end timing."""
        return {t.current['speaker'] for t in self._tracks if t.current and t.current['sent']}

    def __init__(self, stable_s: float = 0.09, min_frames: int = 2, *, language=None):
        self.language = language or legacy_language()
        self.stable_s = stable_s
        self.min_frames = min_frames
        self.current: dict | None = None
        self.sent: dict[tuple[str, str], float] = {}
        self.duplicate_count = 0
        self.uncertain_count = 0
        self.fuzzy_count = 0
        self.false_readings: list[dict] = []
        self._tracks: list[SubtitleState] = []
        self._recent_tracks: list[SubtitleState] = []
        self._last_seen_s = 0.0
        self._missing_frames = 0
        self._next_generic_track = 0
        self._next_appearance = 0
        self.confirmed_ends = deque(maxlen=32)
        self.track_events = []
        # Fixed-size, text-free counters; no per-frame event stream.
        self.continuity_counts = dict.fromkeys(('accepted_continuity',
            'rejected_label_continuity','expiry_frame_count','expiry_elapsed_time',
            'new_confirmed_appearance','recovered_appearance','suppressed_ocr_variant',
            'unattributed_body_continuity','npc_full_body_continuity','npc_lower_row_continuity',
            'duplicate_recent_prefix','duplicate_same_appearance'),0)

    def _track_event(self, track, action, reason):
        if len(self.track_events) < 24:
            self.track_events.append(dict(appearance_id=track._appearance_id, action=action, reason=reason))

    @staticmethod
    def _speaker_identity(speaker):
        if isinstance(speaker, str) and speaker.startswith('npc-generic:'):
            base, separator, ordinal = speaker.rpartition('@')
            if separator and ordinal.isascii() and ordinal.isdigit():
                return base
        return speaker

    @staticmethod
    def named_lane(speaker, bounds):
        return bool(speaker and bounds and not is_npc_speaker(speaker))

    def observe_many(self, readings: list[Reading], now_s: float, frame_s: float,
                     *, rejected_observations=()) -> list[StableCue]:
        """Stabilize each visible block independently, emitting in spatial order.

        Matching by speaker/text preserves a lower block when an upper block
        disappears. Missing OCR can retain a named lane for dedup. Those
        retained tracks are invisible to Focus.
        A confirmed end releases this appearance's sent keys, allowing repeats.
        """
        self.track_events.clear()
        available = self._tracks.copy()
        recent = []
        for track in self._recent_tracks:
            if track.named_lane(track._input_speaker, track.current['bounds']) or now_s-track._last_seen_s <= self._DROPOUT_S:
                recent.append(track)
            else:
                self.continuity_counts['expiry_elapsed_time'] += 1
                self._track_event(track, 'closed', 'missing_elapsed_time')
        tracks, cues, newly_emitted = [], [], []
        for reading in readings:
            if reading.language is not self.language:
                reading = replace(reading, language=self.language)
            identity = self._speaker_identity(reading.speaker)
            matches = [track for track in available if track.current is not None
                       and track._input_speaker == identity
                       and track._same_current(reading, adjacent=0 <= now_s-track._last_seen_s <= self._DROPOUT_S)]
            recovered = False
            if not matches or (self.named_lane(identity, reading.bounds)
                               and not any(track.current['sent'] for track in matches)):
                returning = [track for track in recent
                           if track._input_speaker == identity
                           and track._matches_returning(reading)]
                # A gap does not identify which of two similar visible blocks returned.
                if len(returning) == 1:
                    matches = returning
                    recovered = True
            if matches:
                def distance(track):
                    old = track.current.get("bounds")
                    return (sum(abs(a-b) for a,b in zip(old, reading.bounds))
                            if old is not None and reading.bounds is not None else 0)
                track = min(matches, key=distance)
                (recent if recovered else available).remove(track)
                if track.current['sent']:
                    self.continuity_counts['accepted_continuity'] += 1
                    variant = reading.text_key
                    if variant != track.current['text_key'] and variant != getattr(track, '_last_variant', None):
                        self.continuity_counts['suppressed_ocr_variant'] += 1
                        self.continuity_counts['duplicate_recent_prefix'] += 1
                        self._track_event(track, 'suppressed', 'duplicate_recent_prefix')
                    track._last_variant = variant
            else:
                track = SubtitleState(self.stable_s, self.min_frames, language=self.language)
                self._next_appearance += 1
                track._appearance_id = self._next_appearance
                # Sent text belongs to this visible appearance, not a global
                # ten-second mute of later legitimate identical dialogue.
                track._input_speaker = identity
                if isinstance(identity, str) and identity.startswith('npc-generic:'):
                    self._next_generic_track += 1
                    track._block_speaker = f'{identity}@{self._next_generic_track}'
            before = track.duplicate_count, track.uncertain_count, track.fuzzy_count, len(track.false_readings)
            if recovered:
                track.duplicate_count += 1
                self.continuity_counts['duplicate_same_appearance'] += 1
                self.continuity_counts['recovered_appearance'] += 1
                self._track_event(track, 'recovered', getattr(track, '_continuity_reason', 'short_dropout'))
            track._last_seen_s, track._missing_frames = now_s, 0
            track._clear_frames = 0
            track._clear_since = None
            track._last_trusted_s = now_s
            track._last_full_evidence_s = now_s
            track._continuity_reason = 'short_dropout'
            tracked_reading = (replace(reading, speaker=track._block_speaker)
                               if hasattr(track, '_block_speaker') else reading)
            cue = track.observe(tracked_reading, now_s, frame_s, matched=bool(matches))
            track._body_only_bounds = None
            if track.current and track.current['sent'] and reading.text_key == track.current['text_key']:
                track._trusted_bounds = reading.bounds
            self.duplicate_count += track.duplicate_count - before[0]
            self.uncertain_count += track.uncertain_count - before[1]
            self.fuzzy_count += track.fuzzy_count - before[2]
            self.false_readings.extend(track.false_readings[before[3]:])
            tracks.append(track)
            if cue is not None:
                cue.appearance_id = track._appearance_id
                cues.append(cue)
                newly_emitted.append(track)
                self.continuity_counts['new_confirmed_appearance'] += 1
                self._track_event(track, 'confirmed', 'stable_reading')
        pending = []
        # Negative observations never enter observe(), active tracks or Focus.
        # Negative evidence can only retain a previously emitted block.
        # Do not use an ambiguous match to bridge two independent blocks.
        unmatched = available+recent
        displaced = {id(track):new._appearance_id for track in unmatched if track.current for new in newly_emitted if
            (self._same_dialogue_lane(track.current['bounds'], new.current['bounds'])
             if self.named_lane(track._input_speaker, track.current['bounds'])
             else new._input_speaker == track._input_speaker and (
                 not is_npc_speaker(track._input_speaker)
                 or self._same_reappearance_position(track.current['bounds'], new.current['bounds'])))
            } if newly_emitted else {}
        eligible = [track for track in unmatched if track.current and track.current['sent']
                    and (id(track) not in displaced or self.named_lane(track._input_speaker, track.current['bounds']))
                    and 0 <= now_s-track._last_seen_s <= self._DROPOUT_S]
        supported = {}
        expired_evidence = set()
        for observation in rejected_observations[:8]:
            if not isinstance(observation,RejectedSubtitleObservation) or isinstance(observation, _UnverifiedLane):
                continue
            matches = []
            for track in eligible:
                counter = self._npc_multiline_evidence(track, observation)
                if counter is None and self._supports_rejected(track, observation, readings):
                    counter = ('unattributed_body_continuity' if isinstance(observation, _UnattributedBody)
                               else 'rejected_label_continuity')
                if counter:
                    matches.append((track, counter))
            if len(matches) == 1:
                track, counter = matches[0]
                reference = (track._last_full_evidence_s if counter == 'npc_lower_row_continuity'
                             else track._last_trusted_s)
                if counter == 'npc_full_body_continuity' or 0 <= now_s-reference <= 2.0:
                    if counter == 'npc_full_body_continuity':
                        track._last_full_evidence_s = now_s
                        supported[id(track)] = counter
                    else:
                        supported.setdefault(id(track), counter)
                    if counter == 'unattributed_body_continuity':
                        track._body_only_bounds = observation.box
                else:
                    expired_evidence.add(id(track))
        for track in available+recent:
            if id(track) in supported:
                track._last_seen_s, track._missing_frames = now_s, 0
                track._clear_frames = 0
                track._clear_since = None
                track._continuity_reason = supported[id(track)]
                self.continuity_counts[supported[id(track)]] += 1
                pending.append(track)
                continue
            if track.current and track.current['sent'] and self.named_lane(track._input_speaker, track.current['bounds']):
                if id(track) in displaced:
                    reason = 'same_lane_replacement'
                    replacement = next(cue for cue in cues if cue.appearance_id == displaced[id(track)])
                    replacement.replaces += (track._appearance_id,)
                else:
                    if self._lane_clear(track.current['bounds'], readings, rejected_observations):
                        if track._clear_since is None:
                            track._clear_since = now_s
                        track._clear_frames += 1
                    else:
                        track._clear_since, track._clear_frames = None, 0
                    if (track._clear_frames <= self._MAX_MISSING_FRAMES or track._clear_since is None
                            or now_s-track._clear_since < self._NAMED_CLEAR_S):
                        track._continuity_reason = 'named_lane_retained'
                        pending.append(track)
                        continue
                    reason = 'confirmed_lane_clear'
                self.confirmed_ends.append(track._appearance_id)
                self._track_event(track, 'closed', reason)
                continue
            if id(track) in expired_evidence:
                self.continuity_counts['expiry_elapsed_time'] += 1
                self._track_event(track, 'closed', 'partial_evidence_expired')
                continue
            track._missing_frames += 1
            if (track.current and track.current['sent']
                    and id(track) not in displaced
                    and track._missing_frames <= self._MAX_MISSING_FRAMES
                    and now_s-track._last_seen_s <= self._DROPOUT_S):
                track._clear_frames = (track._clear_frames + 1 if self._lane_clear(
                    track.current['bounds'], readings, rejected_observations) else 0)
                pending.append(track)
            elif track.current and track.current['sent']:
                if id(track) not in displaced and track._missing_frames > self._MAX_MISSING_FRAMES:
                    if track._clear_frames >= self._MAX_MISSING_FRAMES and self._lane_clear(
                            track.current['bounds'], readings, rejected_observations):
                        self.confirmed_ends.append(track._appearance_id)
                if track._missing_frames > self._MAX_MISSING_FRAMES:
                    self.continuity_counts['expiry_frame_count'] += 1
                if now_s-track._last_seen_s > self._DROPOUT_S:
                    self.continuity_counts['expiry_elapsed_time'] += 1
                reason = ('same_lane_replacement' if id(track) in displaced else
                          'missing_elapsed_time' if now_s-track._last_seen_s > self._DROPOUT_S else
                          'missing_frame_count')
                self._track_event(track, 'closed', reason)
        pending.sort(key=lambda track: track._last_seen_s, reverse=True)
        for track in pending[8:]:
            self._track_event(track, 'closed', 'track_capacity')
        self._recent_tracks = pending[:8]
        self._tracks = tracks
        return cues

    @staticmethod
    def _lane_clear(bounds, readings, rejected):
        if not bounds:
            return not readings and not rejected
        def overlaps(box):
            return box and min(bounds[3], box[3])-max(bounds[1], box[1]) > 0
        return (not any(overlaps(reading.bounds) for reading in readings)
                and not any(overlaps(observation.box) and (
                    not isinstance(observation,_UnverifiedLane)
                    or min(bounds[2],observation.box[2])-max(bounds[0],observation.box[0]) >= (bounds[2]-bounds[0])*.25)
                    for observation in rejected
                            if isinstance(observation, RejectedSubtitleObservation)))

    @staticmethod
    def _same_dialogue_lane(old, new):
        if not old or not new:
            return False
        height = min(old[3]-old[1], new[3]-new[1])
        width = min(old[2]-old[0], new[2]-new[0])
        return (height > 0 and width > 0 and abs(old[3]-new[3]) <= height*.35
                and min(old[2],new[2])-max(old[0],new[0]) >= width*.75)

    @classmethod
    def _npc_multiline_evidence(cls, track, observation):
        if not is_npc_speaker(track._input_speaker):
            return None
        tail = track.current.get('last_body_row')
        if tail is None:
            return None
        expected, lower = track.current['text_key'], track.language.text_key(tail.text)
        if len(expected) < 48 or len(lower) < 18 or len(lower.split()) < 4:
            return None
        body = track.language.text_key(observation.body)
        if isinstance(observation, _UnattributedBody):
            if body == lower and cls._same_rejected_position(tail.box, observation.box):
                return 'npc_lower_row_continuity'
            return None
        if (not body.endswith(' '+lower)
                or not cls._same_reappearance_position(track.current['bounds'], observation.box)
                or abs(len(expected)-len(body)) > 2):
            return None
        if body == expected:
            return 'npc_full_body_continuity'
        # A distinctive, unchanged lower line anchors a near-exact complete
        # multiline body even when WinRT cannot parse the name anymore.
        edits = sum(max(i2-i1, j2-j1) for op,i1,i2,j1,j2 in
                    SequenceMatcher(None, expected, body, autojunk=False).get_opcodes() if op != 'equal')
        if edits <= 2:
            return 'npc_full_body_continuity'
        return None

    @classmethod
    def _supports_rejected(cls, track, observation, readings):
        old, new = track.current['bounds'], observation.box
        if not old or not new:
            return False
        npc = is_npc_speaker(track._input_speaker)
        body, expected = track.language.text_key(observation.body), track.current['text_key']
        if isinstance(observation, _UnattributedBody):
            # WinRT can lose the header and split a body word at a glyph gap.
            if npc or len(expected) < 8 or body.replace(' ', '') != expected.replace(' ', ''):
                return False
            trusted = getattr(track, '_trusted_bounds', None) or old
            previous_body = getattr(track, '_body_only_bounds', None)
            return (cls._same_body_position(trusted, new) or cls._same_body_position(old, new)
                    or cls._same_rejected_position(previous_body, new)
                    or cls._stacked_body_reflow(trusted, new, readings, track._input_speaker))
        marked_tail = body != expected
        if marked_tail:
            # The incident's extra bullet and single digit came from the
            # rejected row. Retaining an existing track is its only effect.
            trimmed = re.sub(r'[•·]\s*\d["”»]?\s*$', '', observation.body)
            if npc or len(expected) < 8 or trimmed == observation.body or track.language.text_key(trimmed) != expected:
                return False
        if npc or observation.distorted_bounds or marked_tail:
            label = track.language.text_key(observation.label or '')
            known = track.language.text_key(track.current['speaker_text'])
            if not label or SequenceMatcher(None, label, known).ratio() < .62:
                return False
            return cls._same_reappearance_position(old, new)
        return cls._same_rejected_position(old, new)

    @staticmethod
    def _same_body_position(full, body):
        if not full or not body:
            return False
        height, width = full[3]-full[1], full[2]-full[0]
        return (height > 0 and width > 0
                and abs(full[1]-body[1]) <= height*.25 and abs(full[3]-body[3]) <= height*.25
                and abs(full[2]-body[2]) <= height*.25
                and full[0]-height*.25 <= body[0] <= full[0]+width*.5)

    @staticmethod
    def _stacked_body_reflow(old, body, readings, speaker):
        height, width = old[3]-old[1], old[2]-old[0]
        if (height <= 0 or width <= 0 or not height <= old[1]-body[1] <= 5*height
                or not .7*height <= body[3]-body[1] <= 1.3*height
                or not old[0] <= body[0] < body[2] <= old[2]+height*.25
                or body[2]-body[0] < width*.5):
            return False
        # A second accepted subtitle occupies the old lower lane and explains
        # why this exact, now unlabelled body moved to an upper lane.
        return any(r.speaker is not None and r.speaker != speaker and r.bounds
                   and body[3] <= r.bounds[1] <= old[1] < r.bounds[3]
                   and abs(r.bounds[3]-old[3]) <= height*.35
                   and min(old[2], r.bounds[2])-max(old[0], r.bounds[0]) >= width*.5
                   for r in readings)

    def _matches_returning(self, reading):
        old = self.current['bounds']
        trusted = getattr(self, '_trusted_bounds', None)
        body = getattr(self, '_body_only_bounds', None)
        return (((self._same_reappearance_position(old, reading.bounds)
                  or self._same_reappearance_position(trusted, reading.bounds)) and self._same_current(reading))
                or (self._same_body_position(reading.bounds, body)
                    and self.current['text_key'] == reading.text_key)
                or self._same_prefixed_variant(reading))

    @staticmethod
    def _same_reappearance_position(old, new):
        if not old or not new:
            return False
        height = min(old[3]-old[1], new[3]-new[1])
        width = max(old[2], new[2])-min(old[0], new[0])
        overlap = min(old[2], new[2])-max(old[0], new[0])
        # WinRT occasionally overestimates the top or adds a fragment at an edge.
        return (height > 0 and width > 0 and overlap >= width*.82
                and min(abs(old[0]-new[0]), abs(old[2]-new[2])) <= height*.5
                and abs(old[1]-new[1]) <= height*.5
                and abs(old[3]-new[3]) <= height*.25)

    @staticmethod
    def _same_rejected_position(old, new):
        if not old or not new:
            return False
        height = min(old[3]-old[1],new[3]-new[1])
        # A damaged name can widen the inline row by a partial glyph. Keep
        # original top/bottom and body-end edges tight, never chase drift.
        return (height > 0 and abs(old[1]-new[1]) <= height*.25
                and abs(old[3]-new[3]) <= height*.25
                and abs(old[0]-new[0]) <= height*.75
                and abs(old[2]-new[2]) <= height*.5)

    @staticmethod
    def same(a: str, b: str, *, language=None) -> bool:
        key = (language or legacy_language()).text_key
        return SubtitleState._same_keys(key(a), key(b))

    @staticmethod
    def _same_keys(x, y):
        return x == y or (min(len(x), len(y)) > 5 and SequenceMatcher(None, x, y).ratio() >= 0.85)

    @staticmethod
    def _single_word_ocr_edit(old, new, language):
        # An insertion of a word or a changed ending can be new dialogue.
        # Allow one lost/extra glyph or a lookalike inside one shared word.
        left, right = old.split(), new.split()
        if len(left) != len(right):
            return False
        changed = [(i, a, b) for i, (a, b) in enumerate(zip(left, right)) if a != b]
        if len(changed) != 1:
            return False
        word, a, b = changed[0]
        if word == len(left)-1 and word >= 3 and min(len(a),len(b)) >= 5:
            # A mostly unchanged sentence can end in an altered inflection,
            # or a word combining Cyrillic and Latin/Serbian OCR glyphs.
            ending = (min(len(a),len(b)) >= 6 and a[:-1] == b[:-1]
                      or min(len(a),len(b)) >= 7 and a[:-2] == b[:-2])
            script = language.mixed_edit_script
            mixed = script is not None and any(script.search(token) and not all(script.fullmatch(c) for c in token)
                                               for token in (a, b))
            if ending or (mixed and a[:2] == b[:2] and SequenceMatcher(None,a,b).ratio() >= .68):
                return True
        if min(len(a), len(b)) < 4 or abs(len(a)-len(b)) > 1:
            return False
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                if len(a) == len(b):
                    return ((x+y in language.lookalikes or y+x in language.lookalikes
                             or (word >= 2 and word < len(left)-1 and 0 < i < len(a)-1
                                 and min(len(old), len(new)) >= 24))
                            and a[i+1:] == b[i+1:])
                return a[i+1:] == b[i:] if len(a) > len(b) else a[i:] == b[i+1:]
        return True

    @staticmethod
    def _same_prefix_geometry(old, new):
        if not old or not new:
            return False
        height = min(old[3]-old[1], new[3]-new[1])
        span = max(old[2], new[2])-min(old[0], new[0])
        overlap = min(old[2], new[2])-max(old[0], new[0])
        return (height > 0 and span > 0 and overlap >= span*.75
                and min(abs(old[0]-new[0]), abs(old[2]-new[2])) <= height*.5
                and abs(old[1]-new[1]) <= height*.6 and abs(old[3]-new[3]) <= height*.3)

    @staticmethod
    def _only_marked_fragments_changed(old, new, old_raw, new_raw, language):
        markers = [{word for token in _OCR_FRAGMENT.findall(raw) for word in language.text_key(token).split()
                    if len(word) <= 3} for raw in (old_raw, new_raw)]
        if not any(markers):
            return False
        left, right = old.split(), new.split()
        return all(set(left[i1:i2]) <= markers[0] and set(right[j1:j2]) <= markers[1]
                   for op,i1,i2,j1,j2 in SequenceMatcher(None, left, right).get_opcodes() if op != 'equal')

    @staticmethod
    def _internal_glyph_context(raw, language):
        # Only the observed glyph forms after a comma. A letter on its own,
        # or a correctly punctuated letter elsewhere, can be actual dialogue.
        pattern = language.marked_internal_glyph
        marker = pattern.search(raw) if pattern else None
        if marker and not pattern.search(raw, marker.end(1)):
            left = language.text_key(raw[:marker.start(1)])
            right = language.text_key(raw[marker.end(1):])
            if left.count(' ') >= 2 and right.count(' ') >= 2:
                return left, right
        return None

    @classmethod
    def _same_marked_internal_insertion(cls, old, new, old_raw, new_raw, language):
        if old == new or abs(len(old) - len(new)) not in (0, 2):
            return False
        if len(old) > len(new):
            old, new, old_raw, new_raw = new, old, new_raw, old_raw
        context = cls._internal_glyph_context(new_raw, language)
        if context is None:
            return False
        if len(old) == len(new):
            return context == cls._internal_glyph_context(old_raw, language)
        return ' '.join(context) == old

    @staticmethod
    def _split_ocr_ending(clean, noisy, noisy_raw):
        body, _, word = clean.rpartition(' ')
        if len(body) < 16 or len(word) < 5 or not noisy.startswith(body+' '):
            return False
        last_token = noisy_raw.rsplit(None, 1)[-1]
        tail = noisy[len(body)+1:].replace(' ', '')
        return (tail != word and len(tail) >= 5 and tail[:2] == word[:2]
                and bool(re.search(r'[\[\]{}|]', last_token))
                and SequenceMatcher(None, word, tail).ratio() >= .68)

    @staticmethod
    def _same_number_range(clean, noisy_raw, language):
        # WinRT can put isolated glyphs between the dash and the second
        # endpoint. Both numbers and every word outside that span must match.
        for match in _BROKEN_NUMBER_RANGE.finditer(noisy_raw):
            fragments = language.text_key(match[2]).split()
            if not 1 <= len(fragments) <= 2 or any(len(word) != 1 for word in fragments):
                continue
            repaired = f'{noisy_raw[:match.start()]}{match[1]} {match[3]}{noisy_raw[match.end():]}'
            if language.text_key(repaired) == clean:
                return True
        return False

    @staticmethod
    def _same_split_word(old, new):
        if old.replace(' ','') != new.replace(' ',''):
            return False
        fewer, more = sorted((old.split(),new.split()), key=len)
        split_count = len(more)-len(fewer)+1
        if not 2 <= split_count <= 4:
            return False
        for i,(word,part) in enumerate(zip(fewer,more)):
            if word == part:
                continue
            parts = more[i:i+split_count]
            return (len(word) >= 4 and all(len(piece)<=2 for piece in parts)
                    and ''.join(parts)==word and fewer[i+1:]==more[i+split_count:])
        return False

    @classmethod
    def same_prefixed_variant(cls, old, new, old_raw, new_raw, old_bounds, new_bounds, *, language=None):
        if (len(old) < cls._PREFIX_CHARS or old[:cls._PREFIX_CHARS] != new[:cls._PREFIX_CHARS]
                or min(len(old), len(new)) < .8*max(len(old), len(new))
                or not cls._same_prefix_geometry(old_bounds, new_bounds)):
            return False
        language = language or legacy_language()
        if cls._same_short_tail_text(old, new, old_raw, new_raw, old_bounds, new_bounds, language):
            return True
        if cls._same_split_word(old,new):
            return True
        if cls._same_number_range(old,new_raw,language) or cls._same_number_range(new,old_raw,language):
            return True
        if cls._same_marked_internal_insertion(old, new, old_raw, new_raw, language):
            return True
        if not cls._same_keys(old, new):
            return False
        return (cls._single_word_ocr_edit(old, new, language)
                or cls._split_ocr_ending(old,new,new_raw) or cls._split_ocr_ending(new,old,old_raw)
                or (len(new) < len(old) and old.startswith(new) and not _SPEECH_END.search(new_raw))
                or cls._only_marked_fragments_changed(old, new, old_raw, new_raw, language))

    def _same_prefixed_variant(self, reading):
        current = self.current
        return self.same_prefixed_variant(current['text_key'], reading.text_key,
                                          current['text'], reading.subtitle_text,
                                          current['bounds'], reading.bounds, language=self.language)

    def _same_current(self, reading: Reading, *, adjacent=True) -> bool:
        current = self.current
        old_text, new_text = current['text_key'], reading.text_key
        if old_text == new_text:
            return True
        prefix = (len(old_text) >= self._PREFIX_CHARS and
                  old_text[:self._PREFIX_CHARS] == new_text[:self._PREFIX_CHARS])
        if current['sent'] and prefix:
            # Only this track's recent observations are eligible. The prefix
            # selects a comparison; it never confirms identity or continuity.
            if not adjacent:
                return False
            if self._same_prefixed_variant(reading):
                return True
        elif self._same_keys(old_text, new_text):
            return True
        # An already emitted block may gain/lose an incorrectly attached row.
        # Require unchanged leading words AND the same top/width with a clear
        # vertical change. Equal-height consecutive dialogue is unaffected.
        if not current['sent'] or not current['bounds'] or not reading.bounds:
            return False
        if self._same_short_tail(reading):
            return True
        old, new = current['bounds'], reading.bounds
        small, large, shorter, longer = ((new, old, new_text, old_text)
            if new[3]-new[1] < old[3]-old[1] else (old, new, old_text, new_text))
        height = small[3]-small[1]
        return (len(shorter.split()) >= 2 and longer.startswith(shorter+' ')
                and height > 0 and large[3]-small[3] >= height*.5
                and abs(old[1]-new[1]) <= height*.25
                and abs(old[0]-new[0]) <= height*.5
                and abs(old[2]-new[2]) <= height*.5)

    def _same_short_tail(self, reading: Reading) -> bool:
        current = self.current
        if not current['sent']:
            return False
        return self._same_short_tail_text(current['text_key'], reading.text_key,
                                          current['text'], reading.subtitle_text,
                                          current['bounds'], reading.bounds, self.language)

    @staticmethod
    def _same_short_tail_text(old_key, new_key, old_raw, new_raw, old, new, language):
        if not old or not new:
            return False
        height = min(old[3]-old[1], new[3]-new[1])
        clean, noisy = (old_key, new_raw) if len(new_key) >= len(old_key) else (new_key, old_raw)
        # A complete sentence may gain a tiny OCR tail at the same position.
        # Substantive extensions, different lanes and new labels remain eligible.
        parts = noisy.rsplit(None, 1)
        if len(parts) != 2:
            return False
        token = _SHORT_TAIL.fullmatch(parts[1])
        if not (_BROKEN_DIGIT_TAIL.fullmatch(parts[1])
                or token and (len(token[1]) == 1 or len(token[1]) == 3 and token[1].isupper())):
            return False
        return (height > 0
                and _SPEECH_END.search(parts[0].rstrip(" '„“«"))
                and language.text_key(parts[0]) == clean
                and abs(old[0]-new[0]) <= height*.5
                and abs(old[2]-new[2]) <= height*4
                and min(abs(old[1]-new[1]), abs(old[3]-new[3])) <= height*.25)

    def observe(self, reading: Reading | None, now_s: float, frame_s: float, *, matched=False) -> StableCue | None:
        if reading is None:
            self.current = None
            return None
        if reading.language is not self.language:
            reading = replace(reading, language=self.language)
        if reading.speaker is None:
            self.uncertain_count += 1
            self.false_readings.append({"time_s": round(now_s, 3), "speaker_ocr": reading.speaker_text,
                                        "text_ocr": reading.subtitle_text})
            self.current = None
            return None
        if (self.current is None or self.current["speaker"] != reading.speaker or
                (not matched and not self._same_current(reading))):
            self.current = {"speaker": reading.speaker, "speaker_text": reading.speaker_text,
                            "text": reading.subtitle_text, "text_key": reading.text_key, "first": now_s, "frame": frame_s,
                            "count": 1, "confidence": reading.speaker_confidence,
                            "corrected": reading.fuzzy_correction, "sent": False, "bounds": reading.bounds,
                            "last_body_row": reading.last_body_row, "raw_ocr_text": reading.raw_ocr_text}
            return None
        current = self.current
        if current['sent'] and not self._same_keys(current['text_key'], reading.text_key):
            # _same_current already proved a vertical prefix variant. Retain
            # the compact canonical block across repeated noisy frames; never
            # grow it back into a second paid submission after contraction.
            if len(reading.text_key) < len(current['text_key']):
                old_key = current['speaker'], current['text_key']
                current.update(text=reading.subtitle_text, text_key=reading.text_key,
                               bounds=reading.bounds, last_body_row=reading.last_body_row,
                               raw_ocr_text=reading.raw_ocr_text)
                self.sent[(current['speaker'], reading.text_key)] = self.sent.get(old_key, now_s)
            return None
        if current['sent']:
            # Keep the text that established this appearance. Successive near
            # matches must not drift away from it or grow a noisy suffix.
            return None
        current["bounds"] = reading.bounds
        current["count"] += 1
        if len(reading.text_key) >= len(current['text_key']):
            current["text"] = reading.subtitle_text
            current['text_key'] = reading.text_key
            current["last_body_row"] = reading.last_body_row
            current["raw_ocr_text"] = reading.raw_ocr_text
        current["confidence"] = max(current["confidence"], reading.speaker_confidence)
        current["corrected"] |= reading.fuzzy_correction
        if current["count"] < self.min_frames or now_s - current["first"] < self.stable_s:
            return None
        key = current["speaker"], current['text_key']
        if key in self.sent and now_s - self.sent[key] < 10:
            self.duplicate_count += 1
            current["sent"] = True
            return None
        current["sent"] = True
        self.sent[key] = now_s
        if current["corrected"]:
            self.fuzzy_count += 1
        return StableCue(current["speaker"], current["speaker_text"], current["text"],
                         current["confidence"], current["corrected"], current["first"],
                         now_s, current["frame"], current["bounds"], raw_ocr_text=current["raw_ocr_text"])
