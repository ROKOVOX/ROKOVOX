"""Atomic config file storage, with explicit recovery and safe error messages."""
import json
import os
import tempfile
import threading
import uuid
from pathlib import Path

_LOCK = threading.RLock()


class ConfigReadError(ValueError):
    def __init__(self, reason, backup_status):
        self.reason = reason
        self.backup_status = backup_status
        primary = {'missing': 'Файл настроек отсутствует.',
                   'invalid': 'Файл настроек повреждён или содержит недопустимые значения.',
                   'unreadable': 'Не удалось прочитать файл настроек.'}[reason]
        backup = {'valid': 'Найдена проверенная резервная копия.',
                  'missing': 'Резервная копия отсутствует.',
                  'invalid': 'Резервная копия также повреждена или недопустима.',
                  'unreadable': 'Не удалось прочитать резервную копию.'}[backup_status]
        super().__init__(primary+' '+backup+' Автоматический сброс настроек не выполнялся.')


class ConfigWriteError(OSError):
    def __init__(self):
        super().__init__('Не удалось безопасно сохранить настройки. Предыдущий файл не заменён. Проверьте доступ к папке и свободное место.')


def backup_path(path):
    path = Path(path)
    return path.with_name(path.name+'.bak')


def _decode(raw, validate):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('duplicate_config_key')
            result[key] = value
        return result
    def invalid_constant(value):
        raise ValueError('non_finite_config_number')
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                       parse_constant=invalid_constant)
    if not isinstance(value, dict):
        raise ValueError('config_must_be_object')
    validate(value)
    return value


def _inspect(path, validate):
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return 'missing', None
    except OSError:
        return 'unreadable', None
    try:
        _decode(raw, validate)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return 'invalid', raw
    return 'valid', raw


def _atomic_replace(path, raw):
    """Same-directory staging; no truncation of the destination before replace."""
    temporary = None
    try:
        fd, name = tempfile.mkstemp(prefix='.'+path.name+'-', suffix='.tmp', dir=path.parent)
        temporary = Path(name)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass  # A leftover staging file must never become the config.


def read(path, validate):
    with _LOCK:
        status, raw = _inspect(path, validate)
        if status != 'valid':
            backup, _ = _inspect(backup_path(path), validate)
            raise ConfigReadError(status, backup) from None
        return _decode(raw, validate)


def save(path, value, validate):
    path = Path(path)
    # Validate the exact serialized candidate before any file is touched.
    raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
    _decode(raw, validate)
    with _LOCK:
        status, previous = _inspect(path, validate)
        if status not in ('valid', 'missing'):
            backup, _ = _inspect(backup_path(path), validate)
            raise ConfigReadError(status, backup) from None
        try:
            if status == 'valid':
                _atomic_replace(backup_path(path), previous)
            _atomic_replace(path, raw)
        except OSError:
            raise ConfigWriteError() from None


def recover(path, validate):
    """Called only after explicit user confirmation. Never replace the backup."""
    path = Path(path)
    with _LOCK:
        status, damaged = _inspect(path, validate)
        backup_status, raw = _inspect(backup_path(path), validate)
        if status == 'valid':
            raise ValueError('Рабочие настройки исправны. Восстановление не требуется.')
        if status == 'unreadable' or backup_status != 'valid':
            raise ConfigReadError(status, backup_status) from None
        try:
            if damaged is not None:
                evidence = path.with_name(path.name+'.damaged-'+uuid.uuid4().hex)
                _atomic_replace(evidence, damaged)
            _atomic_replace(path, raw)
        except OSError:
            raise ConfigWriteError() from None
        return _decode(raw, validate)
