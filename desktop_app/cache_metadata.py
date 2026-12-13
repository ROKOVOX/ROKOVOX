"""Per-game annotations and asynchronous playback history for exact WAV pairs."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from queue import Empty, SimpleQueue
import re
from threading import Lock, Thread
from time import monotonic, time_ns

from . import cache_trash, config_storage

FILENAME = 'cache-metadata.json'
CHARACTER_ID = re.compile(r'[a-z][a-z0-9_]{0,79}')
_LOCK = Lock()
_HEX = re.compile(r'[0-9a-f]{64}')
_FIELDS = {'characters', 'tags', 'favorite', 'favorite_ns', 'review', 'review_ns', 'plays', 'last_used_ns'}
_OPTIONAL_FIELDS = {'speaker_types', 'origin'}
SPEAKER_TYPES = {'named', 'anonymous_npc', 'unknown'}
ORIGIN_SOURCES = {'turbo_one_shot', 'turbo_persistent', 'flash', 'import'}
_SESSION_ID = re.compile(r'\d{8}-\d{6}-\d{6}-[0-9a-f]{8}')


@contextmanager
def idle_writer():
    if not _LOCK.acquire(blocking=False):
        raise cache_trash.CacheOperationError('Дождитесь завершения записи метаданных кеша.')
    try:
        yield
    finally:
        _LOCK.release()


def entry_id(path, digest=None):
    if (path.parent.name not in cache_trash.STORES or path.suffix != '.wav'
            or not _HEX.fullmatch(path.stem)):
        return None
    if digest is None:
        meta = path.with_suffix('.json')
        if meta.is_symlink() or not meta.is_file():
            return None
        digest = hashlib.sha256(meta.read_bytes()).hexdigest()
    return f'{path.parent.name}/{path.stem}/{digest}'


def tag_name(value):
    value = value.strip()
    if not 1 <= len(value) <= 80 or not value.isprintable():
        raise ValueError('Введите название тега длиной от 1 до 80 символов.')
    return value


def validate(data):
    if (set(data) != {'schema_version', 'tags', 'entries'} or type(data['schema_version']) is not int
            or data['schema_version'] != 1 or not isinstance(data['tags'], list)
            or not isinstance(data['entries'], dict)):
        raise ValueError('Invalid cache metadata')
    tags = set(data['tags'])
    if (any(tag_name(tag) != tag for tag in tags)
            or len({tag.casefold() for tag in tags}) != len(data['tags'])):
        raise ValueError('Invalid cache tags')
    for key, row in data['entries'].items():
        store, wav, digest = key.split('/')
        if (store not in cache_trash.STORES or not _HEX.fullmatch(wav) or not _HEX.fullmatch(digest)
                or not isinstance(row, dict) or not _FIELDS <= row.keys() <= _FIELDS | _OPTIONAL_FIELDS
                or not isinstance(row['characters'], list) or not isinstance(row['tags'], dict)
                or not all(CHARACTER_ID.fullmatch(label) for label in row['characters'])
                or set(row['tags']) - tags
                or any(type(stamp) is not int or not stamp for stamp in row['tags'].values())
                or any(type(row[k]) is not bool for k in ('favorite', 'review'))
                or any(type(row[k]) is not int or row[k] < 0 for k in ('plays', 'last_used_ns', 'favorite_ns', 'review_ns'))
                or row['last_used_ns'] >= 253370764800 * 10**9
                or bool(row['plays']) != bool(row['last_used_ns'])):
            raise ValueError('Invalid cache metadata record')
        types = row.get('speaker_types', [])
        if (not isinstance(types, list) or not all(isinstance(t, str) and t in SPEAKER_TYPES for t in types)
                or len(set(types)) != len(types)):
            raise ValueError('Invalid cache speaker types')
        if 'origin' in row:
            origin = row['origin']
            if (not isinstance(origin, dict) or set(origin) - {'source', 'session_id'}
                    or not isinstance(origin.get('source'), str) or origin['source'] not in ORIGIN_SOURCES
                    or ('session_id' in origin and (not isinstance(origin['session_id'], str)
                                                   or not _SESSION_ID.fullmatch(origin['session_id'])))):
                raise ValueError('Invalid cache origin')


def load(root):
    path = root / FILENAME
    if path.is_symlink():
        raise ValueError('Invalid cache metadata path')
    try:
        return config_storage.read(path, validate)
    except config_storage.ConfigReadError as exc:
        if exc.reason != 'missing':
            raise
        return dict(schema_version=1, tags=[], entries={})


def purged_keys(receipts):
    return {f'{store}/{key}/{identity.split(":")[1]}'
            for store, keys in receipts.items() for key, versions in keys.items()
            for identity, record in versions.items() if record[0] == 'purged'}


def edit(root, change):
    with _LOCK:
        data = load(root)
        if change(data):
            validate(data)
            path = root / FILENAME
            config_storage._atomic_replace(path, json.dumps(
                data, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))


def create_tag(data, name):
    value = tag_name(name)
    if any(existing.casefold() == value.casefold() for existing in data['tags']):
        raise ValueError('Тег с таким названием уже есть.')
    data['tags'].append(value)
    return True


def assigned_tags(row):
    return tuple(tag for tag, stamp in row.get('tags', {}).items() if stamp > 0)


def annotate(data, key, *, character=None, speaker_type=None, origin=None, tag=None,
             remove_tag=False, flag=None, played_at=0):
    if key is None:
        return False
    if tag is not None and tag not in data['tags']:
        raise ValueError('Тег отсутствует.')
    row = data['entries'].get(key)
    if row is None:
        row = dict(characters=[], tags={}, favorite=False, favorite_ns=0, review=False, review_ns=0,
                   plays=0, last_used_ns=0)
    changed = False
    if character and CHARACTER_ID.fullmatch(character) and character not in row['characters']:
        row['characters'].append(character)
        changed = True
    if speaker_type and speaker_type not in row.get('speaker_types', ()):
        row.setdefault('speaker_types', []).append(speaker_type)
        changed = True
    if origin is not None and 'origin' not in row:
        row['origin'] = origin
        changed = True
    if tag is not None:
        previous = row['tags'].get(tag, 0)
        if (previous > 0) == remove_tag:
            # A negative timestamp preserves an intentional removal for PERSONAL preflight.
            revision = max(time_ns(), abs(previous) + 1)
            row['tags'][tag] = -revision if remove_tag else revision
            changed = True
    if flag is not None:
        name, value = flag
        if row[name] != value:
            row[name] = value
            revision_field = f'{name}_ns'
            row[revision_field] = max(time_ns(), row[revision_field] + 1)
            changed = True
    if played_at:
        row['plays'] += 1
        row['last_used_ns'] = max(played_at, row['last_used_ns'])
        changed = True
    if changed:
        data['entries'][key] = row
    return changed


def prune(root):
    removed = purged_keys(cache_trash.ledger(root)['entries'])

    def change(data):
        selected = removed.intersection(data['entries'])
        for key in selected:
            del data['entries'][key]
        return bool(selected)

    if removed:
        edit(root, change)


def record_preview(root, path, character, played_at):
    if played_at:
        edit(root, lambda data: annotate(data, entry_id(path), character=character, played_at=played_at))


def display_time(stamp):
    return datetime.fromtimestamp(stamp / 1e9, timezone.utc).astimezone().strftime('%d.%m.%Y %H:%M')


class UsageWriter:
    """Queue from synthesis and Scheduler. Resolve pair identities and write on one worker."""

    def __init__(self, root, tag, *, session_id=None):
        self.root, self.tag, self.session_id = root, tag, session_id
        self.queue = SimpleQueue()
        self.failed = False
        self.thread = Thread(target=self._run, name='cache-metadata', daemon=True)
        self.thread.start()

    def stored(self, job, path, character, *, speaker_type=None, source=None):
        self.queue.put((job, path, (character, speaker_type, source)))

    def played(self, job):
        self.queue.put((job, None, time_ns()))

    def close(self):
        self.queue.put(None)
        self.thread.join(5)
        return not self.thread.is_alive() and not self.failed

    def _apply(self, batch):
        updates = []
        for job, path, value in batch:
            character = speaker_type = source = None
            if path is None:
                if not getattr(job, '_cache_played_at', 0):
                    job._cache_played_at = value
            else:
                job._cache_entry_id = entry_id(path)
                character, speaker_type, source = value
            key = getattr(job, '_cache_entry_id', None)
            if not key:
                continue
            played_at = 0 if getattr(job, '_cache_play_counted', False) else getattr(job, '_cache_played_at', 0)
            if played_at or path is not None:
                updates.append((key, character, speaker_type, source, path is not None, played_at))
            if played_at:
                job._cache_play_counted = True

        def change(data):
            tag = self.tag if self.tag in data['tags'] else None
            dirty = False
            for key, character, speaker_type, source, stored, played_at in updates:
                origin = dict(source=source) if source else None
                if origin is not None and self.session_id is not None:
                    origin['session_id'] = self.session_id
                dirty |= annotate(data, key, character=character, speaker_type=speaker_type, origin=origin,
                                  tag=tag if stored else None, played_at=played_at)
            return dirty

        if updates:
            edit(self.root, change)

    def _run(self):
        while (item := self.queue.get()) is not None:
            batch = [item]
            deadline = monotonic() + 1
            while len(batch) < 128:
                try:
                    item = self.queue.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    break
                if item is None:
                    break
                batch.append(item)
            try:
                self._apply(batch)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
                self.failed = True
            if item is None:
                break
