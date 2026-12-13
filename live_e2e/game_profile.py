"""Resolve a game profile and its character catalog."""

from dataclasses import dataclass, replace
from functools import lru_cache
import json
from pathlib import Path
import re

from desktop_app.paths import RESOURCES


UNCONFIGURED = 'unconfigured'
VOICE_PROFILE = 'voice-profile.json'
_GAME_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')


def validate_game_id(value):
    if not isinstance(value, str) or not _GAME_ID.fullmatch(value):
        raise ValueError('Invalid game_id')
    return value


@lru_cache(maxsize=8)
def profile_defaults(game_id):
    path = RESOURCES / 'game-profiles' / (validate_game_id(game_id) + '.json')
    if not path.is_file():
        return {}
    defaults = json.loads(path.read_bytes())
    if defaults.get('game_id') != game_id or defaults.get('schema_version') != 1:
        raise ValueError('Invalid bundled game profile')
    return defaults


@dataclass(frozen=True)
class GameProfile:
    game_id: str
    catalog: Path
    shared_config: Path | None = None

    def __post_init__(self):
        validate_game_id(self.game_id)

    @classmethod
    def open(cls, root, *, catalog=None, legacy_game_id=None):
        """A legacy installation requires an explicit ID or an existing cast ID."""
        path = Path(catalog) if catalog is not None else Path(root) / 'characters.json'
        data = json.loads(path.read_bytes())
        if 'game_id' in data:
            game_id = validate_game_id(data['game_id'])
            if legacy_game_id is not None and game_id != legacy_game_id:
                raise ValueError('Catalog belongs to a different game')
        elif legacy_game_id is not None:
            game_id = validate_game_id(legacy_game_id)
        else:
            from .voice_profiles import VoiceProfile

            sibling = path.with_name(VOICE_PROFILE)
            try:
                game_id = VoiceProfile.load(sibling).game_id
            except (OSError, ValueError, TypeError, KeyError):
                game_id = UNCONFIGURED
        return cls(game_id, path)

    @property
    def root(self):
        return self.catalog.parent

    @property
    def voice_profile(self):
        return self.root / VOICE_PROFILE

    @property
    def defaults(self):
        return profile_defaults(self.game_id)

    def language(self, catalog=None):
        from .language import language_policy

        catalog = json.loads(self.catalog.read_bytes()) if catalog is None else catalog
        return language_policy(self.defaults.get('language'), catalog.get('language'))

    @property
    def alias_filename(self):
        from .speaker_aliases import FILENAME

        return self.defaults.get('alias_filename', FILENAME)

    @property
    def aliases(self):
        return self.root / self.alias_filename

    def at_catalog(self, path):
        return replace(self, catalog=Path(path))
