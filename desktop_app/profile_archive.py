"""Version 1 game exchange. Export and read-only import planning, with no publication API."""

from copy import deepcopy
from contextlib import nullcontext
from hashlib import file_digest, sha256
from pathlib import Path
import re
from stat import S_IFMT, S_IFREG
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from live_e2e import speaker_aliases
from live_e2e.game_profile import GameProfile, UNCONFIGURED, validate_game_id
from . import cache_metadata, cache_transfer as transfer, game_storage, profile_components as components


MANIFEST = 'game-profile.json'
VERSION = 1
AUDIO = 'audio'
COMPONENTS = components.JSON_COMPONENTS | {AUDIO}
MAX_ARCHIVE = 32 * 1024**3
MAX_CACHE_MEMBERS = 100_001
_JSON_READERS = {name: getattr(components, name) for name in components.JSON_COMPONENTS - {'annotations', 'decisions'}}


def _member_name(name):
    return 'audio.zip' if name == AUDIO else name + '.json'


def _label_policy(language):
    return {key: value for key, value in language.items()
            if key not in {'ocr_tag', 'tts_code', 'preview_phrase', 'readiness_phrase'}}


def _game_id(value):
    game_id = validate_game_id(value)
    if game_id == UNCONFIGURED or Path(game_id).is_reserved():
        raise ValueError('Game profile requires a usable game_id')
    return game_id


def _inspect_members(bundle, *, max_members, max_bytes):
    infos = bundle.infolist()
    if (len(infos) > max_members or len({info.filename for info in infos}) != len(infos)
            or sum(info.file_size for info in infos) > max_bytes):
        raise ValueError('Invalid ZIP inventory or size')
    for info in infos:
        name = info.orig_filename
        if (name != info.filename or not re.fullmatch(r'[a-z0-9_./-]+', name)
                or any(part in ('', '.', '..') for part in name.split('/'))
                or info.flag_bits & 1 or info.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                or S_IFMT(info.external_attr >> 16) not in (0, S_IFREG) or info.external_attr & 0x410):
            raise ValueError('Unsafe ZIP member')
    return {info.filename: info for info in infos}


def _read_manifest(bundle):
    members = _inspect_members(bundle, max_members=len(COMPONENTS) + 1, max_bytes=MAX_ARCHIVE)
    if MANIFEST not in members or members[MANIFEST].file_size > components.MAX_JSON:
        raise ValueError('Missing or oversized game manifest')
    manifest = transfer._decode(bundle.read(MANIFEST))
    components.fields(manifest, {'format', 'version', 'game_id', 'components', 'identities', 'label_policy'})
    game_id = _game_id(manifest['game_id'])
    inventory = manifest['components']
    if (manifest['format'] != 'rokovox-game-profile' or type(manifest['version']) is not int
            or manifest['version'] != VERSION or not isinstance(inventory, dict) or not inventory
            or inventory.keys() - COMPONENTS or members.keys() != {MANIFEST, *map(_member_name, inventory)}):
        raise ValueError('Unsupported profile schema or mismatched ZIP inventory')
    proofs = manifest['identities']
    if not isinstance(proofs, dict) or any(not cache_metadata.CHARACTER_ID.fullmatch(key)
                                           or not transfer._hex(digest) for key, digest in proofs.items()):
        raise ValueError('Invalid character identity evidence')
    for name, record in inventory.items():
        components.fields(record, {'size', 'sha256'})
        size = members[_member_name(name)].file_size
        if (type(record['size']) is not int or record['size'] != size or not transfer._hex(record['sha256'])
                or name != AUDIO and size > components.MAX_JSON):
            raise ValueError('Invalid component size or SHA-256')
    components.private_text_check(manifest['label_policy'])
    return game_id, inventory, proofs, manifest['label_policy']


def _audio_records(bundle, game_id):
    _inspect_members(bundle, max_members=MAX_CACHE_MEMBERS, max_bytes=MAX_ARCHIVE)
    records, annotations = transfer._manifest(bundle, game_id)
    if annotations is not None:
        raise ValueError('Game profile audio must use the separate annotations component')
    return records


def _export_annotations(root):
    with transfer._idle(root):
        transfer.trash._safe(root / cache_metadata.FILENAME)
        current = cache_metadata.load(root)
        data = dict(schema_version=1, tags=current['tags'], entries={})
        hashes = {}
        for path in transfer._choices(root, None):
            if not transfer._hex(path.stem):
                continue
            try:
                wav, sidecar = transfer.trash._files(path.parent, path.stem)
                raw = transfer._read_sidecar(sidecar)
                record = transfer._sidecar(raw, path.stem)
                entry = cache_metadata.entry_id(wav, sha256(raw).hexdigest())
                row = deepcopy(current['entries'].get(entry))
                if row is None and 'character_id' not in record:
                    continue
                hashes[entry] = transfer._verify_audio(wav, record)
            except (FileNotFoundError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
            if row is not None:
                if 'origin' in row:
                    row['origin'].pop('session_id', None)
                data['entries'][entry] = row
            if 'character_id' in record:
                cache_metadata.annotate(data, entry, character=record['character_id'])
        return dict(metadata=data, audio_sha256=hashes)


def create_archive(profile, destination, selected):
    """Export selected components from an explicit GameProfile into a new ZIP."""
    selected = frozenset(selected)
    if not selected or selected - COMPONENTS:
        raise ValueError('Select supported game profile components')
    game_id = _game_id(profile.game_id)
    destination = transfer._external(profile.root.parent, Path(destination))
    data_root = profile.root.parent.parent
    if (profile.root.parent.name == 'games' and data_root.name == 'data'
            and destination.resolve().is_relative_to(data_root.parent.resolve())):
        raise ValueError('Choose a destination outside the game data store')
    if destination.exists():
        raise FileExistsError('Game profile ZIP already exists')
    registry = components.load_registry(profile)
    data = {name: _JSON_READERS[name](registry) for name in sorted(selected & _JSON_READERS.keys())}
    if 'decisions' in selected:
        data['decisions'] = components.decisions(registry, include_overridden_npc='npc' in selected)
    if 'annotations' in selected:
        data['annotations'] = _export_annotations(profile.root)
    proofs = components.identities(registry)
    with TemporaryDirectory(prefix='.profile-export-', dir=destination.parent) as temp:
        stage = Path(temp)
        payload = {}
        for name, value in data.items():
            path = stage / _member_name(name)
            path.write_bytes(transfer._json(dict(schema_version=1, game_id=game_id, data=value)))
            payload[name] = path
        skipped_audio = 0
        if AUDIO in selected:
            payload[AUDIO] = stage / _member_name(AUDIO)
            _, skipped_audio = transfer.export_archive(profile.root, game_id, payload[AUDIO], include_metadata=False)
        inventory = {}
        archive = stage / 'export.zip'
        with ZipFile(archive, 'x', compression=ZIP_STORED) as bundle:
            for name, path in payload.items():
                with path.open('rb') as stream:
                    inventory[name] = dict(size=path.stat().st_size, sha256=file_digest(stream, 'sha256').hexdigest())
                bundle.write(path, _member_name(name))
            bundle.writestr(MANIFEST, transfer._json(dict(format='rokovox-game-profile', version=VERSION,
                                                         game_id=game_id, components=inventory, identities=proofs,
                                                         label_policy=_label_policy(registry.data.get('language', {})))))
        # Verify the exact bytes that will be delivered. A failed export leaves the destination absent.
        plan_import(archive, None)
        transfer.trash._move(archive, destination)
    return {'game_id': game_id, 'components': sorted(selected), 'skipped_audio': skipped_audio}


def _read_components(bundle, game_id, inventory, stage):
    data = {}
    for name, record in inventory.items():
        with bundle.open(_member_name(name)) as source:
            if name == AUDIO:
                digest = sha256()
                with (stage / _member_name(name)).open('xb') as output:
                    while chunk := source.read(128 * 1024):
                        digest.update(chunk)
                        output.write(chunk)
                actual = digest.hexdigest()
            else:
                raw = source.read(components.MAX_JSON + 1)
                actual = sha256(raw).hexdigest()
                value = transfer._decode(raw)
                components.fields(value, {'schema_version', 'game_id', 'data'})
                if type(value['schema_version']) is not int or value['schema_version'] != 1 or value['game_id'] != game_id:
                    raise ValueError('Component belongs to another game or schema')
                components.private_text_check(value['data'])
                data[name] = value['data']
        if actual != record['sha256']:
            raise ValueError('Game profile component SHA-256 mismatch')
    return data


def _plan_audio(path, game_id, stage, root, *, retain=False):
    if not path.exists():
        return {}
    result = {}
    with ZipFile(path) as bundle:
        records = _audio_records(bundle, game_id)
        ledger = transfer.trash.ledger(root) if root is not None else None
        for store, key, audio_hash, sidecar_hash in records:
            wav, sidecar = transfer._unpack_pair(bundle, stage, store, key, audio_hash, sidecar_hash)
            data = transfer._decode(sidecar.read_bytes())
            if 'character_id' in data:
                raise ValueError('Character links belong to profile annotations')
            components.private_text_check(data)
            status, _ = ('added', None) if ledger is None else transfer._classify(root, ledger, store, key, audio_hash)
            result[f'{store}/{key}'] = {'sha256': audio_hash, 'status': status}
            if not retain:
                wav.unlink()
                sidecar.unlink()
    return result


def _plan_annotations(payload, audio, root, missing, conflicts):
    components.fields(payload, {'metadata', 'audio_sha256'})
    metadata = payload['metadata']
    cache_metadata.validate(metadata)
    hashes = payload['audio_sha256']
    if set(hashes) != metadata['entries'].keys() or not all(map(transfer._hex, hashes.values())):
        raise ValueError('Cache annotations lack matching audio hashes')
    local = cache_metadata.load(root) if root is not None else {'tags': [], 'entries': {}}
    ledger = transfer.trash.ledger(root) if root is not None else None
    known_pairs = set()
    references = set()
    results = {}
    for entry, row in metadata['entries'].items():
        pair, _ = entry.rsplit('/', 1)
        if pair in known_pairs:
            raise ValueError('Multiple annotation records for one cache pair')
        known_pairs.add(pair)
        if 'session_id' in row.get('origin', {}):
            raise ValueError('Session identifiers are not portable')
        references.update(row['characters'])
        item = audio.get(pair)
        if item is not None and item['sha256'] != hashes[entry]:
            raise ValueError('Annotations belong to a different WAV')
        if ledger is None or item is not None and item['status'] == 'added':
            if item is None:
                missing.append(('annotation_audio', pair))
            results[pair] = 'added' if item is not None else 'missing_audio'
            continue
        store, key = pair.split('/')
        status, local_digest = transfer._classify(root, ledger, store, key, hashes[entry])
        if status != 'identical':
            (missing if status == 'added' else conflicts).append(('annotation_audio', pair, status))
            results[pair] = 'missing_audio' if status == 'added' else status
            continue
        existing = deepcopy(local['entries'].get(f'{pair}/{local_digest}'))
        if existing is not None and 'origin' in existing:
            existing['origin'].pop('session_id', None)
        if existing is not None and existing != row:
            conflicts.append(('annotations', pair))
        results[pair] = 'added' if existing is None else 'identical' if existing == row else 'conflicts'
    local_tags = {tag.casefold(): tag for tag in local['tags']}
    tags = {}
    for tag in metadata['tags']:
        existing = local_tags.get(tag.casefold())
        if existing is not None and existing != tag:
            conflicts.append(('tag', tag, existing))
            tags[tag] = 'conflicts'
        else:
            tags[tag] = 'identical' if existing else 'added'
    return references, results, tags


def _plan_json(data, game_id, proofs, label_policy, local, stage, conflicts):
    incoming = None
    refs = set()
    if _label_policy(label_policy) != label_policy:
        raise ValueError('Non-identity settings in label policy')
    language = GameProfile(game_id, None).language({'language': label_policy})
    if 'config' in data:
        components.validate_config(data['config'], game_id)
        if _label_policy(data['config']['language']) != label_policy:
            raise ValueError('Conflicting game language declarations')
        refs.update(data['config']['scheduler'].get('priority_overrides', {}))
    if 'cards' in data:
        incoming = components.validate_cards(data['cards'], game_id, label_policy, stage)
        if proofs != components.identities(incoming):
            raise ValueError('Character evidence does not match the catalog')
        refs.update(incoming.characters)
    if 'voices' in data:
        refs.update(components.validate_voices(data['voices'], game_id))
    if 'decisions' in data:
        refs.update(components.validate_decisions(data['decisions'], language, stage))
    if 'npc' in data:
        components.validate_npc(data['npc'], language, incoming)

    incoming_labels = components.registry_labels(incoming) if incoming else {}
    npc_aliases = data.get('npc', {}).get('aliases', {})
    overrides = {language.alias_key(label) for label, value in npc_aliases.items() if isinstance(value, dict)}
    if incoming is not None:
        incoming_labels = _add_labels(language, incoming_labels, data['cards']['aliases'], conflicts)
    if 'npc' in data:
        incoming_labels = _add_labels(language, incoming_labels, {
            label: speaker_aliases.npc_value(value) for label, value in npc_aliases.items()}, conflicts)
    if 'decisions' in data:
        rows = data['decisions'].values()
        if any(row['status'] in {'named', 'linked'} and language.alias_key(row['label']) in overrides for row in rows):
            raise ValueError('NPC override conflicts with an incoming named identity')
        labels = {row['label']: row.get('character_id', None if row['status'] == 'ocr_error' else row['status'])
                  for row in rows if language.alias_key(row['label']) not in overrides}
        incoming_labels = _add_labels(language, incoming_labels, labels, conflicts)
    if local is not None:
        local_labels = {**components.registry_labels(local),
                        **{local.language.registry_key(key): value for key, value in local.speaker_aliases.items()},
                        **{local.language.registry_key(key): None for key in local.rejected_speaker_labels}}
        for descriptor in local.language.descriptors:
            label = descriptor[:1].upper() + descriptor[1:]
            if target := local.npc_target(label):
                local_labels.setdefault(local.language.registry_key(label), target)
        for label, target in incoming_labels.items():
            if label in local_labels and local_labels[label] != target:
                conflicts.append(('speaker_label', label, local_labels[label], target))
    return incoming, refs


def _add_labels(language, existing, labels, conflicts):
    result = dict(existing)
    for label, target in labels.items():
        key = language.registry_key(label)
        if key in result and result[key] != target:
            conflicts.append(('incoming_speaker_label', key, result[key], target))
        result[key] = target
    return result


def _local_profile(games, game_id):
    if games is None:
        return None
    games = transfer.trash._safe(Path(games))
    path = transfer.trash._safe(games / game_id)
    return game_storage.existing_game(games, game_id) if path.exists() else None


def plan_import(archive, games, *, target_game_id=None, selected=None):
    """Return conflicts and dependencies. `games` is the recipient's data/games path, or None."""
    try:
        return _plan_import(Path(archive), games, target_game_id, selected=selected)
    except (AttributeError, KeyError, TypeError, OverflowError, RecursionError, re.error) as error:
        raise ValueError('Malformed game profile archive') from error


def _plan_import(archive, games, target_game_id, *, selected=None, prepared=None):
    conflicts, missing = [], []
    scratch = TemporaryDirectory(prefix='rokovox-profile-check-') if prepared is None else nullcontext(prepared)
    with scratch as temp, ZipFile(archive) as bundle:
        stage = Path(temp)
        game_id, inventory, proofs, label_policy = _read_manifest(bundle)
        if target_game_id is not None and _game_id(target_game_id) != game_id:
            raise ValueError('Archive belongs to a different game')
        selected = set(inventory) if selected is None else set(selected)
        if not selected or selected - inventory.keys():
            raise ValueError('Choose components present in this archive')
        local_profile = _local_profile(games, game_id)
        local = components.load_registry(local_profile) if local_profile else None
        local_identities = components.identities(local) if local else {}
        root = local_profile.root if local_profile else None
        data = {name: value for name, value in _read_components(bundle, game_id, inventory, stage).items()
                if name in selected}
        incoming, refs = _plan_json(data, game_id, proofs, label_policy, local, stage, conflicts)
        annotation_plan, tag_plan = {}, {}
        guard = transfer._idle(root if root is not None else stage) if prepared is None else nullcontext()
        with guard:
            audio = (_plan_audio(stage / _member_name(AUDIO), game_id, stage, root, retain=prepared is not None)
                     if AUDIO in selected else {})
            if 'annotations' in data:
                annotated, annotation_plan, tag_plan = _plan_annotations(
                    data['annotations'], audio, root, missing, conflicts)
                refs.update(annotated)
        for key in sorted(refs):
            if local and key in local.characters:
                if not proofs.get(key) or proofs[key] != local_identities.get(key):
                    conflicts.append(('character_id', key))
            elif incoming is None or key not in incoming.characters:
                missing.append(('character', key))
        changed = _compare_local(data, local, conflicts)
        if local is not None and _label_policy(local.data.get('language', {})) != label_policy:
            conflicts.append(('label_policy',))
        if games is not None and Path(games).is_dir() and 'config' in data:
            title = data['config']['display_name'] or game_id
            conflicts.extend(('game_name', target) for target, name in game_storage.list_games(Path(games))
                             if target != game_id and name.casefold() == title.casefold())
        conflicts.extend(('wav', pair, row['status']) for pair, row in audio.items()
                         if row['status'] in {'conflicts', 'deleted'})
        from .profile_transaction import revision
        token = revision(root, local_profile.aliases.name if local_profile else None, audio,
                         data.get('annotations', {}).get('audio_sha256', {}), bundle.read(MANIFEST), games)
        plan = dict(game_id=game_id, new_game=local is None, components=sorted(selected),
                    conflicts=conflicts, missing_dependencies=missing, audio=audio, changed=changed,
                    annotations=annotation_plan, tags=tag_plan, default_resolution='keep_local', revision=token)
        return (plan, data, local, label_policy) if prepared is not None else plan


def _compare_local(data, local, conflicts):
    if local is None:
        return sorted(data)
    changed = []
    for name, read in _JSON_READERS.items():
        if name not in data:
            continue
        before, after = read(local), data[name]
        if before == after:
            continue
        changed.append(name)
        if name == 'voices':
            for field, a, b in (
                    ('assignment', before['cast']['assignments'], after['cast']['assignments']),
                    ('playback', before['playback']['characters'], after['playback']['characters']),
                    ('synthesis', before['synthesis'], after['synthesis']),
                    ('voice_name', before['names']['names'], after['names']['names'])):
                conflicts.extend((field, key) for key in sorted(a.keys() & b.keys()) if a[key] != b[key])
        elif name == 'decisions':
            conflicts.extend(('decision', key) for key in sorted(before.keys() & after.keys())
                             if before[key] != after[key])
        elif name == 'cards':
            a, b = ({row['id']: row for row in value['characters']} for value in (before, after))
            conflicts.extend(('card', key) for key in sorted(a.keys() & b.keys())
                             if a[key] != b[key] or before['details'].get(key) != after['details'].get(key))
        elif name == 'npc' and before['pools'] != after['pools']:
            conflicts.append(('npc_pools',))
        elif name == 'config':
            conflicts.append(('config',))
    return sorted(changed)
