"""Read-only evidence for the maintenance filters in the cache catalogue."""

from collections import defaultdict
from hashlib import sha256
import json
import math
import re

from live_e2e.npc_voice_pool import NpcVoicePool, SETTINGS
from live_e2e.prosody import FLASH_MODEL, TURBO_MODEL
from live_e2e.voice_profiles import VoiceProfile

from . import cache_trash
from .cache import CacheRequest
from .tts_models import request_settings
from .voice_names import VOICE_ID
from .voice_preview import FLASH_SETTINGS

NPC_GENERIC = re.compile(r'(?:scene:\d+:)?npc-generic:[a-f0-9]{20}(?:@\d+)?')
NPC_NAMED = re.compile(r'(?:scene:\d+:)?npc-named:[a-f0-9]{20}')


def _read_json(path, maximum):
    if path.is_symlink() or path.stat().st_size > maximum:
        raise ValueError('Unusable cache history')
    return json.loads(path.read_bytes())


def npc_history(root, game_id, runs, cancelled):
    """Join existing observations by exact cache key and game-scoped profile digest."""
    if runs is None:
        return {}
    try:
        profile = root / 'voice-profile.json'
        VoiceProfile.load(profile, game_id=game_id)
        digest = sha256(profile.read_bytes()).hexdigest()
        artifacts = sorted(runs.glob('*/cues.json'), reverse=True)[:7]
    except (OSError, ValueError, TypeError):
        return {}
    observations = {}
    for artifact in artifacts:
        if cancelled():
            break
        try:
            if artifact.parent.is_symlink() or artifact.parent.is_junction():
                continue
            summary = _read_json(artifact.with_name('session-summary.json'), 1024**2)
            if summary['session_id'] != artifact.parent.name or summary['metadata']['voice_profile_sha256'] != digest:
                continue
            rows = _read_json(artifact, 32 * 1024**2)
            if not isinstance(rows, list):
                continue
        except (OSError, ValueError, KeyError, AttributeError, TypeError, RecursionError):
            continue
        for row in rows:
            if cancelled():
                break
            if not isinstance(row, dict) or row.get('cache_mode') not in ('HIT', 'MISS'):
                continue
            key, speaker = row.get('cache_key'), row.get('speaker_key') or row.get('speaker')
            if (isinstance(key, str) and cache_trash.KEY.fullmatch(key)
                    and isinstance(speaker, str) and speaker):
                observations.setdefault(key, set()).add(bool(NPC_GENERIC.fullmatch(speaker)))
    return observations


def anonymous(entry, characters, history):
    if entry.path.parent.name != cache_trash.STORES[0] or entry.request is None or characters:
        return False
    observed = history.get(entry.path.stem, set())
    if NPC_NAMED.fullmatch(entry.speaker_key) or False in observed:
        return False
    return bool(NPC_GENERIC.fullmatch(entry.speaker_key) or True in observed)


class CleanupRules:
    def __init__(self, root, registry, config):
        self.registry, self.config = registry, config
        pool = NpcVoicePool.load(root / 'npc-voice-pools.json')
        self.pool_known = pool.error in (None, 'npc_pool_not_configured')
        self.pool_model = pool.config['model']
        self.pool_settings = {row['voice_id']: row['settings'] for group in pool.config['profiles']
                              for row in pool.approved(group)}
        self.routes = {key: registry.resolve(key).voice_id for key in registry.characters}
        self.current_characters = defaultdict(list)
        self.other_uses = {row['voice_id'] for group in pool.config['profiles'].values() for row in group}
        self.other_uses.update(slot.get('voice_id') for slot in registry.data['generic_voices'].values())
        self.other_uses.add(registry.data['fallback'].get('temporary_male_fallback', {}).get('voice_id'))
        self.expected = {}
        self.voice_ids = None
        profile = getattr(registry, '_profile', None)
        loaded = profile is not None and getattr(registry, 'profile_status', 'loaded') == 'loaded'
        if loaded:
            for key, voice in self.routes.items():
                if voice:
                    self.current_characters[voice].append(key)
            for item in profile.data['assignments'].values():
                self.other_uses.add(item.get('backup_voice_id'))
                if item.get('identity_status') == 'provisional':
                    self.other_uses.add(item.get('primary_voice_id'))
        if loaded and self.pool_known:
            self.voice_ids = set(self.routes.values()) | self.pool_settings.keys()
            self.voice_ids.update(slot.get('voice_id') for slot in registry.data['generic_voices'].values())
            self.voice_ids.add(registry.data['fallback'].get('temporary_male_fallback', {}).get('voice_id'))
            self.voice_ids.update(item.get('backup_voice_id')
                                  for item in profile.data['assignments'].values())

    def unused_voice(self, entry):
        return (self.voice_ids is not None and entry.request is not None
                and bool(VOICE_ID.fullmatch(entry.voice_id)) and entry.voice_id not in self.voice_ids)

    def _expected(self, model, voice, character, preview):
        policy = self.registry.synthesis_policy(character)
        if model == TURBO_MODEL:
            base = {}
        elif preview:
            base = FLASH_SETTINGS
        else:
            settings = self.config.get('offline_voice_settings', {})
            base = settings.get(voice) if self.config.get('cache_only') and isinstance(settings, dict) else None
            if not isinstance(base, dict) or not FLASH_SETTINGS.keys() <= base.keys():
                # Online Flash loads the other settings from the provider.
                return dict(speed=1.0, **policy.voice_overrides()), False
        return request_settings(model, character, '', base, **policy.voice_overrides()), True

    def obsolete(self, entry, characters, is_anonymous):
        return self.compatibility(entry, characters, is_anonymous) == 'different'

    def compatibility(self, entry, characters, is_anonymous):
        request = entry.request
        if (not isinstance(request, CacheRequest) or request.provider != 'elevenlabs'
                or request.model not in (TURBO_MODEL, FLASH_MODEL)
                or not isinstance(request.voice_settings, dict)
                or not VOICE_ID.fullmatch(entry.voice_id)):
            return None
        stored = request.voice_settings
        if (set(stored) - SETTINGS or request.model == FLASH_MODEL and set(stored) != SETTINGS
                or any(type(value) is not bool if key == 'use_speaker_boost'
                       else type(value) not in (int, float) or not math.isfinite(value)
                       for key, value in stored.items())):
            return None
        preview = entry.path.parent.name == cache_trash.STORES[1]
        if is_anonymous and request.voice_id in self.pool_settings and request.model == self.pool_model:
            candidates = [(request_settings(request.model, None, '', self.pool_settings[request.voice_id]), True)]
        elif characters and all(self.routes.get(key) == request.voice_id for key in characters):
            candidates = []
            for key in characters:
                cache_key = request.model, request.voice_id, key, preview
                if cache_key not in self.expected:
                    self.expected[cache_key] = self._expected(*cache_key)
                candidates.append(self.expected[cache_key])
        else:
            return None
        if request.language_code and request.language_code != self.registry.language.tts_code:
            return 'different'
        if all(stored != values if exact
               else any(key in stored and stored[key] != value for key, value in values.items())
               for values, exact in candidates):
            return 'different'
        if request.language_code == self.registry.language.tts_code and any(
                exact and stored == values for values, exact in candidates):
            return 'compatible'
        return None
