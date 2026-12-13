"""Local lookup across the synthesis routes without provider state."""

import math
from dataclasses import replace

from live_e2e.prosody import FLASH_MODEL, TURBO_MODEL
from .cache import AudioCache, REQUIRED_SETTINGS
from .tts_models import request_settings


def enabled(config):
    return bool(config.get('cache_only') or config.get('video_file'))


class OfflineAudioCache(AudioCache):
    def __init__(self, root):
        super().__init__(root)
        self._variants = {}

    @staticmethod
    def _identity(request):
        return (request.provider, request.model, request.voice_id, request.tts_text,
                request.language_code, request.output_format, request.previous_text, request.seed)

    def _index_request(self, request):
        if (request.model in (TURBO_MODEL, FLASH_MODEL)
                and (request.persistent_context is None or
                     request.model == TURBO_MODEL and isinstance(request.persistent_context, str))):
            self._variants.setdefault(self._identity(request), []).append(request)

    def _candidates(self, request, settings, overrides, *, replay=None, one_shot=True, persistent=False):
        variants = self._variants.get(self._identity(request), ())
        if settings is not None:
            variants = [item for item in variants if item.voice_settings == settings]
        else:
            variants = [item for item in variants if _valid_flash(item.voice_settings)
                        and all(item.voice_settings.get(key) == value for key, value in overrides.items())]
        valid = [item for item in variants if one_shot and item.persistent_context is None]
        if persistent:
            valid.extend(item for item in variants if item.persistent_context is not None)
        return sorted(valid, key=lambda item: (
            item.persistent_context != request.persistent_context,
            replay is None or item.persistent_context != replay,
            item.persistent_context is not None, item.persistent_context or ''))

    def find(self, request, base, overrides, *, fallback=None, replay=None, one_shot=True, persistent=False):
        hit, candidate = self.find_hit(request, base, overrides, fallback=fallback, replay=replay,
                                       one_shot=one_shot, persistent=persistent)
        return (hit.path, candidate) if hit is not None else (None, None)

    def _first_hit(self, candidates, *, check_ambiguity=False):
        selected = None, None
        for candidate in candidates:
            if selected[0] is not None and candidate.voice_settings == selected[1].voice_settings:
                continue
            hit = self._verified_entry(candidate)
            if hit is not None:
                if selected[0] is not None:
                    return None, None
                if not check_ambiguity:
                    return hit, candidate
                selected = hit, candidate
        return selected

    def find_hit(self, request, base, overrides, *, fallback=None, replay=None, one_shot=True, persistent=False):
        if request.model == FLASH_MODEL and base is not None and not _usable_flash_base(base):
            self._record_lookup(request, None)
            return None, None
        if request.model == TURBO_MODEL or base is not None:
            settings = request_settings(request.model, None, request.tts_text, base or {}, **overrides)
        else:
            settings = None
        candidates = self._candidates(request, settings, overrides, replay=replay,
                                      one_shot=one_shot, persistent=persistent)
        hit, candidate = self._first_hit(candidates, check_ambiguity=settings is None)
        if hit is None and fallback is not None and one_shot and _usable_flash_base(fallback[1]):
            text, flash = fallback
            alternative = replace(request, model=FLASH_MODEL, tts_text=text, persistent_context=None)
            settings = request_settings(FLASH_MODEL, None, text, flash, **overrides)
            hit, candidate = self._first_hit(self._candidates(alternative, settings, overrides))
        self._record_lookup(candidate or request, hit)
        return hit, candidate


def _valid_flash(settings):
    return (isinstance(settings, dict) and set(settings) == REQUIRED_SETTINGS
            and type(settings['use_speaker_boost']) is bool
            and type(settings['speed']) in (int, float) and settings['speed'] == 1.0
            and all(type(settings[key]) in (int, float) and math.isfinite(settings[key])
                    and 0 <= settings[key] <= 1 for key in ('stability', 'similarity_boost', 'style')))


def _usable_flash_base(base):
    return isinstance(base, dict) and _valid_flash({'speed': 1.0, **base})
