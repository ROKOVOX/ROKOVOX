"""Geometry-first, profile-driven subtitle extraction from WinRT word boxes.

Coordinates are relative to the cropped OCR image, never to the desktop.
This profile describes a test overlay, not the unannounced GTA VI UI.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Callable

from desktop_app.paths import DATA
from .language import legacy_language
from .speaker_labels import is_npc_speaker


# Full-row structures, not weapon nouns/CAPS/number blacklists. Compiled once;
# no OCR retry, clock, I/O or external classifier is involved.
_LABEL = r"[^\W\d_][\w'’-]*(?:\s+[^\W\d_][\w'’-]*){0,3}"
_STRUCTURAL_HUD = tuple((name, re.compile(pattern, re.IGNORECASE)) for name, pattern in (
    ('ammo_counter', r'\d{1,5}\s*[/|]\s*\d{1,5}'),
    ('item_counter', _LABEL + r'\s*[:=]?\s*\d{1,5}\s*[/|]\s*\d{1,5}'),
    ('item_quantity', _LABEL + r'\s+[x×]\s*\d{1,5}'),
))
_UI_SPACE = re.compile(r'\s+')
_UI_END = re.compile(r'[.!?…:;]+$')
_UI_BOUNDARY = re.compile(r'(?<=[!?;])\s*|(?<=\.)\s+|(?<=\.)(?=[^\W\d_])|\s*[|·]\s*')
_SPEECH_END = re.compile(r'[.!?…]["»”)]?$')
_DAMAGED_HEADER = re.compile(r"^(" + _LABEL + r")[.:…•]+\s*(\S.*)$")


def _without_language_markers(text: str, pattern) -> str:
    if pattern is None or '[' not in text:
        return text

    def separator(match):
        if match.start() == 0 or match.end() == len(text) or text[match.end()] in ',.!?:;…»”)]':
            return ''
        return ' '

    return pattern.sub(separator, text).strip()


@dataclass(frozen=True)
class SubtitleProfile:
    profile_id: str = "cyberleek_fixture_v1"
    zones: tuple = ((0.0, 0.0, 1.0, 1.0),)
    exclusion_zones: tuple = ()
    alignment: str = "center"
    alignment_tolerance: float = 0.12
    min_height_fraction: float = 0.06
    max_height_fraction: float = 0.4
    max_gap_em: float = 1.0
    min_height_ratio: float = 0.45
    max_height_ratio: float = 1.8
    max_body_lines: int = 2
    split_gap_em: float = 4.0
    # New labels require explicit profile validation, not just a name-shaped word.
    allow_new_speaker_labels: bool = False
    allow_unknown_label_fallback: bool = False
    system_patterns: tuple | None = None

    def __post_init__(self):
        if not isinstance(self.allow_new_speaker_labels, bool):
            raise ValueError('allow_new_speaker_labels must be boolean')
        if (type(self.allow_unknown_label_fallback) is not bool
                or self.allow_unknown_label_fallback and not self.allow_new_speaker_labels):
            raise ValueError('UNKNOWN fallback requires explicit speaker label opt-in')
        if self.alignment not in {"center", "left", "right"}:
            raise ValueError("Invalid subtitle alignment")
        for zone in (*self.zones, *self.exclusion_zones):
            if (len(zone) != 4 or not all(math.isfinite(v) for v in zone)
                    or not 0 <= zone[0] < zone[2] <= 1 or not 0 <= zone[1] < zone[3] <= 1):
                raise ValueError("Subtitle zones must be normalized left,top,right,bottom")
        if (not self.zones or not 0 < self.min_height_fraction < self.max_height_fraction <= 1
                or not 0 < self.alignment_tolerance < .5 or not 0 < self.max_gap_em <= 3
                or not 0 < self.min_height_ratio <= 1 <= self.max_height_ratio
                or not 1 <= self.max_body_lines <= 4 or self.split_gap_em <= 0):
            raise ValueError("Invalid subtitle geometry limits")
        for pattern in self.system_patterns or ():
            re.compile(pattern, re.IGNORECASE)

    @classmethod
    def load(cls, path: Path | None = None) -> "SubtitleProfile":
        path = path or DATA / "subtitle-profile.json"
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        allowed = {item.name for item in fields(cls)}
        if set(data) - allowed:
            raise ValueError(f"Unknown subtitle profile fields: {sorted(set(data) - allowed)}")
        return cls(**data)


@dataclass(frozen=True)
class TextLine:
    text: str
    box: tuple[float, float, float, float]

    @property
    def height(self):
        return self.box[3] - self.box[1]


@dataclass(frozen=True)
class SubtitleBlock:
    speaker_text: str
    text: str
    speaker: str
    confidence: float
    corrected: bool
    box: tuple[float, float, float, float]
    last_body_row: TextLine | None = None


@dataclass(frozen=True)
class RejectedSubtitleObservation:
    """Non-authorizing dedup evidence; deliberately has no speaker identity."""
    body: str
    box: tuple[float, float, float, float]
    label: str | None = None
    distorted_bounds: bool = False


@dataclass
class Candidate:
    header: TextLine
    speaker_text: str
    speaker: str | None
    confidence: float
    corrected: bool
    body: list[str] = field(default_factory=list)
    lines: list[TextLine] = field(default_factory=list)
    overflow: bool = False


class SubtitleGate:
    def __init__(self, profile: SubtitleProfile, matcher: Callable, *, label_matcher=None, language=None):
        self.profile = profile
        self.matcher = matcher
        self.label_matcher = label_matcher
        self.diagnostics: list[dict] = []
        self.normalizations: list[dict] = []
        self.rejected_observations: list[RejectedSubtitleObservation] = []
        self.language = language or legacy_language()
        self._system_patterns = self.language.system_patterns
        if self.language.accept_legacy_hud_patterns and profile.system_patterns is not None:
            self._system_patterns = tuple(re.compile(p, re.IGNORECASE) for p in profile.system_patterns)
        configured = self.language.hud_structures
        names = {name for name, _ in configured}
        self._hud_structures = configured + tuple(rule for rule in _STRUCTURAL_HUD if rule[0] not in names)
        self._ui_cache = {}
        self._anchor_cache = {}

    def reject(self, reason: str, text: str, box=None) -> None:
        self.diagnostics.append({"reason": reason, "text": text, "bounds": box})

    def _observe_damaged_row(self, line: TextLine, *, distorted_bounds=False) -> None:
        # Evidence for an emitted subtitle only. This does not repair the row
        # for Gate or admit any rejected UI, geometry or unknown speaker.
        if len(self.rejected_observations) >= 8:
            return
        match = _DAMAGED_HEADER.fullmatch(line.text)
        if match and not self._ui_rule(line.text) and not self._ui_rule(match[2]):
            self.rejected_observations.append(RejectedSubtitleObservation(
                match[2], line.box, match[1], distorted_bounds))

    def _lines(self, result, size) -> list[TextLine]:
        width, height = size
        lines = []
        for raw in result.lines:
            words = [word for word in raw.words if word.text.strip()]
            if not words:
                continue
            text = " ".join(word.text for word in words)
            try:
                if any(not all(math.isfinite(float(getattr(word, k))) for k in
                               ("left", "top", "width", "height"))
                       or word.width <= 0 or word.height <= 0 for word in words):
                    raise ValueError("Invalid word bounds")
                words.sort(key=lambda word: word.left)
                groups = [[]]
                for word in words:
                    if groups[-1]:
                        previous = groups[-1][-1]
                        if word.left - previous.left - previous.width > max(word.height, previous.height) * self.profile.split_gap_em:
                            groups.append([])
                    groups[-1].append(word)
                for group in groups:
                    box = (min(w.left for w in group), min(w.top for w in group),
                           max(w.left + w.width for w in group), max(w.top + w.height for w in group))
                    if not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height):
                        raise ValueError("Bounds outside image")
                    lines.append(TextLine(" ".join(w.text for w in group), box))
            except (AttributeError, TypeError, ValueError):
                # Without geometry, safe association with other lines is impossible.
                self.reject("missing_or_invalid_geometry", text)
                return []
        return sorted(lines, key=lambda line: (line.box[1], line.box[0]))

    def _ui_rule(self, text: str, *, mixed=True) -> str | None:
        key=(text,mixed)
        if key in self._ui_cache:return self._ui_cache[key]
        result=self._classify_ui(text,mixed=mixed)
        if len(self._ui_cache)<64:self._ui_cache[key]=result
        return result

    def _classify_ui(self, text: str, *, mixed=True) -> str | None:
        value=text.strip()
        if any(pattern.search(value) for pattern in self._system_patterns):
            return 'profile_system_pattern'
        value=_UI_END.sub('',_UI_SPACE.sub(' ',value))
        for name,pattern in self._hud_structures:
            if pattern.fullmatch(value):return name
        if mixed:
            for part in _UI_BOUNDARY.split(value)[1:]:
                rule=self._ui_rule(part,mixed=False)
                if rule:return 'mixed:'+rule
        return None

    def _role(self, text: str) -> bool:
        return self._ui_rule(text) is not None

    def _reject_ui(self, rule, box, *, mixed=False, ambiguous=False):
        reason=('ambiguous_ui_content' if ambiguous else 'non_dialogue_role' if rule=='profile_system_pattern'
                else 'mixed_dialogue_ui' if mixed or rule.startswith('mixed:') else 'ui_system_row_rejected')
        self.diagnostics.append(dict(reason=reason,text='[REDACTED]',bounds=box,
            ui_rule=rule.removeprefix('mixed:'),
            ui_context='ambiguous_ui_content' if ambiguous else 'mixed_dialogue_ui' if mixed or rule.startswith('mixed:') else 'ui_system_row_rejected',
            action='cue_suppressed' if ambiguous or rule.startswith('mixed:') else 'ui_row_excluded'))

    def _anchor(self, line: TextLine):
        if line.text in self._anchor_cache:return self._anchor_cache[line.text]
        result=self._resolve_anchor(line)
        if len(self._anchor_cache)<64:self._anchor_cache[line.text]=result
        return result

    def _resolve_anchor(self, line: TextLine):
        separator = self.language.label_separator
        if separator in line.text:
            name, text = line.text.split(separator, 1)
            if self.label_matcher is not None:
                name = name.strip()
                return (name, text.strip(), *self.label_matcher(name, self.profile.allow_new_speaker_labels))
            speaker, confidence, corrected = self.matcher(name.strip())
            if speaker is None and self.profile.allow_new_speaker_labels:
                from .speaker_labels import provisional_speaker
                speaker = provisional_speaker(name.strip(), language=self.language)
                if speaker is not None:
                    confidence, corrected = 1.0, False  # syntax evidence, NOT identity confidence
            return (name.strip(), text.strip(), speaker, confidence, corrected)
        speaker, confidence, corrected = self.matcher(line.text)
        if speaker:
            return line.text, "", speaker, confidence, corrected
        return None

    def _position(self, line: TextLine) -> float:
        left, _, right, _ = line.box
        return {"left": left, "right": right, "center": (left + right) / 2}[self.profile.alignment]

    def _physical_rows(self, lines: list[TextLine]) -> list[TextLine]:
        """Recover fragmented WinRT rows within one already validated zone.

        T1 word boxes have 2--10px gaps, 18/22px heights and up to 4px
        baseline differences. Bound gaps to .75em, baseline to .25em,
        top difference to .35em and overlap to 70% of the smaller height.
        Require compatibility with EVERY fragment, avoiding stair-step chains.
        No font/colour/identity is inferred from proximity.
        """
        rows: list[list[TextLine]] = []

        def compatible(left, right):
            em = max(left.height, right.height)
            overlap = min(left.box[3], right.box[3])-max(left.box[1], right.box[1])
            return (min(left.height, right.height)/em >= .6
                    and overlap >= .7*min(left.height, right.height)
                    and abs(left.box[3]-right.box[3]) <= .25*em
                    and abs(left.box[1]-right.box[1]) <= .35*em)

        for line in sorted(lines, key=lambda item: (item.box[0], item.box[1])):
            # A new labelled block (including an unknown name) is a hard boundary.
            anchor = self._anchor(line)
            new_label = anchor is not None and bool(anchor[0])
            candidates = []
            for row in rows:
                last = row[-1]
                gap = line.box[0]-last.box[2]
                if (not new_label and not self._role(line.text)
                        and not any(self._role(part.text) for part in row)
                        and 0 <= gap <= .75*max(line.height, last.height)
                        and all(compatible(part, line) for part in row)):
                    candidates.append(row)
            if len(candidates) == 1:
                candidates[0].append(line)
            else:
                rows.append([line])
        output = []
        for row in rows:
            text = self.language.separator_spacing.sub(
                self.language.label_separator, " ".join(part.text for part in row))
            box = (min(p.box[0] for p in row), min(p.box[1] for p in row),
                   max(p.box[2] for p in row), max(p.box[3] for p in row))
            output.append(TextLine(text, box))
            if len(row) > 1:
                self.normalizations.append({"reason": "same_physical_row", "text": text,
                                            "bounds": box, "fragments": [p.text for p in row]})
        return sorted(output, key=lambda item: (item.box[1], item.box[0]))

    def extract(self, result, size) -> list[SubtitleBlock]:
        self.diagnostics = []
        self.normalizations = []
        self.rejected_observations = []
        self._ui_cache.clear()
        self._anchor_cache.clear()
        try:
            return self._extract(result,size)
        finally:
            self._ui_cache.clear()
            self._anchor_cache.clear()

    def _extract(self, result, size) -> list[SubtitleBlock]:
        lines = self._lines(result, size)
        width, height = size
        grouped = [[] for _ in self.profile.zones]
        for line in lines:
            box = line.box
            intersect = lambda z: box[0] < z[2]*width and box[2] > z[0]*width and box[1] < z[3]*height and box[3] > z[1]*height
            zones = [i for i,z in enumerate(self.profile.zones)
                     if z[0]*width <= box[0] and box[2] <= z[2]*width
                     and z[1]*height <= box[1] and box[3] <= z[3]*height]
            if any(intersect(z) for z in self.profile.exclusion_zones) or len(zones) != 1:
                self.reject("outside_subtitle_zone", line.text, box)
                continue
            grouped[zones[0]].append(line)
        output = []
        for zone, members in zip(self.profile.zones, grouped):
            # Filter exclusions/zone membership BEFORE merging; apply unchanged
            # size/alignment limits AFTER reconstructing the physical line.
            members = self._physical_rows(members)
            active = None
            zone_width = (zone[2] - zone[0]) * width
            zone_position = {"left": zone[0]*width, "right": zone[2]*width,
                             "center": (zone[0]+zone[2])*width/2}[self.profile.alignment]

            def finish():
                nonlocal active
                if active is None:
                    return
                original = " ".join(active.body).strip()
                if self.language.overlay_counter_tail is not None:
                    original = self.language.overlay_counter_tail.sub('', original)
                text = _without_language_markers(original, self.language.language_marker)
                box = (min(x.box[0] for x in active.lines), min(x.box[1] for x in active.lines),
                       max(x.box[2] for x in active.lines), max(x.box[3] for x in active.lines))
                if active.overflow:
                    self.reject("too_many_dialogue_lines", text, box)
                # Profile-declared OCR tokens still require an exact named
                # speaker and pass all geometry and HUD checks.
                elif not re.search(r"[^\W\d_]", text, re.UNICODE) and not (
                        text in self.language.numeric_interjections and active.speaker is not None
                        and active.confidence == 1.0 and not active.corrected
                        and not is_npc_speaker(active.speaker)):
                    self.reject("missing_dialogue", active.speaker_text, box)
                elif (rule := self._ui_rule(text) or (text != original and self._ui_rule(original))):
                    self._reject_ui(rule,box,ambiguous=True)
                elif active.speaker is None:
                    # Same geometry/row/UI checks as a subtitle, but NEVER an
                    # authorized block. Only an existing emitted appearance can
                    # consume this separate, bounded negative-evidence channel.
                    if len(self.rejected_observations) < 8:
                        self.rejected_observations.append(RejectedSubtitleObservation(text,box,active.speaker_text))
                else:
                    tail = active.lines[-1] if len(active.body) > 1 else None
                    if tail is not None and text != original:
                        tail_text = _without_language_markers(tail.text, self.language.language_marker)
                        tail = TextLine(tail_text, tail.box) if tail_text else None
                    output.append(SubtitleBlock(active.speaker_text, text, active.speaker,
                                                active.confidence, active.corrected, box, tail))
                active = None

            for line in members:
                valid = (self.profile.min_height_fraction <= line.height / height <= self.profile.max_height_fraction
                         and abs(self._position(line) - zone_position) <= zone_width * self.profile.alignment_tolerance)
                if not valid:
                    self.reject("subtitle_geometry_mismatch", line.text, line.box)
                    self._observe_damaged_row(line, distorted_bounds=True)
                    continue
                # Classify complete UI rows before treating a colon as a name.
                # Thus e.g. "Ammo: 12/60" is not safe merely via UNKNOWN.
                if (rule := self._ui_rule(line.text)):
                    has_body=active is not None and bool(active.body)
                    combined=self._ui_rule(' '.join(active.body+[line.text])) if has_body else None
                    ambiguous=bool(has_body and (not _SPEECH_END.search(active.body[-1].rstrip())
                        or rule=='ammo_counter' and combined=='item_counter'))
                    if ambiguous:
                        active=None
                    elif has_body:
                        finish()
                    else:
                        active=None
                    self._reject_ui(rule,line.box,mixed=has_body,ambiguous=ambiguous)
                    continue
                anchor = self._anchor(line)
                if anchor is not None:
                    finish()
                    name, text, speaker, confidence, corrected = anchor
                    if speaker is None:
                        self.reject("unknown_speaker", line.text, line.box)
                    if text and (rule := self._ui_rule(text)):
                        self._reject_ui(rule,line.box)
                        continue
                    active = Candidate(line, name, speaker, confidence, corrected,
                                       [text] if text else [], [line])
                    continue
                if active is None:
                    self.reject("unattributed_text", line.text, line.box)
                    self._observe_damaged_row(line)
                    continue
                last = active.lines[-1]
                ratio = line.height / active.header.height
                gap = line.box[1] - last.box[3]
                # An inline name and its body share typography. A nearby game
                # texture with much larger glyph boxes must not inherit that
                # identity through the broad separate-header size tolerance.
                # Keep regular wraps; never inspect language, numbers or words.
                inline = self._anchor(active.header)
                # A lowercase-only wrap can have shorter boxes than a row
                # containing capitals/descenders. Do not tighten that bound.
                if inline and inline[1] and ratio > 1.35:
                    complete = bool(active.body and _SPEECH_END.search(active.body[-1].rstrip()))
                    if complete:
                        finish()
                    else:
                        active = None
                    self.reject('incompatible_inline_typography' if complete else
                                'ambiguous_inline_continuation', '[REDACTED]', line.box)
                    continue
                if (gap < -min(line.height, last.height)*.25
                        or gap > max(line.height, last.height)*self.profile.max_gap_em
                        or not self.profile.min_height_ratio <= ratio <= self.profile.max_height_ratio
                        or abs(self._position(line)-self._position(active.header)) > zone_width*self.profile.alignment_tolerance):
                    finish()
                    self.reject("unattached_text", line.text, line.box)
                    continue
                # A separated foreign-script row must not inherit a body
                # solely because it fits the broad multiline geometry. Compare
                # spacing with this candidate's previous row pair, not a new
                # absolute pixel threshold. Regular-pitch mixed-script wraps stay.
                if (active.body and len(active.lines) >= 2
                        and self.language.continuation_script
                        and self.language.foreign_continuation_script
                        and self.language.continuation_script.search(" ".join(active.body))
                        and self.language.foreign_continuation_script.search(line.text)
                        and not self.language.continuation_script.search(line.text)
                        and gap > last.box[1] - active.lines[-2].box[3]):
                    finish()
                    self.reject("separated_body_script_change", line.text, line.box)
                    continue
                active.body.append(line.text)
                active.lines.append(line)
                if len(active.body) > self.profile.max_body_lines:
                    active.overflow = True
            finish()
        return sorted(output, key=lambda block: (block.box[1], block.box[0]))
