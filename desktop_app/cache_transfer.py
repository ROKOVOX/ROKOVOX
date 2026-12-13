"""Offline ZIP exchange of verified cache pairs within the same game profile."""

from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import shutil
from tempfile import mkstemp
from uuid import uuid4
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from live_e2e.game_profile import validate_game_id

from . import cache_catalog, cache_metadata as annotations, cache_trash as trash, config_storage
from .cache import CacheRequest

MANIFEST = 'cache-archive.json'
MAX_MANIFEST = 32 * 1024**2
MAX_WAV = 128 * 1024**2
SETTINGS = {'stability', 'similarity_boost', 'style', 'use_speaker_boost', 'speed'}
TYPES = {'live', 'voice_preview', 'verified_import'}
ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError,
          RecursionError, EOFError, RuntimeError, BadZipFile, NotImplementedError)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def _decode(raw):
    return config_storage._decode(raw, lambda _: None)


def _hex(value):
    return isinstance(value, str) and trash.KEY.fullmatch(value) is not None


def _sidecar(raw, key):
    data = _decode(raw)
    request = CacheRequest(**data['request'])
    settings = request.voice_settings
    provenance = data.get('provenance', {})
    if (data.get('schema_version') != 1 or type(data['schema_version']) is not int
            or data.get('cache_key') != key or data['request'] != request.identity()
            or request.key() != key or request.provider != 'elevenlabs'
            or request.output_format != 'pcm_24000'
            or not all(isinstance(value, str) and value for value in
                       (request.model, request.voice_id, request.tts_text))
            or any(value is not None and not isinstance(value, str) for value in
                   (request.language_code, request.previous_text, request.persistent_context))
            or request.seed is not None and type(request.seed) is not int
            or not isinstance(settings, dict) or set(settings) - SETTINGS
            or any(type(value) is not bool if field == 'use_speaker_boost'
                   else type(value) not in (int, float) or not math.isfinite(value)
                   for field, value in settings.items())
            or type(data.get('audio_bytes')) is not int or not _hex(data.get('audio_sha256'))
            or type(data.get('duration_s')) not in (int, float) or not math.isfinite(data['duration_s'])
            or not isinstance(provenance, dict)):
        raise ValueError('Invalid cache pair')
    clean = {field: data[field] for field in ('schema_version', 'cache_key', 'request',
                                             'audio_bytes', 'audio_sha256', 'duration_s')}
    clean.update(human_text=request.tts_text, voice_id=request.voice_id, provider=request.provider,
                 model=request.model, voice_settings=settings)
    created = data.get('created_at')
    if isinstance(created, str):
        try:
            datetime.fromisoformat(created)
            clean['created_at'] = created
        except ValueError:
            pass
    kind = provenance.get('type')
    if isinstance(kind, str) and kind in TYPES:
        clean['provenance'] = {'type': kind}
    first, second = data.get('character_id'), provenance.get('character_id')
    character = first or second
    if (isinstance(character, str) and annotations.CHARACTER_ID.fullmatch(character)
            and not (first and second and first != second)):
        clean['character_id'] = character
    return clean


def _read_sidecar(path):
    with path.open('rb') as stream:
        raw = stream.read(cache_catalog.MAX_JSON_BYTES + 1)
    if len(raw) > cache_catalog.MAX_JSON_BYTES:
        raise ValueError('Oversized cache sidecar')
    return raw


def _verify_audio(path, data):
    size = path.stat().st_size
    if size > MAX_WAV or data['audio_bytes'] != size:
        raise ValueError('Invalid WAV size')
    entry = cache_catalog._entry(path, size, 0, data, None)
    cache_catalog.verify_audio(entry, lambda: False)
    return entry.digest


@contextmanager
def _idle(root):
    with trash.maintenance(root):
        if not annotations._LOCK.acquire(blocking=False):
            raise trash.CacheOperationError('Дождитесь завершения записи метаданных кеша.')
        try:
            yield
        finally:
            annotations._LOCK.release()


def _external(root, archive):
    archive = trash._safe(archive)
    if archive.resolve().is_relative_to(root.resolve()):
        raise ValueError('Выберите ZIP за пределами папки данных игры.')
    return archive


def _choices(root, paths):
    if paths is None:
        return sorted(path for store in trash.STORES for path in trash._safe(root / store).glob('*.wav'))
    result = sorted(set(paths))
    if any(path.parent.name not in trash.STORES or path.parent.parent != root
           or path.suffix != '.wav' for path in result):
        raise ValueError('Выбранная запись находится вне активного кеша.')
    return result


def _export_wav(bundle, name, wav, expected):
    digest = sha256()
    with wav.open('rb') as source, bundle.open(name, 'w') as output:
        while chunk := source.read(128 * 1024):
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError('WAV изменился при экспорте. Повторите операцию.')


def export_archive(root, game_id, archive, *, paths=None, include_metadata=True, include_character_links=True):
    with _idle(root):
        archive = _external(root, archive)
        if archive.exists():
            raise ValueError('ZIP с таким именем уже существует.')
        selected = _choices(root, paths)
        metadata = annotations.load(root) if include_metadata else None
        details = None if metadata is None else dict(schema_version=1, tags=[], entries={})
        records, skipped = [], 0
        fd, temporary = mkstemp(dir=archive.parent, prefix='.cache-export-', suffix='.zip')
        os.close(fd)
        temporary = Path(temporary)
        try:
            with ZipFile(temporary, 'w', compression=ZIP_STORED) as bundle:
                for wav in selected:
                    store, key = wav.parent.name, wav.stem
                    trash._safe(wav.parent)
                    wav, sidecar = trash._files(wav.parent, key)
                    try:
                        raw = _read_sidecar(sidecar)
                        data = _sidecar(raw, key)
                        digest = _verify_audio(wav, data)
                    except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError,
                            OverflowError, RecursionError):
                        skipped += 1
                        continue
                    if not include_metadata or not include_character_links:
                        data.pop('character_id', None)
                    clean = _json(data)
                    meta_digest = sha256(clean).hexdigest()
                    _export_wav(bundle, f'{store}/{key}.wav', wav, digest)
                    bundle.writestr(f'{store}/{key}.json', clean)
                    records.append([store, key, digest, meta_digest])
                    if details is not None:
                        row = metadata['entries'].get(annotations.entry_id(wav, sha256(raw).hexdigest()))
                        if row is not None:
                            if not include_character_links:
                                row = dict(row, characters=[])
                            details['entries'][annotations.entry_id(wav, meta_digest)] = row
                if not records:
                    raise ValueError('Нет записей с проверяемыми WAV и ключами кеша.')
                if details is not None:
                    tags = {tag for row in details['entries'].values() for tag in row['tags']}
                    details['tags'] = [tag for tag in metadata['tags'] if paths is None or tag in tags]
                manifest = _json(dict(version=1, game_id=validate_game_id(game_id), records=records,
                                      annotations=details))
                if len(manifest) > MAX_MANIFEST:
                    raise ValueError('Слишком много метаданных для одного архива.')
                bundle.writestr(MANIFEST, manifest)
            trash._move(temporary, archive)
        finally:
            temporary.unlink(missing_ok=True)
    return len(records), skipped


def _manifest(bundle, game_id):
    names = bundle.namelist()
    if len(names) != len(set(names)) or bundle.getinfo(MANIFEST).file_size > MAX_MANIFEST:
        raise ValueError('Некорректный список файлов архива.')
    manifest = _decode(bundle.read(MANIFEST))
    if (set(manifest) != {'version', 'game_id', 'records', 'annotations'}
            or type(manifest['version']) is not int or manifest['version'] != 1
            or manifest['game_id'] != validate_game_id(game_id)):
        raise ValueError('Архив относится к другой игре или использует несовместимый формат.')
    records = manifest['records']
    if not isinstance(records, list) or not records:
        raise ValueError('В архиве нет записей кеша.')
    members, identities, pairs = {MANIFEST}, set(), set()
    for store, key, wav, meta in records:
        if store not in trash.STORES or not all(map(_hex, (key, wav, meta))) or (store, key) in pairs:
            raise ValueError('Некорректный или повторяющийся ключ кеша.')
        pairs.add((store, key))
        members.update(f'{store}/{key}{suffix}' for suffix in trash.SUFFIXES)
        identities.add(f'{store}/{key}/{meta}')
    if set(names) != members:
        raise ValueError('Содержимое ZIP отличается от описи.')
    details = manifest['annotations']
    if details is not None:
        annotations.validate(details)
        if set(details['entries']) - identities:
            raise ValueError('Метаданные относятся к отсутствующей записи.')
    return records, details


def _unpack_pair(bundle, stage, store, key, wav_digest, meta_digest):
    directory = stage / store
    directory.mkdir(exist_ok=True)
    wav, sidecar = trash._files(directory, key)
    meta_member = bundle.getinfo(f'{store}/{sidecar.name}')
    wav_member = bundle.getinfo(f'{store}/{wav.name}')
    if meta_member.file_size > cache_catalog.MAX_JSON_BYTES or wav_member.file_size > MAX_WAV:
        raise ValueError('Файл записи превышает допустимый размер.')
    raw = bundle.read(meta_member)
    data = _sidecar(raw, key)
    if sha256(raw).hexdigest() != meta_digest or raw != _json(data):
        raise ValueError('Не совпадают контрольная сумма или формат метаданных.')
    config_storage._atomic_replace(sidecar, raw)
    with bundle.open(wav_member) as stream, wav.open('xb') as output:
        shutil.copyfileobj(stream, output, 128 * 1024)
        output.flush()
        os.fsync(output.fileno())
    if _verify_audio(wav, data) != wav_digest:
        raise ValueError('Не совпадает контрольная сумма WAV.')
    return wav, sidecar


def _merge_metadata(current, incoming, matches):
    names = {tag.casefold(): tag for tag in current['tags']}
    for tag in incoming['tags']:
        if tag.casefold() not in names:
            names[tag.casefold()] = tag
            current['tags'].append(tag)
    for source, target in matches.items():
        row = incoming['entries'].get(source)
        if row is None:
            continue
        tags = {names[tag.casefold()]: stamp for tag, stamp in row['tags'].items()}
        if target not in current['entries']:
            current['entries'][target] = dict(row, tags=tags)
            continue
        existing = current['entries'][target]
        existing['characters'] = list(dict.fromkeys(existing['characters'] + row['characters']))
        if row.get('speaker_types'):
            existing['speaker_types'] = list(dict.fromkeys(
                existing.get('speaker_types', []) + row['speaker_types']))
        if 'origin' in row:
            existing.setdefault('origin', row['origin'])
        for tag, stamp in tags.items():
            if abs(stamp) > abs(existing['tags'].get(tag, 0)):
                existing['tags'][tag] = stamp
        for flag in ('favorite', 'review'):
            revision = f'{flag}_ns'
            if row[revision] > existing[revision]:
                existing[flag], existing[revision] = row[flag], row[revision]
        for field in ('plays', 'last_used_ns'):
            existing[field] = max(existing[field], row[field])


def _classify(root, state, store, key, digest):
    versions = state['entries'][store].get(key, {})
    if any(identity.split(':')[0] == digest and event[0] in ('trashed', 'purged')
           for identity, event in versions.items()):
        return 'deleted', None
    if any(path.exists() for path in trash._files(trash._dirs(root, store, 'trash')[1], key)):
        return 'conflicts', None
    wav, sidecar = trash._files(trash._safe(root / store), key)
    if not wav.exists() and not sidecar.exists():
        return 'added', None
    try:
        raw = _read_sidecar(sidecar)
        if _verify_audio(wav, _sidecar(raw, key)) == digest:
            return 'identical', sha256(raw).hexdigest()
    except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        pass
    return 'conflicts', None


def _commit(root, stage, state, transaction, pairs, updated):
    metadata = trash._safe(root / annotations.FILENAME)
    mode = 'none'
    if updated is not None:
        mode = 'replace' if metadata.exists() else 'new'
        if mode == 'replace':
            config_storage._atomic_replace(stage / 'metadata.before', metadata.read_bytes())
    if not pairs and mode == 'none':
        return
    for store, _ in pairs:
        trash._safe(root / store).mkdir(exist_ok=True)
    journal = root / trash.JOURNAL
    trash._write(journal, dict(transaction=transaction, action='import', pairs=pairs, metadata=mode))
    try:
        for store, key in pairs:
            for source, destination in zip(trash._files(stage / store, key), trash._files(root / store, key)):
                trash._move(source, destination)
        if updated is not None:
            config_storage._atomic_replace(metadata, updated)
        state['last_transaction'] = transaction
        trash._write(root / trash.LEDGER, state)
    finally:
        trash._recover(root)


def import_archive(root, game_id, archive, *, trust_character_links=True):
    with _idle(root):
        archive = _external(root, archive)
        state = trash.ledger(root)
        transaction = uuid4().hex
        stage = trash.import_stage(root, transaction)
        stage.mkdir()
        counts = dict(added=0, identical=0, conflicts=0, deleted=0)
        try:
            pairs, matches, added_game_keys = [], {}, []
            with ZipFile(archive) as bundle:
                records, incoming = _manifest(bundle, game_id)
                if incoming is not None and not trust_character_links:
                    for row in incoming['entries'].values():
                        row['characters'] = []
                for store, key, digest, meta in records:
                    staged = _unpack_pair(bundle, stage, store, key, digest, meta)
                    kind, existing_meta = _classify(root, state, store, key, digest)
                    counts[kind] += 1
                    if kind == 'added':
                        pairs.append((store, key))
                        existing_meta = meta
                        if not trust_character_links:
                            sidecar = _decode(staged[1].read_bytes())
                            if sidecar.pop('character_id', None) is not None:
                                raw = _json(sidecar)
                                config_storage._atomic_replace(staged[1], raw)
                                existing_meta = sha256(raw).hexdigest()
                        if store == trash.STORES[0]:
                            added_game_keys.append(f'{store}/{key}/{existing_meta}')
                    else:
                        for path in staged:
                            path.unlink()
                    if existing_meta is not None:
                        matches[f'{store}/{key}/{meta}'] = f'{store}/{key}/{existing_meta}'
            updated = None
            if (incoming is not None and matches) or added_game_keys:
                trash._safe(root / annotations.FILENAME)
                current = annotations.load(root)
                before = _json(current)
                if incoming is not None:
                    _merge_metadata(current, incoming, matches)
                for target in added_game_keys:
                    annotations.annotate(current, target, origin={'source': 'import'})
                annotations.validate(current)
                after = _json(current)
                if after != before:
                    updated = after
            _commit(root, stage, state, transaction, pairs, updated)
        finally:
            if not (root / trash.JOURNAL).exists():
                trash.clean_import_stage(root, transaction)
        return counts
