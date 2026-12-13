"""Publication journal for the files changed by one game profile import."""

from contextlib import contextmanager
from functools import wraps
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
from threading import Lock

from live_e2e.game_profile import GameProfile, validate_game_id
from . import cache_transfer as transfer, cache_trash, config_storage


JOURNAL = 'profile-import.json'
PREFIX = '.profile-import-'
_activity = Lock()
JSON_FILES = frozenset({
    'characters.json', 'config.json', 'subtitle-profile.json', 'dialogue-scheduler.json',
    'voice-profile.json', 'character-playback.json', 'voice-display-names.json',
    'npc-voice-pools.json', 'speaker-review.json', 'cache-metadata.json',
})


@contextmanager
def idle():
    if not _activity.acquire(blocking=False):
        raise BlockingIOError('A voice session or profile import is active')
    try:
        yield
    finally:
        _activity.release()


def session_operation(function):
    @wraps(function)
    def run(*args, **kwargs):
        with idle():
            return function(*args, **kwargs)
    return run


def _file(root, name):
    path = root
    for part in name.split('/'):
        path = cache_trash._safe(path / part)
    return path


def _allowed(name, alias):
    if name in JSON_FILES or name == alias:
        return True
    parts = name.split('/')
    return (len(parts) == 2 and parts[0] in cache_trash.STORES
            and re.fullmatch(r'[0-9a-f]{64}\.(wav|json)', parts[1]) is not None)


def _digest(path):
    return cache_trash._sha(path) if path.is_file() else None


def revision(root, alias, audio, annotations, manifest, games):
    if root is None:
        return sha256(transfer._json([sha256(manifest).hexdigest(), str(Path(games).resolve()) if games else None])).hexdigest()
    names = set(JSON_FILES) | {alias, cache_trash.LEDGER}
    pairs = set(audio) | {entry.rsplit('/', 1)[0] for entry in annotations}
    for pair in pairs:
        names.update(pair + suffix for suffix in cache_trash.SUFFIXES)
    state = [(name, _digest(_file(root, name))) for name in sorted(names)]
    return sha256(transfer._json([sha256(manifest).hexdigest(), str(root.resolve()), state])).hexdigest()


def _copy_replace(source, destination, temporary):
    destination.parent.mkdir(exist_ok=True, parents=True)
    with source.open('rb') as original, temporary.open('wb') as output:
        shutil.copyfileobj(original, output, 128 * 1024)
        output.flush()
        os.fsync(output.fileno())
    os.replace(temporary, destination)


def publish(root, workspace, staged, names, *, new_game):
    """Keep old bytes only for affected files, and install behind the game maintenance lock."""
    records = {}
    for name in sorted(names):
        new = _file(staged, name)
        current = _file(root, name)
        before, after = _digest(current), _digest(new)
        if before == after:
            continue
        with new.open('r+b') as stream:
            os.fsync(stream.fileno())
        if before is not None:
            backup = _file(workspace / 'before', name)
            backup.parent.mkdir(exist_ok=True, parents=True)
            with current.open('rb') as source, backup.open('xb') as output:
                shutil.copyfileobj(source, output, 128 * 1024)
                output.flush()
                os.fsync(output.fileno())
        records[name] = [before, after]
    if not records:
        return 0
    created_stores = sorted({name.split('/')[0] for name in records if '/' in name
                             and not (root / name.split('/')[0]).exists()})
    journal = dict(version=1, game_id=root.name, state='publishing', new_game=new_game, records=records,
                   created_stores=created_stores)
    config_storage._atomic_replace(workspace / JOURNAL, transfer._json(journal))
    try:
        if new_game:
            staged.rename(root)
        else:
            for name in records:
                destination = _file(root, name)
                destination.parent.mkdir(exist_ok=True, parents=True)
                os.replace(_file(staged, name), destination)
        journal['state'] = 'committed'
        config_storage._atomic_replace(workspace / JOURNAL, transfer._json(journal))
    except Exception:
        _recover_one(root.parent, workspace)
        raise
    return len(records)


def _recover_one(games, workspace):
    journal = transfer._decode(cache_trash._safe(workspace / JOURNAL).read_bytes())
    game_id = validate_game_id(journal['game_id'])
    if Path(game_id).is_reserved() or journal['version'] != 1 or journal['state'] not in {'publishing', 'committed'}:
        raise ValueError('Invalid profile import journal')
    root = cache_trash._safe(games / game_id)
    alias = GameProfile(game_id, root / 'characters.json').alias_filename
    records = journal['records']
    stores = journal['created_stores']
    if not isinstance(stores, list) or set(stores) - set(cache_trash.STORES):
        raise ValueError('Invalid import journal cache stores')
    for name, (before, after) in records.items():
        if (not _allowed(name, alias) or not transfer._hex(after)
                or before is not None and not transfer._hex(before)):
            raise ValueError('Invalid import journal file')
    if journal['state'] == 'committed':
        return
    # Validate everything before any rollback. Later user changes must win over the journal.
    for name, (before, after) in records.items():
        if (_digest(_file(root, name)) not in (before, after)
                or before is not None and _digest(_file(workspace / 'before', name)) != before):
            raise ValueError('Profile changed after interrupted import')
    for name, (before, _) in records.items():
        destination = _file(root, name)
        if _digest(destination) == before:
            continue
        if before is None:
            destination.unlink()
        else:
            _copy_replace(_file(workspace / 'before', name), destination, workspace / 'restore.tmp')
    for store in stores:
        folder = _file(root, store)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if journal['new_game'] and root.is_dir() and not any(root.iterdir()):
        root.rmdir()
    (workspace / JOURNAL).unlink()


def workspace_root(games):
    # Keep backups beside the profile tree so the packaging inventory only sees actual games.
    return cache_trash._safe(cache_trash._safe(games.parent) / '.profile-imports')


def journals(games):
    for path in workspace_root(games).glob(PREFIX + '*'):
        if cache_trash.TRANSACTION.fullmatch(path.name.removeprefix(PREFIX)):
            workspace = cache_trash._safe(path)
            if cache_trash._safe(workspace / JOURNAL).is_file():
                yield workspace


def recover(games):
    """Restore an interrupted publication before opening a game."""
    games = cache_trash._safe(Path(games))
    for workspace in journals(games):
        _recover_one(games, workspace)


def pending(games):
    return any(transfer._decode((workspace / JOURNAL).read_bytes()).get('state') != 'committed'
               for workspace in journals(games))
