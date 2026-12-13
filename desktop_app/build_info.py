"""Read the identity recorded beside a packaged executable."""

import json
from datetime import datetime
from pathlib import Path
import re

from .paths import APP_ROOT
from .version import VERSION_PATTERN

BUILD_MODES = ('PERSONAL', 'CLEAN')
_MAX_BYTES = 65536
_PUBLIC_FIELDS = {
    'build_id': re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}'),
    'source_commit': re.compile(r'[0-9a-f]{40}'),
    'exe_sha256': re.compile(r'[0-9a-f]{64}'),
    'version': VERSION_PATTERN,
    'built_at': re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z'),
}


def valid_build_field(key, value):
    if not isinstance(value, str) or not _PUBLIC_FIELDS[key].fullmatch(value):
        return False
    if key == 'version':
        return all(int(part) <= 65535 for part in value.split('.'))
    if key == 'built_at':
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return False
    return True


def read_build_info(root=APP_ROOT):
    try:
        with (Path(root) / 'BUILD_INFO.json').open('rb') as stream:
            raw = stream.read(_MAX_BYTES + 1)
        data = json.loads(raw.decode('utf-8')) if len(raw) <= _MAX_BYTES else None
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {key: value for key, value in data.items()
              if key in _PUBLIC_FIELDS and valid_build_field(key, value)}
    if data.get('mode') in BUILD_MODES:
        result['mode'] = data['mode']
    return result
