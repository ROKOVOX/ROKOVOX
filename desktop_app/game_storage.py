"""Publish per-game data without changing the previous installation layout."""

from dataclasses import replace
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import RLock
from uuid import uuid4

from live_e2e.game_profile import GameProfile, UNCONFIGURED, validate_game_id
from . import cache_metadata, cache_trash, config_storage


LEGACY_GAME = 'gtavi'
CONFIG_NAME = 'config.json'
ACTIVE_GAME = 'active-game.json'
SHARED_KEYS = frozenset({'audio_output_device', 'audio_output_hostapi'})
_LEGACY_FILES = (
    'characters.json', 'characters.*.json', 'characters.json.*',
    'voice-profile.json', 'voice-profile.*.json', 'voice-profile.json.*',
    'speaker-review.json*', 'speaker-aliases.json*', 'speaker_aliases_*.json*',
    'npc-voice-pools.json*', 'voice-display-names.json*', 'character-playback.json*',
    'hidden-character-cards.json*',
    'subtitle-profile.json*', 'dialogue-scheduler.json*',
    'u02-*.json', 'd134-*.json', 'd137-*.json', cache_trash.LEDGER, cache_metadata.FILENAME,
)
_LEGACY_DIRS = ('subtitle-profiles', *cache_trash.STORES, cache_trash.TRASH)
_LOCK = RLock()


def split_config(config):
    return ({key: value for key, value in config.items() if key not in SHARED_KEYS},
            {key: value for key, value in config.items() if key in SHARED_KEYS})


def validate_shared(config):
    if set(config) - SHARED_KEYS or any(not isinstance(value, str) and value is not None
                                        for value in config.values()):
        raise ValueError('Invalid shared settings')


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')


def _game_name(name):
    name = name.strip()
    if not 1 <= len(name) <= 80 or not name.isprintable():
        raise ValueError('Укажите название игры длиной от 1 до 80 символов.')
    return name


def _title(catalog, game_id):
    default = 'GTA VI' if game_id == LEGACY_GAME else game_id
    try:
        return _game_name(catalog.get('display_name', default))
    except (AttributeError, ValueError):
        return default


def title(profile):
    return _title(json.loads(profile.catalog.read_bytes()), profile.game_id)


def existing_game(games, game_id):
    game_id = validate_game_id(game_id)
    target = games / game_id
    cache_trash._safe(games)
    cache_trash._safe(target)
    cache_trash._safe(target / 'characters.json')
    return replace(GameProfile.open(target, legacy_game_id=game_id),
                   shared_config=games / 'shared-settings.json')


def list_games(games):
    result = {}
    cache_trash._safe(games)
    if not games.exists():
        return []
    for path in games.iterdir():
        if path.name == UNCONFIGURED:
            continue
        try:
            profile = existing_game(games, path.name)
            result[profile.game_id] = title(profile)
        except (OSError, ValueError, TypeError, RecursionError, cache_trash.CacheOperationError):
            continue
    return sorted(result.items(), key=lambda item: (item[1].casefold(), item[0]))


def validate_active(value):
    if set(value) != {'game_id'}:
        raise ValueError('Invalid active game')
    validate_game_id(value['game_id'])


def active_id(games, *, fallback=LEGACY_GAME):
    try:
        marker = cache_trash._safe(games / ACTIVE_GAME)
        game_id = config_storage.read(marker, validate_active)['game_id']
        if game_id == UNCONFIGURED:
            raise ValueError('Invalid active game')
        existing_game(games, game_id)
        return game_id
    except (OSError, ValueError, TypeError, RecursionError, cache_trash.CacheOperationError):
        return fallback


def select_game(profile):
    path = cache_trash._safe(profile.root.parent / ACTIVE_GAME)
    value = {'game_id': profile.game_id}
    validate_active(value)
    config_storage._atomic_replace(path, json.dumps(value).encode('utf-8'))


def new_game_id():
    return 'game-' + uuid4().hex


def _apply_details(profile, catalog, name, ocr_tag, tts_code):
    name = _game_name(name)
    if any(other != profile.game_id and label.casefold() == name.casefold()
           for other, label in list_games(profile.root.parent)):
        raise ValueError('Игра с таким названием уже существует.')
    if name != _title(catalog, profile.game_id):
        catalog['display_name'] = name
    language = profile.language(catalog)
    override = dict(catalog.get('language') or {})
    for key, value in (('ocr_tag', ocr_tag), ('tts_code', tts_code)):
        if getattr(language, key) != value:
            override[key] = value
    if override:
        catalog['language'] = override
    try:
        profile.language(catalog)
    except ValueError as exc:
        raise ValueError('Проверьте код языка. Примеры: en-US для OCR и en для TTS.') from exc


def edit_game(profile, name, ocr_tag, tts_code):
    with _LOCK:
        path = cache_trash._safe(profile.catalog)
        before = json.loads(path.read_bytes())
        catalog = dict(before)
        _apply_details(profile, catalog, name, ocr_tag, tts_code)
        if catalog != before:
            config_storage._atomic_replace(path, json.dumps(
                catalog, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'))


def _copy_legacy(data, target):
    for pattern in _LEGACY_FILES:
        for path in data.glob(pattern):
            if path.is_file():
                shutil.copy2(path, target / path.name)
    for name in _LEGACY_DIRS:
        source = data / name
        if source.exists():
            shutil.copytree(source, target / name)


def _migrate_config(source, target, validate):
    for old, new in ((source, target),
                     (config_storage.backup_path(source), config_storage.backup_path(target))):
        try:
            config = config_storage.read(old, validate)
        except config_storage.ConfigReadError as exc:
            if exc.reason == 'missing':
                continue
            if exc.reason != 'invalid':
                raise
            # Preserve damaged bytes and the existing explicit recovery flow.
            shutil.copy2(old, new)
        else:
            _write_json(new, split_config(config)[0])
    for evidence in source.parent.glob(source.name + '.damaged-*'):
        if evidence.is_file():
            shutil.copy2(evidence, target.with_name(evidence.name))


def ensure_shared_config(source, target, validate):
    if target.exists() or config_storage.backup_path(target).exists():
        return
    for candidate in (source, config_storage.backup_path(source)):
        try:
            config = config_storage.read(candidate, validate)
        except config_storage.ConfigReadError as exc:
            if exc.reason == 'unreadable':
                raise
        else:
            shared = split_config(config)[1]
            break
    else:
        shared = {}
    config_storage.save(target, shared, validate_shared)


def open_game(data, legacy_config, config_template, catalog_template, subtitle_template,
              validate, *, game_id=LEGACY_GAME, initial_details=None):
    """Resolve or initialize a game. Only the legacy game imports flat data."""
    game_id = validate_game_id(game_id)
    data, legacy_config = Path(data), Path(legacy_config)
    games = data / 'games'
    target = games / game_id
    if target.is_reserved():
        raise ValueError('Invalid game data directory')
    shared = games / 'shared-settings.json'
    catalog = target / 'characters.json'
    with _LOCK:
        cache_trash._safe(games)
        cache_trash._safe(target)
        from .profile_transaction import recover
        recover(games)
        if initial_details is not None and (game_id == LEGACY_GAME or target.exists()):
            raise ValueError('Профиль игры уже существует.')
        if not target.exists():
            games.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix='.game-', dir=games) as directory:
                stage = Path(directory) / 'data'
                stage.mkdir()
                if game_id == LEGACY_GAME:
                    legacy_catalog = data / catalog.name
                    if legacy_catalog.exists():
                        GameProfile.open(data, legacy_game_id=game_id)
                    cache_trash.ensure_idle(data)
                    _copy_legacy(data, stage)
                    _migrate_config(legacy_config, stage / CONFIG_NAME, validate)
                staged_catalog = stage / catalog.name
                if not staged_catalog.exists():
                    if game_id == LEGACY_GAME:
                        shutil.copy2(catalog_template, staged_catalog)
                    else:
                        empty = dict(schema_version=1, game_id=game_id, characters=[], generic_voices={}, fallback={})
                        if initial_details is not None:
                            _apply_details(GameProfile(game_id, catalog), empty, *initial_details)
                        _write_json(staged_catalog, empty)
                config = stage / CONFIG_NAME
                if not config.exists() and not config_storage.backup_path(config).exists():
                    defaults = config_storage.read(config_template, validate)
                    if game_id != LEGACY_GAME:
                        defaults.update(ocr_region=[0, 0, 1920, 1080])
                    _write_json(config, split_config(defaults)[0])
                subtitle = stage / 'subtitle-profile.json'
                if not subtitle.exists():
                    shutil.copy2(subtitle_template, subtitle)
                GameProfile.open(stage, legacy_game_id=game_id)
                stage.rename(target)
        context = existing_game(games, game_id)
        ensure_shared_config(legacy_config, shared, validate)
        return context
