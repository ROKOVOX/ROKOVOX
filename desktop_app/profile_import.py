"""Apply an explicitly approved archive plan to one edition's game store."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import shutil
from uuid import uuid4

from live_e2e import speaker_aliases, speaker_review
from live_e2e.game_profile import GameProfile
from live_e2e.voice_profiles import VoiceProfile

from . import (cache_metadata, cache_transfer as transfer, cache_trash, game_storage, paths, single_instance,
               profile_archive as archive, profile_components as components, profile_transaction as transaction)


class _Merge:
    def __init__(self, plan, decisions, payload):
        conflicts = {tuple(row[:2]) for row in plan['conflicts']}
        if decisions.keys() - conflicts or set(decisions.values()) - {'keep_local', 'accept_incoming', 'skip', 'separate'}:
            raise ValueError('Resolution does not belong to the approved plan')
        self.decisions = decisions
        self.conflicts = conflicts
        self.remap = {}
        self.skip = set()
        cards = {row['id']: row for row in payload.get('cards', {}).get('characters', [])}
        for kind, *fields in conflicts:
            key = fields[0] if fields else None
            action = decisions.get((kind, *fields), 'keep_local')
            if action == 'separate' and kind != 'character_id':
                raise ValueError('Separate applies only to character identity conflicts')
            if kind != 'character_id':
                continue
            if action == 'separate':
                if key not in cards:
                    raise ValueError('Separate character requires the cards component')
                signature = transfer._json([plan['game_id'], key, cards[key]])
                self.remap[key] = 'import_' + sha256(signature).hexdigest()[:24]
            elif action == 'accept_incoming':
                raise ValueError('Use a separate ID to preserve references to the local character')
            else:
                self.skip.add(key)

    def accepts(self, kind, *keys):
        key = (kind, *keys)
        return key not in self.conflicts or self.decisions.get(key) == 'accept_incoming'

    def rows(self, current, incoming, kind, *, characters=True):
        for key, value in incoming.items():
            if characters and key in self.skip:
                continue
            mapped = self.remap.get(key, key) if characters else key
            if mapped != key or mapped not in current or self.accepts(kind, key):
                current[mapped] = value
        return current


def _settings(root, existing, incoming, merge, files):
    from .session import FROZEN, RESOURCES, ROOT, _prepare_config

    config = (components.read_json(root / 'config.json', {}) if existing else
              game_storage.split_config(components.read_json(
                  RESOURCES / 'config.json' if FROZEN else ROOT / 'config-templates/desktop-config.json'))[0])
    if incoming is not None and (not existing or merge.accepts('config')):
        config.update(incoming['settings'])
        for name, key in (('subtitle-profile.json', 'subtitle'), ('dialogue-scheduler.json', 'scheduler')):
            value = deepcopy(incoming[key])
            if key == 'scheduler' and 'priority_overrides' in value:
                value['priority_overrides'] = merge.rows({}, value['priority_overrides'], 'scheduler')
            files[name] = value
    if not existing or incoming is not None:
        _prepare_config(config)
        files['config.json'] = config


def _merge_components(root, game_id, data, local, label_policy, merge):
    files = {}
    existing = local is not None
    local_catalog = components.read_json(root / 'characters.json') if existing else dict(
        schema_version=1, game_id=game_id, characters=[], fallback={}, generic_voices={})
    context = GameProfile(game_id, root / 'characters.json')
    incoming_config = data.get('config')
    _settings(root, existing, incoming_config, merge, files)
    if incoming_config is not None and (not existing or merge.accepts('config')):
        if merge.accepts('label_policy'):
            local_catalog['language'] = incoming_config['language']
        if incoming_config['display_name'] is not None and not any(kind == 'game_name' for kind, *_ in merge.conflicts):
            local_catalog['display_name'] = incoming_config['display_name']
    if not existing and 'language' not in local_catalog and label_policy:
        local_catalog['language'] = label_policy
    language = context.language(local_catalog)
    aliases = ({language.alias_key(label): (label, value) for label, value in
                speaker_aliases.store_rows(local.base_speaker_aliases, local.npc_overrides).items()}
               if existing else {})
    cards = data.get('cards')
    if cards is not None:
        old = {row['id']: row for row in local_catalog['characters']}
        for row in cards['characters']:
            key = row['id']
            dest = merge.remap.get(key, key)
            if key in merge.skip or key == dest and not merge.accepts('card', key):
                continue
            if existing and dest == key and key in local.review_assignments:
                # The existing review creates this identity and may be the only source of its voice.
                continue
            candidate = dict(row, id=dest, voice_id=None, voice_name=None, voice_status='unassigned')
            if key == dest and key in old:
                candidate.update({field: value for field, value in old[key].items() if field.startswith('voice_')})
            if dest != key and dest in old and any(old[dest].get(field) != value for field, value in candidate.items()):
                raise ValueError('Generated character ID is already occupied')
            old[dest] = candidate
        local_catalog['characters'] = list(old.values())
        local_catalog['owner_character_details'] = merge.rows(local_catalog.get('owner_character_details', {}),
                                                              cards['details'], 'card')
    if 'voices' in data:
        voices = data['voices']
        cast = components.voices(local) if existing else dict(
            cast=VoiceProfile.empty(game_id).data, playback=dict(schema_version=1, characters={}),
            synthesis={}, names=dict(schema_version=1, names={}))
        for name, current, incoming, kind, characters in (
                ('voice-profile.json', cast['cast'], voices['cast']['assignments'], 'assignment', True),
                ('character-playback.json', cast['playback'], voices['playback']['characters'], 'playback', True),
                ('voice-display-names.json', cast['names'], voices['names']['names'], 'voice_name', False)):
            field = {'assignment': 'assignments', 'playback': 'characters', 'voice_name': 'names'}[kind]
            merge.rows(current[field], incoming, kind, characters=characters)
            files[name] = current
        local_catalog['synthesis_policies'] = merge.rows(cast['synthesis'], voices['synthesis'], 'synthesis')
    if 'npc' in data and merge.accepts('npc_pools'):
        files['npc-voice-pools.json'] = data['npc']['pools']
    for selected in (cards, data.get('npc')):
        if selected is not None:
            for label, value in selected['aliases'].items():
                conflict = language.registry_key(label)
                if not merge.accepts('speaker_label', conflict):
                    continue
                key = language.alias_key(label)
                if selected is data.get('npc') and existing and (
                        local._exact_character(label) is not None or local.language.registry_key(label) in local.aliases
                        or local.speaker_aliases.get(key) in local.characters):
                    raise ValueError('Метка уже закреплена за именованным персонажем.')
                if isinstance(value, dict):
                    aliases[key] = label, value
                elif value not in merge.skip:
                    old = aliases.get(key)
                    if old is not None and isinstance(old[1], dict):
                        if merge.decisions.get(('speaker_label', conflict)) != 'accept_incoming':
                            continue
                        if value in speaker_aliases.NPC_TARGETS:
                            aliases[key] = label, {'npc': value}
                            continue
                    aliases[key] = label, merge.remap.get(value, value)
    if cards is not None or 'npc' in data:
        files[context.alias_filename] = dict(schema_version=1, aliases=dict(aliases.values()))
    if 'decisions' in data:
        rows = speaker_review.load(root / speaker_review.FILENAME, language=local.language) if existing else {}
        for key, row in data['decisions'].items():
            character = row.get('character_id')
            if (character in merge.skip or not merge.accepts('decision', key)
                    or not merge.accepts('speaker_label', language.registry_key(row['label']))):
                continue
            record = {**speaker_review._row(row['label']), **row}
            if record['status'] in {'named', 'linked'}:
                record['character_id'] = merge.remap.get(character, character)
                if record['status'] == 'named':
                    # The card now owns this identity. A linked decision avoids inventing a voice.
                    record['status'] = 'linked'
            normalized = language.alias_key(record['label'])
            previous = rows.get(normalized)
            if previous is not None:
                record.update({field: previous[field] for field in ('count', 'first', 'last', 'observed_voice', 'ocr_suspect')})
                if (previous['status'] == 'named' and record['status'] == 'linked'
                        and previous['character_id'] == record['character_id']):
                    continue
            rows[normalized] = record
        files[speaker_review.FILENAME] = dict(schema_version=1, labels=rows)
    if not existing or set(data) & {'cards', 'config', 'voices'}:
        files['characters.json'] = local_catalog
    return files


def _stage_cache(root, scratch, stage, plan, data, merge, names):
    published = {}
    for pair, row in plan['audio'].items():
        status = row['status']
        store, key = pair.split('/')
        if status == 'identical':
            published[pair] = cache_metadata.entry_id(root / (pair + '.wav'))
        elif status == 'added' or status == 'conflicts' and merge.decisions.get(('wav', pair)) == 'accept_incoming':
            if status == 'conflicts' and any(path.exists() for path in cache_trash._files(
                    cache_trash._dirs(root, store, 'trash')[1], key)):
                raise ValueError('Restore the locally trashed WAV before accepting a replacement')
            (stage / store).mkdir(exist_ok=True)
            for suffix in cache_trash.SUFFIXES:
                name = pair + suffix
                (scratch / name).rename(stage / name)
                names.add(name)
            published[pair] = cache_metadata.entry_id(stage / (pair + '.wav'))
    if 'annotations' not in data:
        return
    current = cache_metadata.load(root)
    metadata = deepcopy(data['annotations']['metadata'])
    after = deepcopy(current)
    matches = {}
    local_names = {tag.casefold(): tag for tag in current['tags']}
    for tag in metadata['tags']:
        previous = local_names.get(tag.casefold())
        if previous is None:
            after['tags'].append(tag)
        elif previous != tag and merge.decisions.get(('tag', tag)) == 'accept_incoming':
            after['tags'][after['tags'].index(previous)] = tag
            for row in after['entries'].values():
                if previous in row['tags']:
                    row['tags'][tag] = row['tags'].pop(previous)
    ledger = cache_trash.ledger(root)
    for entry, row in metadata['entries'].items():
        pair = entry.rsplit('/', 1)[0]
        target = published.get(pair)
        if target is None and pair not in plan['audio']:
            store, key = pair.split('/')
            status, sidecar = transfer._classify(root, ledger, store, key, data['annotations']['audio_sha256'][entry])
            if status == 'identical':
                target = f'{pair}/{sidecar}'
        if target is None or not merge.accepts('annotations', pair):
            continue
        row['characters'] = list(dict.fromkeys(merge.remap.get(key, key) for key in row['characters']
                                               if key not in merge.skip))
        matches[entry] = target
        if merge.decisions.get(('annotations', pair)) == 'accept_incoming':
            after['entries'].pop(target, None)
    # Keep case aliases mapped to the spelling chosen above. Do not resurrect skipped spellings.
    spelling = {tag.casefold(): tag for tag in after['tags']}
    for row in metadata['entries'].values():
        row['tags'] = {spelling[tag.casefold()]: stamp for tag, stamp in row['tags'].items()
                       if merge.decisions.get(('tag', tag)) != 'skip'}
    metadata['tags'] = after['tags'].copy()
    transfer._merge_metadata(after, metadata, matches)
    cache_metadata.validate(after)
    if after != current:
        (stage / cache_metadata.FILENAME).write_bytes(transfer._json(after))
        names.add(cache_metadata.FILENAME)


def _validate_staged(root, stage, game_id, alias, names):
    # Materialize the unchanged registry inputs only for validation. They are never published.
    for name in ('characters.json', 'voice-profile.json', speaker_review.FILENAME, alias):
        source = cache_trash._safe(root / name)
        if name not in names and source.exists():
            (stage / name).write_bytes(transfer._json(components.read_json(source)))
    profile = GameProfile(game_id, stage / 'characters.json')
    registry = components.load_registry(profile)
    if profile.voice_profile.exists():
        VoiceProfile.load(profile.voice_profile, game_id=game_id)
    for name in ('characters.json', 'voice-profile.json', speaker_review.FILENAME, alias):
        if name not in names:
            (stage / name).unlink(missing_ok=True)
    return registry


def apply_import(source, approved_plan, resolutions=None, *, games=None):
    """Apply exactly a previously validated plan. `games` defaults to this edition's store."""
    source = Path(source)
    games = cache_trash._safe(Path(games) if games is not None else paths.DATA / 'games')
    game_id = archive._game_id(approved_plan['game_id'])
    root = cache_trash._safe(games / game_id)
    with single_instance.profile_operation(), transaction.idle(), game_storage._LOCK, transfer._idle(root):
        transaction.recover(games)
        games.mkdir(parents=True, exist_ok=True)
        workspaces = transaction.workspace_root(games)
        workspaces.mkdir(exist_ok=True)
        workspace = workspaces / (transaction.PREFIX + uuid4().hex)
        workspace.mkdir()
        scratch, stage = workspace / 'scratch', workspace / 'staged'
        scratch.mkdir()
        stage.mkdir()
        try:
            plan, data, local, label_policy = archive._plan_import(
                source, games, game_id, selected=approved_plan['components'], prepared=scratch)
            if plan != approved_plan:
                raise FileExistsError('Archive or recipient changed. Review a new plan.')
            if plan['missing_dependencies']:
                raise ValueError('Resolve the missing components before applying this plan')
            merge = _Merge(plan, resolutions or {}, data)
            files = _merge_components(root, game_id, data, local, label_policy, merge)
            names = set()
            for name, value in files.items():
                if components.read_json(root / name, {}) != value or not (root / name).exists():
                    (stage / name).write_bytes(transfer._json(value))
                    names.add(name)
            _stage_cache(root, scratch, stage, plan, data, merge, names)
            alias = GameProfile(game_id, root / 'characters.json').alias_filename
            _validate_staged(root, stage, game_id, alias, names)
            count = transaction.publish(root, workspace, stage, names, new_game=local is None)
        finally:
            # A publishing journal is retained on process interruption. A committed one keeps its backup.
            if scratch.is_dir():
                shutil.rmtree(scratch)
            if not (workspace / transaction.JOURNAL).exists():
                shutil.rmtree(workspace)
        return {'game_id': game_id, 'changed_files': count, 'remapped': merge.remap,
                'backup': workspace if count else None}
