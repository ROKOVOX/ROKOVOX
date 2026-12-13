"""Per-character playback settings. Readers use an immutable session-time snapshot."""
import re
import threading
import weakref
from pathlib import Path

from . import config_storage
from live_e2e.character_group import is_main_character
from live_e2e.dialogue_focus import trusted_named

FILENAME = 'character-playback.json'
BOOST_STEPS = (0, 5, 10, 15, 20)
DEFAULT = (0, 0)
_STORES = weakref.WeakValueDictionary()
_LOCK = threading.Lock()


def eligible(registry, key):
    return is_main_character(registry, key) or trusted_named(registry, key)


def validate(data):
    if set(data) != {'schema_version', 'characters'} or type(data['schema_version']) is not int or data['schema_version'] != 1:
        raise ValueError('Invalid character playback schema')
    rows = data['characters']
    if not isinstance(rows, dict) or len(rows) > 1000:
        raise ValueError('Invalid character playback entries')
    for key, row in rows.items():
        if (not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', key) or not isinstance(row, dict)
                or set(row) != {'gain_db', 'boost_percent'}
                or type(row['gain_db']) is not int or not -12 <= row['gain_db'] <= 6
                or type(row['boost_percent']) is not int or row['boost_percent'] not in BOOST_STEPS):
            raise ValueError('Invalid character playback entry')


class PlaybackPreferences:
    @classmethod
    def open(cls, path):
        path = Path(path).resolve()
        with _LOCK:
            if (store := _STORES.get(path)) is None:
                store = _STORES[path] = cls(path)
            return store

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.reload()

    def reload(self):
        with self.lock:
            try:
                data = config_storage.read(self.path, validate)
            except (OSError, ValueError, RecursionError):
                data = {'characters': {}}
            self.values = {key: (row['gain_db'], row['boost_percent']) for key, row in data['characters'].items()}

    def get(self, key):
        return self.values.get(key, DEFAULT)

    def save(self, key, gain_db, boost_percent, *, save_voice=None):
        with self.lock:
            if self.get(key) == (gain_db, boost_percent):
                if save_voice:
                    save_voice()
                return
            values = {**self.values, key: (gain_db, boost_percent)}
            data = dict(schema_version=1, characters={
                name: dict(gain_db=gain, boost_percent=boost)
                for name, (gain, boost) in values.items() if (gain, boost) != DEFAULT
            })
            if save_voice:
                previous = self.path.read_bytes() if self.path.exists() else None
            config_storage.save(self.path, data, validate)
            if save_voice:
                try:
                    save_voice()
                except Exception:
                    if previous is None:
                        self.path.unlink()
                    else:
                        config_storage._atomic_replace(self.path, previous)
                    raise
            self.values = values
