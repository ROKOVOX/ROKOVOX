"""Conservative subtitle-label profiles. No voice IDs, gender/identity inference.

Only invoked for explicitly labelled blocks in a profile-enabled subtitle region.
Name mappings describe a dubbing profile, never a person's gender or identity.
"""
from dataclasses import dataclass
from collections import deque
import hashlib
import re
import unicodedata

from .registry import VoiceRoute
from .language import legacy_language
from . import speaker_aliases


def label_key(text):
    return legacy_language().npc_key(text)


@dataclass(frozen=True)
class LabelProfile:
    label: str
    normalized_label: str
    profile: str
    evidence: str
    confidence: str
    generic: bool = False


def label_profile(text, aliases=None, *, language=None):
    """None = not even supported label syntax; UNKNOWN = valid but unresolved."""
    if not isinstance(text, str) or len(text)>80:
        return None
    language = language or legacy_language()
    text = text.strip()
    key = language.alias_key(text)
    if aliases is not None and key in aliases:
        target = aliases[key]
        if target is None:
            return None
        if target in speaker_aliases.NPC_TARGETS:
            return LabelProfile(text, key, speaker_aliases.NPC_TARGETS[target],
                                'explicit_descriptor', 'explicit', True)

    parts = text.split()
    if not 1 <= len(parts) <= 3 or any(
        not re.fullmatch(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", p, re.UNICODE) for p in parts):
        return None
    if language.scripts:
        for part in parts:
            letters = [unicodedata.name(char, '') for char in part if char.isalpha()]
            if not any(all(script in letter for letter in letters) for script in language.scripts):
                return None
    key = language.npc_key(text)
    # A configured group descriptor may contain lowercase words after its
    # first word. Arbitrary names still require the existing capitalization.
    if key in language.descriptors and not parts[0][0].islower():
        profile = language.descriptors[key]
        if aliases is not None and key in aliases:
            target = aliases[key]
            if target is None:
                return None
            profile = speaker_aliases.NPC_TARGETS.get(target, profile)
        return LabelProfile(text, key, profile, 'explicit_descriptor', 'explicit', True)
    if any(p[0].islower() for p in parts):
        return None
    feminine = language.npc_names.get('feminine', ())
    masculine = language.npc_names.get('masculine', ())
    ambiguous = language.npc_names.get('ambiguous', ())
    first = language.npc_key(parts[0])
    selected = 'feminine' if first in feminine else 'masculine' if first in masculine else 'UNKNOWN'
    if first in ambiguous:
        selected = 'UNKNOWN'
    for part in parts[1:]:
        other = language.npc_key(part)
        if other in ambiguous or (other in feminine and selected == 'masculine') or (
                other in masculine and selected == 'feminine'):
            selected = 'UNKNOWN'
    return LabelProfile(text, key, selected,
        'curated_first_name_v1' if selected!='UNKNOWN' else 'unsupported_or_ambiguous_label',
        'curated_conservative' if selected!='UNKNOWN' else 'insufficient')


def provisional_speaker(label, aliases=None, *, language=None):
    result = label_profile(label, aliases, language=language)
    if result is None:
        return None
    digest = hashlib.sha256(result.normalized_label.encode('utf-8')).hexdigest()[:20]
    return ('npc-generic:' if result.generic else 'npc-named:')+digest


def is_npc_speaker(speaker):
    return isinstance(speaker, str) and speaker.startswith(('npc-named:', 'npc-generic:'))


@dataclass(frozen=True)
class SpeakerResolution:
    speaker_key: str
    selected_profile: str
    confidence: str
    evidence: str
    scope: str
    scope_allowed: bool
    status: str
    skip_reason: str | None
    character_id: str | None = None


class SceneSpeakerResolver:
    """Explicit scene reset + conservative quiet-gap epochs, not a cut detector.

    Generic tokens identify a visible subtitle block only, never a person. They
    are not reused across separate utterances, even when the descriptor matches.
    """
    def __init__(self, registry, story_only=False, quiet_gap_s=3.0, infer_gender=False):
        self.registry = registry
        self.language = getattr(registry, "language", None) or legacy_language()
        self.story_only = story_only
        self.quiet_gap_s = quiet_gap_s
        self.epoch = 0
        self.last_visible_s = None
        self.bindings = {}
        self.ambiguous_named_labels = set()
        self._generic_sequence = 0
        self.infer_gender = infer_gender is True and self.language.gender_hint is not None
        self._recent_labels = deque(maxlen=32)

    def begin_scene(self):
        self.epoch += 1
        self.bindings.clear()
        self.ambiguous_named_labels.clear()
        self._recent_labels.clear()
        self.last_visible_s = None

    def resolve_unattributed(self, text, *, language, contract, evidence):
        """Separate opt-in boundary; never called on unvalidated live OCR text.

        Key identifies this one accepted block only. It is NOT a reliable person
        identity and must never be passed to Focus as reliable_identity=True.
        """
        from .speaker_gender import infer_profile
        allowed,reason=contract.admit(evidence)
        if allowed and (not isinstance(text,str) or len(text)>2000 or not re.search(r'[^\W\d_]',text,re.UNICODE)):
            allowed,reason=False,'invalid_unattributed_dialogue_text'
        hint = infer_profile(text, language=language, policy=self.language) if allowed and self.infer_gender else None
        profile=contract.profile(hint.profile if hint else 'unknown') if allowed else None
        self._generic_sequence+=1
        digest=hashlib.sha256(b'unattributed-subtitle-block').hexdigest()[:20]
        key=f'scene:{self.epoch}:npc-generic:{digest}@{self._generic_sequence}'
        resolution=SpeakerResolution(key,profile or 'UNKNOWN','hint' if profile else 'insufficient',
            reason if not allowed else 'unattributed_block_not_person_identity',
            'unknown',allowed and not self.story_only,
            'PROFILE_READY' if profile else 'UNKNOWN',None if profile else reason)
        return resolution,VoiceRoute(None,'unknown',None,None,'unassigned','no_voice_assigned')

    def observe_frame(self, readings, now_s):
        if readings:
            if self.last_visible_s is not None and now_s-self.last_visible_s > self.quiet_gap_s:
                self.begin_scene()
            self.last_visible_s = now_s
        for reading in readings:
            if reading.bounds and reading.speaker:
                self._recent_labels.append((now_s, reading))
        from collections import Counter
        self.ambiguous_named_labels = {label for label, count in Counter(
            r.speaker for r in readings if isinstance(r.speaker, str) and r.speaker.startswith('npc-named:')).items()
            if count > 1}

    def resolve_cue(self, cue, *, source_language=None, allow_fallback=False):
        """Use fallback only at the stabilized, real Gate output boundary."""
        fallback = None
        if allow_fallback and cue.bounds and cue.confidence == 1.0 and not cue.fuzzy_correction:
            from .ocr import SubtitleState

            parsed = label_profile(cue.speaker_text, self.registry.speaker_aliases, language=self.language)
            key = self.language.alias_key(cue.speaker_text)
            aliases = self.registry.speaker_aliases
            blocked = key in getattr(self.registry, 'protected_labels', ()) or key in aliases and aliases[key] is None
            if (parsed and parsed.profile == 'UNKNOWN' and not blocked
                    and isinstance(cue.speaker, str) and cue.speaker.startswith('npc-named:')):
                plausible = self.language.plausible_label(key)
                conflict = self.last_visible_s is not None and any(
                    0 <= self.last_visible_s - seen <= .20
                    and reading.speaker != cue.speaker
                    and SubtitleState.same(reading.subtitle_text, cue.text, language=self.language)
                    and SubtitleState._same_rejected_position(reading.bounds, cue.bounds)
                    for seen, reading in self._recent_labels
                )
                fallback = ('conflicting_subtitle_label' if conflict else
                            'unknown_label_default_feminine' if plausible else 'uncertain_subtitle_label')
        return self.resolve(cue.speaker, cue.speaker_text, cue.text, source_language=source_language,
                            _fallback=fallback)

    def resolve(self, speaker, label, subtitle_text='', *, source_language=None, _fallback=None):
        if speaker in self.registry.characters:
            item = self.registry.characters[speaker]
            scope = self.registry.character_scope(speaker)
            allowed = not self.story_only or scope=='story'
            route = self.registry.resolve(speaker)
            profile = {'male':'masculine','female':'feminine'}.get(item.get('gender'),'UNKNOWN')
            return SpeakerResolution(speaker, profile, 'registry', 'confirmed_registry', scope,
                allowed, 'REGISTRY', None if allowed else 'scope_excluded', speaker), route
        aliases = self.registry.speaker_aliases
        parsed = label_profile(label, aliases, language=self.language) if is_npc_speaker(speaker) else None
        if parsed and speaker.split('@',1)[0] != provisional_speaker(label, aliases, language=self.language):
            parsed = None
        profile = parsed.profile if parsed else 'UNKNOWN'
        evidence = parsed.evidence if parsed else 'untrusted_speaker_key'
        if parsed and not parsed.generic and self.language.alias_key(label) in getattr(
                self.registry, 'rejected_speaker_labels', ()):
            profile, _fallback = 'UNKNOWN', 'rejected_speaker_label'
        if (parsed and profile=='UNKNOWN' and self.infer_gender
                and _fallback not in {'conflicting_subtitle_label', 'uncertain_subtitle_label',
                                      'rejected_speaker_label'}):
            from .speaker_gender import infer_profile
            hint = infer_profile(subtitle_text, language=source_language, policy=self.language)
            evidence=hint.reason
            if hint.profile!='unknown':profile=hint.profile
        if speaker in self.ambiguous_named_labels:
            profile, evidence = 'UNKNOWN', 'duplicate_speaker_label'
        elif parsed and profile == 'UNKNOWN' and _fallback:
            evidence = _fallback
            if _fallback == 'unknown_label_default_feminine':
                profile = 'feminine'
        key = f'scene:{self.epoch}:{speaker}'
        if parsed and parsed.generic and '@' not in speaker:
            # Direct callers without a visible-block token cannot establish
            # continuity from a generic descriptor alone.
            self._generic_sequence += 1
            key += f':unbound:{self._generic_sequence}'
        allowed = not self.story_only
        reason = ('scope_unknown_excluded' if not allowed else
                  evidence if profile == 'UNKNOWN' and evidence in (
                      'conflicting_subtitle_label', 'uncertain_subtitle_label', 'duplicate_speaker_label',
                      'rejected_speaker_label') else
                  'voice_profile_unknown' if profile=='UNKNOWN' else 'npc_profile_awaiting_S3')
        # No use of Registry's historical unknown_male/TEMP fallback for new NPCs.
        route = VoiceRoute(None, 'unknown', None, None, 'unassigned', 'no_voice_assigned')
        confidence = 'verified_label' if evidence == 'unknown_label_default_feminine' else (
            parsed.confidence if parsed else 'insufficient')
        result = SpeakerResolution(key, profile, confidence,
            evidence, 'unknown', allowed, 'UNKNOWN' if profile=='UNKNOWN' else 'PROFILE_READY', reason)
        if parsed and not parsed.generic and profile!='UNKNOWN':
            # Full label + scene, not first name or voice similarity, is the key.
            previous=self.bindings.get(key)
            if previous is not None and previous.selected_profile!=profile:
                from dataclasses import replace
                return replace(result,selected_profile='UNKNOWN',status='UNKNOWN',
                    evidence='contradictory_bound_voice_profile',skip_reason='voice_profile_unknown'),route
            result = self.bindings.setdefault(key, result)
        return result, route
