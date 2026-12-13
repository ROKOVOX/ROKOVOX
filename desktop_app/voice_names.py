"""Local labels for Voice IDs, separate from character assignments."""
import re

from . import config_storage

FILENAME = 'voice-display-names.json'
VOICE_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')


def validate(data):
    if set(data) != {'schema_version', 'names'} or data['schema_version'] != 1:
        raise ValueError('Invalid voice names schema')
    names = data['names']
    if not isinstance(names, dict) or len(names) > 1000:
        raise ValueError('Invalid voice names')
    for key, name in names.items():
        if (not VOICE_ID.fullmatch(key) or not isinstance(name, str) or not 1 <= len(name) <= 80
                or not name.strip() or not name.isprintable()):
            raise ValueError('Invalid voice name')


def load(path):
    return config_storage.read(path, validate)['names'] if path.exists() else {}


def catalogue_labels(registry):
    from live_e2e.npc_voice_pool import NpcVoicePool

    labels = {}
    pool = NpcVoicePool.load(registry.path.with_name('npc-voice-pools.json'))
    for group in pool.config['profiles']:
        for voice in pool.approved(group):
            labels.setdefault(voice['voice_id'], voice['voice_name'])
    for item in registry.characters.values():
        if item.get('voice_id') and item.get('voice_name'):
            labels.setdefault(item['voice_id'], item['voice_name'])
    return labels


def rename(path, voice_id, name):
    names = load(path)
    if name.strip():
        names[voice_id] = name.strip()
    else:
        names.pop(voice_id, None)
    config_storage.save(path, {'schema_version': 1, 'names': names}, validate)
    return names
