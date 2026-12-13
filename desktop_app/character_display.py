"""Presentation metadata for the active catalog."""

from .paths import APP_ROOT, FROZEN
from .character_portraits import portrait_path


def character_card_visible(registry, character_id):
    return character_id not in registry.context.defaults.get('hidden_cards', ())


def character_display_name(registry, character_id, previous_name):
    return registry.context.defaults.get('display_names', {}).get(character_id, previous_name)


def character_portrait(registry, character_id):
    if character_id is None:
        return None
    saved = portrait_path(registry.game_id, character_id)
    try:
        return saved if saved.stat().st_size else None
    except FileNotFoundError:
        pass
    except OSError:
        return None
    if FROZEN:
        return None
    filename = registry.context.defaults.get('portraits', {}).get(character_id)
    fallback = APP_ROOT / '_private' / 'character-avatars' / filename if filename else None
    return fallback if fallback and fallback.is_file() else None
