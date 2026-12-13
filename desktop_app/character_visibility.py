"""Local card visibility. The catalog and its voice assignments are independent."""

import re

from . import config_storage

FILENAME = 'hidden-character-cards.json'


def validate(data):
    if set(data) != {'schema_version', 'hidden'} or type(data['schema_version']) is not int or data['schema_version'] != 1:
        raise ValueError('Invalid visibility schema')
    hidden = data['hidden']
    if (not isinstance(hidden, list) or len(hidden) > 1000
            or any(not isinstance(key, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', key) for key in hidden)
            or len(set(hidden)) != len(hidden)):
        raise ValueError('Invalid hidden cards')


def read(path):
    try:
        return set(config_storage.read(path, validate)['hidden'])
    except config_storage.ConfigReadError as exc:
        if exc.reason == exc.backup_status == 'missing':
            return set()
        raise


def save(path, hidden):
    config_storage.save(path, {'schema_version': 1, 'hidden': sorted(hidden)}, validate)
