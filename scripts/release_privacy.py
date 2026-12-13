"""Content checks for the Windows portable package. Inputs are read-only."""

from functools import lru_cache
import io
import json
import marshal
from pathlib import PurePosixPath
import re
from types import CodeType
import zipfile


class ReleaseError(ValueError):
    pass


def fail(reason):
    raise ReleaseError(reason)


# Avoid OpenSSL/C++ identifiers and Qt's bare PEM delimiters.
SECRET = re.compile(
    rb'(?<![A-Za-z0-9_])(?:(?:sk_|sk-|gh[pousr]_)[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})(?![A-Za-z0-9_])|'
    rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----\r?\n[A-Za-z0-9+/=\r\n]{32,}'
    rb'-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----'
)
SECRET_PREFIXES = ('sk_', 'sk-', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'github_pat_', '-----BEGIN ')
SENSITIVE = {'api_key', 'elevenlabs_api_key', 'token', 'access_token', 'password', 'authorization', 'secret'}
VOICE_FIELDS = {'voice_id', 'primary_voice_id', 'backup_voice_id', 'observed_voice', 'selected_voice_id'}
VOICE_MAPS = {'by_voice_id', 'by_voice', 'per_voice', 'voice_statistics'}
AUDIO = re.compile(rb'(?:RIFF|RF64|RIFX)....WAVE(?:fmt |ds64|JUNK|LIST)', re.DOTALL)
PRIVATE_DIRS = {'_private', 'output', 'logs', 'samples', 'test-assets', 'profiles', 'tts-cache', 'voice-preview-cache', 'cache-trash', 'character-portraits'}
PRIVATE_FILES = {'speaker-review.json', 'speaker_aliases_gta6_ru.json', 'character-playback.json',
                 'voice-display-names.json', 'cache-deletions.json', '.cache-transaction.json', 'cache-metadata.json',
                 'hidden-character-cards.json', 'characters.before-voice-profile.json', 'voice-profile.backup.json'}
PRIVATE_SUFFIXES = {'.wav', '.pcm', '.srt', '.mp4', '.mkv', '.webm', '.jsonl', '.bak', '.tmp', '.log', '.7z', '.rar', '.gz', '.tar'}
MAX_ZIP_MEMBER = 16 * 1024 * 1024
MAX_ZIP_TOTAL = 64 * 1024 * 1024
MAX_ZIP_DEPTH = 3


def private_json_values(value):
    """Reference identifiers and credentials, including private diagnostic metadata."""
    if isinstance(value, dict):
        for key, child in value.items():
            field = key.casefold()
            if isinstance(child, str):
                if field in VOICE_FIELDS or (field == 'voice' and len(child) >= 12):
                    if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', child):
                        yield child
                if field in SENSITIVE and child.strip():
                    yield child
                match = re.match(r'^[a-z][a-z0-9+.-]*://([^\s/@]+)@', child, re.IGNORECASE)
                if match:
                    yield match[1]
            if field in VOICE_MAPS and isinstance(child, dict):
                yield from (key for key in child if re.fullmatch(r'[A-Za-z0-9_-]{12,128}', key))
            yield from private_json_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from private_json_values(child)


@lru_cache(maxsize=1)
def reference_patterns(known):
    patterns = []
    for value in known:
        decoded = value.decode('utf-8')
        for encoding in ('utf-8', 'utf-16-le', 'utf-16-be'):
            encoded = decoded.encode(encoding)
            # Short IDs are meaningful in structured fields but commonly occur
            # inside unrelated words or bytes in compiled dependencies.
            if len(decoded) >= 8:
                patterns.append(encoded)
    return tuple(sorted(set(patterns)))


@lru_cache(maxsize=2)
def wide_secret_pattern(encoding):
    return re.compile(b'|'.join(re.escape(prefix.encode(encoding)) for prefix in SECRET_PREFIXES))


def has_private_content(raw, known):
    if SECRET.search(raw) or any(value in raw for value in reference_patterns(frozenset(known))):
        return True
    for encoding in ('utf-16-le', 'utf-16-be'):
        for marker in wide_secret_pattern(encoding).finditer(raw):
            # Tokens in a PE resource need not start at an even file offset.
            start = marker.start()-2 if marker.start() >= 2 else marker.start()
            segment = raw[start:marker.start()+16384]
            if len(segment) % 2:
                segment = segment[:-1]
            if SECRET.search(segment.decode(encoding, errors='replace').encode('utf-8')):
                return True
    return False


def check_content(raw, known, context=''):
    if has_private_content(raw, known):
        fail('forbidden_private_value_in_clean_payload' + ('; file='+context if context else ''))


def check_name(name, known, *, module=False):
    # Reject arbitrary member paths before they can be used in error output.
    path = PurePosixPath(name)
    if (path.is_absolute() or '\\' in name or ':' in name or '..' in path.parts
            or any(ord(c) < 32 for c in name) or has_private_content(name.encode(), known)):
        fail('unsafe_clean_payload_name')
    if module:
        return
    lower = path.name.casefold()
    if (any(part.casefold() in PRIVATE_DIRS for part in path.parts)
            or lower in PRIVATE_FILES or lower.startswith(('.env', 'tts-credit-holds'))
            or path.suffix.casefold() in PRIVATE_SUFFIXES):
        fail('private_or_test_payload_file')


def inspect_blob(raw, known, context):
    check_content(raw, known, context)
    for match in AUDIO.finditer(raw):
        start = match.start()
        endian = 'big' if raw[start:start+4] == b'RIFX' else 'little'
        size = int.from_bytes(raw[start+4:start+8], endian)
        if 36 <= size <= len(raw)-start-8 or raw[start:start+8] == b'RF64\xff\xff\xff\xff':
            fail('audio_in_clean_payload; file='+context)
    stripped = raw.lstrip()
    if (stripped[:1] in (b'{', b'[') or
            raw.startswith((b'\xef\xbb\xbf', b'\xff\xfe', b'\xfe\xff', b'\x00{', b'\x00['))):
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            return
        details = value.get('owner_character_details') if isinstance(value, dict) else None
        if isinstance(details, dict) and any(isinstance(row, dict) and row.get('description')
                                             for row in details.values()):
            fail('personal_fields_in_clean_payload; file='+context)
        if (isinstance(value, dict) and value.keys() == {'schema_version', 'tags', 'entries'}
                and isinstance(value['tags'], list) and isinstance(value['entries'], dict)):
            fail('personal_fields_in_clean_payload; file='+context)
        if any(private_json_values(value)):
            fail('personal_fields_in_clean_payload; file='+context)
        # Decode JSON escapes and scan values and keys as they would be used.
        check_content(json.dumps(value, ensure_ascii=False).encode('utf-8'), known, context)


def inspect_code(value, known, context):
    """Inspect decoded Python constants as well as the serialized module."""
    if isinstance(value, CodeType):
        inspect_code(value.co_consts, known, context)
    elif isinstance(value, (tuple, frozenset)):
        for item in value:
            inspect_code(item, known, context)
    elif isinstance(value, str):
        encoded = value.encode('utf-8', errors='surrogatepass')
        if encoded in known:
            fail('forbidden_private_value_in_clean_payload; file='+context)
        inspect_blob(encoded, known, context)
    elif isinstance(value, bytes):
        inspect_blob(value, known, context)
        if value.startswith(b'PK\x03\x04') and zipfile.is_zipfile(io.BytesIO(value)):
            inspect_zip(io.BytesIO(value), known, context)
            fail('unexpected_embedded_runtime_zip')


def inspect_zip(source, known, context, depth=0, remaining=None):
    if depth >= MAX_ZIP_DEPTH:
        fail('runtime_zip_nesting_limit')
    if remaining is None:
        remaining = [MAX_ZIP_TOTAL]
    with zipfile.ZipFile(source) as archive:
        seen = set()
        for entry in archive.infolist():
            check_name(entry.filename, known)
            normalized = entry.filename.casefold().rstrip('/')
            if normalized in seen:
                fail('duplicate_runtime_zip_member')
            seen.add(normalized)
            if entry.is_dir():
                continue
            if entry.file_size > MAX_ZIP_MEMBER or entry.file_size > remaining[0]:
                fail('runtime_zip_member_too_large')
            remaining[0] -= entry.file_size
            raw = archive.read(entry)
            member = context+'/'+entry.filename
            inspect_blob(raw, known, member)
            if zipfile.is_zipfile(io.BytesIO(raw)):
                inspect_zip(io.BytesIO(raw), known, member, depth+1, remaining)
                fail('unexpected_nested_runtime_zip')
            if not entry.filename.endswith(('.pyc', '.py')):
                fail('unexpected_runtime_zip_member')
            if entry.filename.endswith('.pyc'):
                code = marshal.loads(raw[16:])  # PEP 552 header for the build's Python version.
                if not isinstance(code, CodeType):
                    fail('invalid_runtime_zip_bytecode')
                inspect_code(code, known, member)
