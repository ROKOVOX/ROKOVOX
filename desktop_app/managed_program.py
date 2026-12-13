"""Stable PERSONAL launcher and atomic version pointer (standard library only)."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory

if __package__:
    from .personal_store import ROOT_ENV as DATA_ENV, STORE_SCHEMA, validate_store
    from .single_instance import exclusive_operation
else:  # The installation keeps a standalone copy beside the shortcut.
    from personal_store import ROOT_ENV as DATA_ENV, STORE_SCHEMA, validate_store
    from single_instance import exclusive_operation


POINTER = 'active.json'
PROGRAM_ENV = 'ROKOVOX_PROGRAM_ROOT'
READY_ENV = 'ROKOVOX_STARTUP_READY'
COMMIT = re.compile('[0-9a-f]{40}')
STORE_ID = re.compile('[0-9a-f]{32}')


def read_json(path):
    with path.open('rb') as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError('managed_program_metadata_too_large')
    return json.loads(raw)


def read_pointer(root):
    data = read_json(root / POINTER)
    if (not isinstance(data, dict)
            or set(data) != {'active', 'previous', 'data_root', 'store_id', 'data_schema'}
            or not isinstance(data['active'], str) or not COMMIT.fullmatch(data['active'])
            or (data['previous'] is not None and (not isinstance(data['previous'], str)
                or not COMMIT.fullmatch(data['previous']) or data['previous'] == data['active']))
            or not isinstance(data['data_root'], str) or not Path(data['data_root']).is_absolute()
            or not isinstance(data['store_id'], str) or not STORE_ID.fullmatch(data['store_id'])
            or type(data['data_schema']) is not int or data['data_schema'] != STORE_SCHEMA):
        raise ValueError('invalid_managed_program_pointer')
    return data


def write_pointer(root, data):
    temporary = None
    try:
        with NamedTemporaryFile(dir=root, prefix='.active-', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, root / POINTER)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def version_root(root, commit):
    return root/'versions'/commit


def startup_callback(app_root, user_root, store, environ):
    """Called under the app mutex before the managed build touches user files."""
    root = Path(environ[PROGRAM_ENV])
    if not root.is_absolute():
        raise ValueError('managed_program_requires_absolute_root')
    pointer = read_pointer(root)
    if (version_root(root, pointer['active']) != app_root or Path(pointer['data_root']) != user_root
            or pointer['store_id'] != store['store_id'] or pointer['data_schema'] != store['schema_version']):
        raise ValueError('managed_program_binding_changed')
    ready = Path(environ[READY_ENV])
    if not ready.is_absolute() or ready.name != 'ready':
        raise ValueError('invalid_managed_startup_receipt')

    def acknowledge():
        with ready.open('x', encoding='utf-8') as stream:
            stream.write(pointer['active'])

    return acknowledge


def _run_version(root, pointer):
    with TemporaryDirectory(prefix='rokovox-start-') as directory:
        receipt = Path(directory) / 'ready'
        env = dict(os.environ, **{PROGRAM_ENV:str(root), DATA_ENV:pointer['data_root'], READY_ENV:str(receipt)})
        path = version_root(root, pointer['active'])
        result = subprocess.run([str(path/'ROKOVOX.exe')], cwd=path, env=env, check=False)
        return result.returncode, receipt.is_file()


def launch_managed(root):
    pointer = read_pointer(root)
    try:
        code, started = _run_version(root, pointer)
    except OSError:
        code, started = 1, False
    if started or code == 2 or not pointer['previous']:
        return code  # 2 is the application's existing "already running" result.
    try:
        with exclusive_operation():
            if read_pointer(root) != pointer:
                return code  # Another launcher/updater already resolved the failure.
            store = validate_store(Path(pointer['data_root']))
            if (store['store_id'], store['schema_version']) != (pointer['store_id'], pointer['data_schema']):
                return code
            previous = version_root(root, pointer['previous'])
            if not (previous/'ROKOVOX.exe').is_file():
                return code
            write_pointer(root, {**pointer, 'active':pointer['previous'], 'previous':None})
    except (OSError, ValueError):
        return code
    return _run_version(root, read_pointer(root))[0]


if __name__ == '__main__':
    raise SystemExit(launch_managed(Path(__file__).resolve().parent))
