"""Explicit application model choices; no network, resources or fallback."""

from live_e2e.prosody import FLASH_MODEL, TURBO_MODEL
from live_e2e.synthesis_policy import voice_overrides

DEFAULT_MODEL = TURBO_MODEL
MODEL_OPTIONS = (("Eleven v4 Turbo", TURBO_MODEL), ("Eleven Flash v2.5", FLASH_MODEL))


def selected_model(config):
    model = config.get('model', DEFAULT_MODEL)
    if model not in (TURBO_MODEL, FLASH_MODEL):
        raise ValueError('Unsupported TTS model; select Eleven v4 Turbo or Eleven Flash v2.5')
    return model


def request_settings(model, speaker, text, settings, *, stability=None, similarity_boost=None):
    overrides = voice_overrides(stability, similarity_boost)
    if model == TURBO_MODEL:
        if settings:
            raise ValueError('Turbo requires server-default voice settings')
        return overrides
    if model != FLASH_MODEL:
        raise ValueError('Unsupported TTS model')
    result = {key: settings[key] for key in
              ('stability', 'similarity_boost', 'style', 'use_speaker_boost')}
    result['speed'] = 1.0
    result.update(overrides)
    return result
