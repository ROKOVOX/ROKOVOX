"""Scope admission after accepted subtitle identity, before synthesis work."""
from enum import Enum
from collections import deque
from .dialogue_focus import FocusState,trusted_named
from .speaker_labels import is_npc_speaker
from .character_group import is_main_character, is_protagonist


class ScopeMode(str,Enum):
    LEADS_ONLY='leads_only'
    NAMED_CHARACTERS='named_characters'
    ALL_NAMED_CHARACTERS='all_named_characters'
    ALL_CHARACTERS='all_characters'
    CONTEXTUAL_ALL='contextual_all'
    # Legacy values remain executable until explicit GUI selection. No guessed mapping.
    STORY_ONLY='story_only'
    ALL_DIALOGUE='all_dialogue'


SCOPE_OPTIONS=(('Только главные герои',ScopeMode.LEADS_ONLY.value),
               ('Только основные персонажи',ScopeMode.NAMED_CHARACTERS.value),
               ('Все именованные персонажи',ScopeMode.ALL_NAMED_CHARACTERS.value),
               ('Все персонажи',ScopeMode.ALL_CHARACTERS.value))
LEGACY_MODES={ScopeMode.STORY_ONLY,ScopeMode.ALL_DIALOGUE}
CACHE_SCOPE_KEY = 'cache_character_scope'
_CACHE_SCOPES = frozenset(mode for _, mode in SCOPE_OPTIONS)


def configured_cache_scope(config):
    value = config.get(CACHE_SCOPE_KEY, ScopeMode.ALL_CHARACTERS.value)
    if not isinstance(value, str) or value not in _CACHE_SCOPES:
        raise ValueError('Выберите допустимый охват кэша озвучки.')
    return ScopeMode(value)


def cache_character_ids(mode, registry):
    """Freeze eligible character IDs at Start; None permits all routes."""
    if mode is ScopeMode.ALL_CHARACTERS:
        return None
    if mode is ScopeMode.LEADS_ONLY:
        return frozenset(key for key in registry.characters if is_protagonist(registry, key))
    if mode is ScopeMode.NAMED_CHARACTERS:
        return frozenset(key for key in registry.characters if is_main_character(registry, key))
    return frozenset(key for key in registry.characters
                     if is_main_character(registry, key) or trusted_named(registry, key))


def normalized_mode(value):
    try: return ScopeMode(value)
    except (TypeError,ValueError): return ScopeMode.ALL_DIALOGUE


def configured_mode(value):
    try:
        mode = ScopeMode(value)
    except (TypeError, ValueError):
        return ScopeMode.LEADS_ONLY
    if mode in {ScopeMode.CONTEXTUAL_ALL, ScopeMode.ALL_DIALOGUE}:
        return ScopeMode.ALL_CHARACTERS
    if mode == ScopeMode.STORY_ONLY:
        return ScopeMode.LEADS_ONLY
    return mode


class ScopeFilter:
    def __init__(self,mode,registry):
        self.mode=normalized_mode(mode)
        self.registry=registry
        self.skips=deque(maxlen=128)
        self.stats=dict(accepted_subtitle_cues=0,story_cues=0,background_cues=0,
            unknown_speaker_cues=0,skipped_by_scope=0,tts_requests_avoided=0,
            characters_excluded_before_tts=0)

    def _decision(self, speaker, scope, has_voice, focus, dedicated):
        if self.mode in LEGACY_MODES:
            allowed=self.mode==ScopeMode.ALL_DIALOGUE or scope=='story'
            reason=None if allowed else 'scope_background_excluded' if scope=='background' else 'scope_unknown_excluded'
        else:
            known=trusted_named(self.registry,speaker)
            active=focus is not None and focus.state==FocusState.ACTIVE
            if self.mode==ScopeMode.LEADS_ONLY:
                allowed=is_protagonist(self.registry, speaker)
                reason=None if allowed else 'scope_not_lead'
            elif self.mode==ScopeMode.NAMED_CHARACTERS:
                allowed=is_main_character(self.registry, speaker)
                reason=None if allowed else 'scope_outside_main_cast'
            elif self.mode in {ScopeMode.ALL_NAMED_CHARACTERS, ScopeMode.ALL_CHARACTERS}:
                named = is_main_character(self.registry, speaker) or (known and dedicated and has_voice)
                allowed=named or (self.mode == ScopeMode.ALL_CHARACTERS and is_npc_speaker(speaker))
                reason=None if allowed else 'scope_unassigned_or_unnamed'
            else:
                allowed=known or active or (focus is not None and focus.state==FocusState.PROVISIONAL)
                reason=None if allowed else focus.reason if focus else 'focus_missing'
        return allowed, reason

    def admits_possible_route(self, speaker, route):
        """Check static scope eligibility before a scene has established focus."""
        if self.mode is ScopeMode.CONTEXTUAL_ALL:
            return True  # A future scene can admit a currently unknown or inactive speaker.
        return self._decision(speaker, self.registry.character_scope(speaker),
                              bool(route.voice_id), None, route.source == 'dedicated')[0]

    def admit(self,speaker,text,has_voice,focus=None,*,dedicated=False):
        scope=self.registry.character_scope(speaker)
        self.stats['accepted_subtitle_cues']+=1
        self.stats[{'story':'story_cues','background':'background_cues','unknown':'unknown_speaker_cues'}[scope]]+=1
        allowed, reason = self._decision(speaker, scope, has_voice, focus, dedicated)
        if not allowed:
            self.stats['skipped_by_scope']+=1
            self.stats['tts_requests_avoided']+=int(bool(has_voice))
            self.stats['characters_excluded_before_tts']+=len(text)
            self.skips.append(dict(accepted_index=self.stats['accepted_subtitle_cues'],speaker=speaker,
                scope=scope,reason=reason,characters=len(text)))
        return allowed,scope,reason

    def summary(self):
        return dict(mode=self.mode.value,**self.stats,
            tts_requests_avoided_basis='potential synthesis calls with assigned voice; cache HIT/MISS unknown, not paid debit',
            skipped_cues=list(self.skips),
            skipped_history_omitted=max(0,self.stats['skipped_by_scope']-len(self.skips)))
