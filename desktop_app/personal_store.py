"""Explicit, version-independent data binding for packaged PERSONAL."""

import json
import os
from pathlib import Path
import re
import stat


MARKER = '.rokovox-personal.json'
STORE_SCHEMA = 1
ROOT_ENV = 'ROKOVOX_PERSONAL_ROOT'
ISOLATED_CHECKS = frozenset({
    '--character-dialog-check', '--tempo-check', '--video-check',
})


def default_personal_root(environ):
    local = Path(environ.get('LOCALAPPDATA') or '.')
    return local / 'ROKOVOX' / 'PERSONAL' if local.is_absolute() else None


def _read_small_json(path):
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('personal_store_metadata_too_large')
    return json.loads(raw)


def _plain_path(path):
    for item in (path, *path.parents):
        try:
            details = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or getattr(details, 'st_file_attributes', 0) & 0x400:
            raise ValueError('personal_store_link_not_allowed')


def validate_store(root):
    marker = root / MARKER
    _plain_path(marker)
    if not marker.is_file() or marker.stat().st_size > 256 or not (root / 'data').is_dir():
        raise ValueError('personal_store_not_ready')
    _plain_path(root / 'data')
    catalog, games = root / 'data/characters.json', root / 'data/games'
    _plain_path(catalog)
    _plain_path(games)
    if not catalog.is_file() and not (games.is_dir() and any(
            (child / 'characters.json').is_file() for child in games.iterdir() if child.is_dir())):
        raise ValueError('personal_store_missing_catalog')
    value = _read_small_json(marker)
    if (not isinstance(value, dict) or set(value) != {'schema_version', 'store_id'}
            or type(value['schema_version']) is not int or value['schema_version'] != STORE_SCHEMA
            or not isinstance(value['store_id'], str) or not re.fullmatch('[0-9a-f]{32}', value['store_id'])):
        raise ValueError('personal_store_invalid_marker')
    return value


def resolve_user_root(app_root, *, frozen, environ, args):
    if not frozen or '--portable' in args or ISOLATED_CHECKS.intersection(args):
        return app_root
    try:
        info = _read_small_json(app_root / 'BUILD_INFO.json')
    except (OSError, ValueError, RecursionError):
        return app_root
    if not isinstance(info, dict) or info.get('mode') != 'PERSONAL':
        return app_root
    explicit = ROOT_ENV in environ
    root = Path(environ[ROOT_ENV]) if explicit else default_personal_root(environ)
    if root is None:
        return app_root  # No managed installation yet; keep the legacy portable layout.
    if not explicit:
        try:
            root.lstat()
        except FileNotFoundError:
            return app_root
    if not root.is_absolute():
        raise ValueError('personal_store_requires_absolute_path')
    root = Path(os.path.abspath(root))
    if root == app_root or root in app_root.parents or app_root in root.parents:
        raise ValueError('personal_store_overlaps_program')
    validate_store(root)
    return root
