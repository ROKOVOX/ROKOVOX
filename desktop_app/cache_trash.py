"""Recoverable pair moves and per-game records of deliberate cache removal."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from threading import Lock
from time import time_ns
from uuid import uuid4

from .config_storage import _atomic_replace, read

STORES = ('tts-cache', 'voice-preview-cache')
TRASH = 'cache-trash'
LEDGER = 'cache-deletions.json'
JOURNAL = '.cache-transaction.json'
PURGE = '.purge'
SUFFIXES = ('.wav', '.json')
KEY = re.compile('[0-9a-f]{64}')
IDENTITY = re.compile('[0-9a-f]{64}:[0-9a-f]{64}')
TRANSACTION = re.compile('[0-9a-f]{32}')
STATES = {'trash': 'trashed', 'restore': 'restored', 'purge': 'purged', 'purge_active': 'purged'}
PURGE_ACTIONS = {'purge', 'purge_active'}
NO_SIDECAR = '0' * 64
_io = Lock()


class CacheOperationError(Exception):
    pass


def _matches(pattern, value):
    return isinstance(value, str) and bool(pattern.fullmatch(value))


def _valid_ledger(value):
    if (set(value) != {'schema_version', 'last_transaction', 'entries'}
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or not _matches(TRANSACTION, value['last_transaction'])
            or set(value['entries']) != set(STORES)):
        raise ValueError('Invalid cache deletion ledger')
    for records in value['entries'].values():
        for key, versions in records.items():
            if not _matches(KEY, key) or not versions:
                raise ValueError('Invalid cache key')
            for identity, event in versions.items():
                if (not _matches(IDENTITY, identity) or not isinstance(event, list) or len(event) != 2
                        or event[0] not in STATES.values() or type(event[1]) is not int or event[1] < 1):
                    raise ValueError('Invalid cache deletion record')


def _valid_journal(value):
    importing = value.get('action') == 'import'
    direct_purge = value.get('action') == 'purge_active'
    extra = {'metadata'} if importing else {'wav_only'} if direct_purge else set()
    if (set(value) != {'transaction', 'action', 'pairs'} | extra
            or not _matches(TRANSACTION, value['transaction'])
            or not isinstance(value['pairs'], list)
            or (value['metadata'] not in ('none', 'new', 'replace') if importing
                else value['action'] not in STATES or not value['pairs'])):
        raise ValueError('Invalid cache transaction')
    seen = set()
    for item in value['pairs']:
        if (not isinstance(item, list) or len(item) != 2 or item[0] not in STORES
                or not _matches(KEY, item[1]) or tuple(item) in seen):
            raise ValueError('Invalid cache transaction pair')
        seen.add(tuple(item))
    if direct_purge:
        wav_only = value['wav_only']
        if (not isinstance(wav_only, list) or any(not isinstance(item, list) or tuple(item) not in seen
                                                  for item in wav_only)):
            raise ValueError('Invalid cache transaction WAV list')


def _safe(path):
    if path.is_symlink() or path.is_junction():
        raise CacheOperationError('Ссылки и точки соединения в кеше не поддерживаются.')
    return path


def _read_optional(path, validate):
    _safe(path)
    return read(path, validate) if path.exists() else None


def ledger(root):
    value = _read_optional(root / LEDGER, _valid_ledger)
    return value or {'schema_version': 1, 'last_transaction': None,
                     'entries': {store: {} for store in STORES}}


def _write(path, value):
    _atomic_replace(_safe(path), json.dumps(value, separators=(',', ':')).encode('utf8'))


def _dirs(root, store, action):
    active = _safe(root / store)
    trash = _safe(_safe(root / TRASH) / store)
    if action in PURGE_ACTIONS:
        return (trash if action == 'purge' else active), _safe(_safe(root / PURGE) / store)
    return (active, trash) if action == 'trash' else (trash, active)


def _files(directory, key):
    return tuple(_safe(directory / (key + suffix)) for suffix in SUFFIXES)


def _move(source, destination):
    # Windows rename will fail if a concurrent process has created the destination.
    if os.name == 'nt':
        source.rename(destination)
    else:
        os.link(source, destination)
        source.unlink()


def _rollback(source, destination):
    if destination.exists():
        if not source.exists():
            _move(destination, source)
        elif source.samefile(destination):
            destination.unlink()  # A POSIX move stopped between link and unlink.
        else:
            raise CacheOperationError('Не удалось откатить перенос: файл уже существует.')
    elif not source.is_file():
        raise CacheOperationError('Не удалось найти файл незавершённого переноса.')


def import_stage(root, transaction):
    return _safe(root / ('.cache-import-' + transaction))


def clean_import_stage(root, transaction):
    stage = import_stage(root, transaction)
    if stage.is_dir() and stage.resolve().parent == root.resolve():
        shutil.rmtree(stage, ignore_errors=True)


def _recover_import(root, journal, committed):
    from .cache_metadata import FILENAME

    if committed:
        return
    stage = import_stage(root, journal['transaction'])
    for store, key in journal['pairs']:
        for before, after in zip(_files(_safe(stage / store), key), _files(_safe(root / store), key)):
            _rollback(before, after)
    metadata = _safe(root / FILENAME)
    if journal['metadata'] == 'replace':
        _atomic_replace(metadata, _safe(stage / 'metadata.before').read_bytes())
    elif journal['metadata'] == 'new':
        metadata.unlink(missing_ok=True)


def _recover(root):
    _safe(root)
    journal = _read_optional(root / JOURNAL, _valid_journal)
    if journal is None:
        return
    committed = ledger(root)['last_transaction'] == journal['transaction']
    if journal['action'] == 'import':
        _recover_import(root, journal, committed)
        (root / JOURNAL).unlink()
        clean_import_stage(root, journal['transaction'])
        return
    wav_only = {tuple(item) for item in journal.get('wav_only', ())}
    for store, key in journal['pairs']:
        source, dest = _dirs(root, store, journal['action'])
        before_files, after_files = _files(source, key), _files(dest, key)
        if (store, key) in wav_only:
            before_files, after_files = before_files[:1], after_files[:1]
        for before, after in zip(before_files, after_files):
            if not committed:
                _rollback(before, after)
            elif journal['action'] in PURGE_ACTIONS:
                after.unlink(missing_ok=True)
    (root / JOURNAL).unlink()


def recover(root):
    with _io:
        try:
            _recover(root)
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            raise CacheOperationError('Не удалось восстановить незавершённую операцию с кешем.') from exc


@contextmanager
def cache_write(directory):
    with _io:
        if directory.name in STORES and (directory.parent / JOURNAL).exists():
            raise CacheOperationError('Завершите восстановление кеша перед записью.')
        yield


def ensure_idle(root):
    _safe(root)
    for store in STORES:
        if any(_safe(root / store).glob('*.tmp')):
            raise CacheOperationError('В кеше есть незавершённая запись.')
    if _safe(root / JOURNAL).exists():
        raise CacheOperationError('В кеше есть незавершённый перенос.')


def _sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


@contextmanager
def maintenance(root):
    if not _io.acquire(blocking=False):
        raise CacheOperationError('Дождитесь завершения записи кеша.')
    try:
        ensure_idle(root)
        yield
    finally:
        _io.release()


def operate(root, action, paths):
    """Preflight the entire selection and commit its pair moves as one operation."""
    if not _io.acquire(blocking=False):
        raise CacheOperationError('Дождитесь завершения записи кеша.')
    try:
        if action not in STATES:
            raise CacheOperationError('Неизвестная операция с кешем.')
        _recover(root)
        ensure_idle(root)
        state = ledger(root)
        transaction = uuid4().hex
        journal = dict(transaction=transaction, action=action, pairs=[])
        if action == 'purge_active':
            journal['wav_only'] = []
        changes = []
        for path in dict.fromkeys(paths):
            store, key = path.parent.name, path.stem
            if store not in STORES or path.suffix != '.wav' or not _matches(KEY, key):
                raise CacheOperationError('Выбрана запись с неподдерживаемым именем.')
            source, dest = _dirs(root, store, action)
            if path.parent != source:
                raise CacheOperationError('Запись находится вне выбранного каталога кеша.')
            before, after = _files(source, key), _files(dest, key)
            wav_only = action == 'purge_active' and not before[1].exists()
            if wav_only:
                journal['wav_only'].append([store, key])
                before, after = before[:1], after[:1]
            if any(not item.is_file() for item in before):
                raise CacheOperationError('Для операции нужны оба файла записи: WAV и JSON.')
            if any(item.exists() for item in after):
                raise CacheOperationError('В месте назначения уже есть WAV или JSON. Файлы сохранены.')
            hashes = list(map(_sha, before))
            identity = ':'.join([hashes[0], NO_SIDECAR if wav_only else hashes[1]])
            versions = state['entries'][store].setdefault(key, {})
            previous = versions.get(identity)
            if action in ('restore', 'purge') and (previous is None or previous[0] != 'trashed'):
                raise CacheOperationError('Не найдена запись о переносе этой пары в корзину.')
            if action == 'purge_active' and previous is not None and previous[0] == 'trashed':
                raise CacheOperationError('Такая же запись есть в корзине. Сначала разрешите конфликт в корзине.')
            stamp = max(time_ns(), max((event[1] for event in versions.values()), default=0) + 1)
            versions[identity] = [STATES[action], stamp]
            journal['pairs'].append([store, key])
            dest.mkdir(parents=True, exist_ok=True)
            changes.extend(zip(before, after))
        if not changes:
            return 0
        _write(root / JOURNAL, journal)
        try:
            for before, after in changes:
                _move(before, after)
            state['last_transaction'] = transaction
            _write(root / LEDGER, state)
        finally:
            _recover(root)
        return len(journal['pairs'])
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise CacheOperationError('Операция с кешем не завершена. Проверьте доступ к файлам и свободное место.') from exc
    finally:
        _io.release()
