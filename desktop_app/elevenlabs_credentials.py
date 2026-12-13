"""One local credential source for the Windows desktop application."""

import ctypes
from ctypes import wintypes as w
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path

from live_e2e.local_env import load_env


KEY = 'ELEVENLABS_API_KEY'
MAX_KEY_LENGTH = 1024
_GENERIC = 1
_LOCAL_MACHINE = 2
_NOT_FOUND = 1168
_REMOVED = b'\x00'
_PRESENT = b'\x01'


class _Credential(ctypes.Structure):
    _fields_ = [('Flags', w.DWORD), ('Type', w.DWORD), ('TargetName', w.LPWSTR),
                ('Comment', w.LPWSTR), ('LastWritten', w.FILETIME), ('CredentialBlobSize', w.DWORD),
                ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)), ('Persist', w.DWORD),
                ('AttributeCount', w.DWORD), ('Attributes', ctypes.c_void_p),
                ('TargetAlias', w.LPWSTR), ('UserName', w.LPWSTR)]


@lru_cache(maxsize=1)
def _windows():
    api = ctypes.WinDLL('Advapi32.dll', use_last_error=True)
    api.CredReadW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential))]
    api.CredReadW.restype = w.BOOL
    api.CredWriteW.argtypes = [ctypes.POINTER(_Credential), w.DWORD]
    api.CredWriteW.restype = w.BOOL
    api.CredFree.argtypes = [ctypes.c_void_p]
    api.CredFree.restype = None
    return api


def _target(env_path):
    # Managed versions share this path, while portable and isolated installs get their own key.
    file = Path(env_path)
    path = os.path.normcase(str(file.parent.resolve() / file.name))
    return 'ROKOVOX/ElevenLabs/' + sha256(path.encode('utf-8')).hexdigest()


def _read(env_path):
    if os.name != 'nt':
        return None
    api = _windows()
    entry = ctypes.POINTER(_Credential)()
    if not api.CredReadW(_target(env_path), _GENERIC, 0, ctypes.byref(entry)):
        if ctypes.get_last_error() == _NOT_FOUND:
            return None
        raise OSError('elevenlabs_credential_store_unavailable')
    try:
        blob = entry.contents
        if not 1 <= blob.CredentialBlobSize <= MAX_KEY_LENGTH + 1:
            raise OSError('elevenlabs_credential_invalid')
        return ctypes.string_at(blob.CredentialBlob, blob.CredentialBlobSize)
    finally:
        api.CredFree(entry)


def _write(env_path, value):
    if os.name != 'nt':
        raise OSError('elevenlabs_credential_store_unavailable')
    blob = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    entry = _Credential(Type=_GENERIC, TargetName=_target(env_path), CredentialBlobSize=len(value),
                        CredentialBlob=blob, Persist=_LOCAL_MACHINE)
    if not _windows().CredWriteW(ctypes.byref(entry), 0):
        raise OSError('elevenlabs_credential_write_failed')


def _validated(key):
    if not 1 <= len(key) <= MAX_KEY_LENGTH or any(not 33 <= ord(char) <= 126 for char in key):
        raise ValueError('elevenlabs_credential_invalid')
    return key


def save_key(env_path, key):
    _write(env_path, _PRESENT + _validated(key.strip()).encode('ascii'))


def remove_key(env_path):
    # Replace the secret with a removal marker in the same atomic credential write.
    _write(env_path, _REMOVED)


def _override(env_path):
    raw = _read(env_path)
    if raw is None:
        return None
    if raw == _REMOVED:
        return ''
    try:
        if raw.startswith(_PRESENT):
            return _validated(raw[1:].decode('ascii'))
    except ValueError:
        pass
    raise OSError('elevenlabs_credential_invalid')


def effective_key(env_path):
    override = _override(env_path)
    return load_env(env_path).get(KEY, '') if override is None else override


def load_credentials(env_path):
    """Keep the existing account confirmations while replacing only the key."""
    override = _override(env_path)
    env = load_env(env_path)
    if override is not None:
        env.pop(KEY, None)
        if override:
            env[KEY] = override
    return env
