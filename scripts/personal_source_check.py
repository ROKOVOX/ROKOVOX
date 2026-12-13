"""Read-only comparison of explicitly declared working PERSONAL data."""

import hashlib
import json
from pathlib import Path
import re
import wave

from desktop_app.cache import AudioCache, CacheRequest
from desktop_app import cache_metadata, cache_trash
from desktop_app.character_display import character_card_visible
from desktop_app.character_visibility import validate as validate_hidden
from live_e2e.npc_voice_pool import NpcVoicePool
from live_e2e.game_profile import GameProfile
from live_e2e.registry import CharacterRegistry, OWNER_DETAILS
from live_e2e.speaker_aliases import parse as parse_aliases, store_rows
from live_e2e.speaker_review import load as load_review
from live_e2e.voice_profiles import VoiceProfile, legacy_profile

KEYS = ('characters.json', 'voice-profile.json', 'speaker-review.json', 'character-playback.json',
        'npc-voice-pools.json', 'hidden-character-cards.json', 'config.json', 'voice-display-names.json',
        cache_metadata.FILENAME)
CACHES = cache_trash.STORES
POOL_FILE = 'npc-voice-pools.json'


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode('utf-8')).hexdigest()


def _cache_entries(selected, hashes, directory, fail):
    entries = {}
    prefix = directory.rstrip('/')
    files = {name: path for name, path in selected.items()
             if name.startswith(directory) and name != directory+'stats.json'}
    for name, path in files.items():
        if path.suffix == '.json':
            if name.removesuffix('.json')+'.wav' not in files:
                fail(f'personal_cache_orphan_metadata: {prefix}/{_safe_key(path.stem)}')
            continue
        meta_name = name.removesuffix('.wav')+'.json'
        if meta_name not in files or not re.fullmatch('[0-9a-f]{64}', path.stem):
            fail(f'personal_cache_pair_missing_or_invalid: {prefix}/{_safe_key(path.stem)}')
        try:
            data = json.loads(files[meta_name].read_bytes())
            request = CacheRequest(**data['request'])
            duration, size, digest = AudioCache._audio_info(path)
            if (type(data['schema_version']) is not int or data['schema_version'] != 1
                    or data['cache_key'] != path.stem or request.key() != path.stem
                    or data['audio_sha256'] != digest or hashes[name] != digest
                    or data['audio_bytes'] != size or not abs(data['duration_s'] - duration) <= .0001):
                raise ValueError
        except (OSError, ValueError, TypeError, KeyError, EOFError, wave.Error):
            fail(f'personal_cache_invalid_metadata_or_audio: {prefix}/{path.stem}')
        entries[path.stem] = (hashes[name], hashes[meta_name])
    return entries


def _safe_key(key):
    if re.fullmatch('[0-9a-f]{64}|review_[0-9a-f]{20}', key):
        return key
    if not re.fullmatch(r"[a-zа-яё0-9_’' -]{1,80}", key) or re.fullmatch('[a-z0-9]{16,}', key):
        return '[скрыто]'
    return key


def inspect(folder, game_root, game_id, selected, hashes, json_input, json_bytes, fail):
    from desktop_app.game_storage import split_config
    from desktop_app.session import _prepare_config

    prefix = game_root.relative_to(folder).as_posix() + '/'

    def data(name):
        path = selected.get(prefix+name)
        return json_input(path) if path is not None else {}

    def validated(name, read):
        try:
            return read()
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            fail('invalid_personal_data: '+name)

    context = validated('characters.json', lambda: GameProfile.open(game_root, legacy_game_id=game_id))
    registry = validated('characters.json', lambda: CharacterRegistry(context=context))
    profile = (validated('voice-profile.json', lambda: VoiceProfile(data('voice-profile.json')))
               if prefix+'voice-profile.json' in selected else legacy_profile(registry.data, game_id=game_id))
    validated('voice-profile.json', lambda: profile.require_game(context.game_id))
    alias_name = context.alias_filename
    keys = (*KEYS, alias_name)
    review = validated('speaker-review.json', lambda: load_review(game_root/'speaker-review.json', language=registry.language))
    review_ids = {row['character_id'] for row in review.values() if row['status']=='named'}
    for label, missing in (
            ('speaker-review.json', review_ids-registry.review_assignments.keys()),
            ('voice-profile.json', profile.data['assignments'].keys()-registry.characters.keys())):
        if missing:
            fail(f'personal_unmapped_assignment: {label}/'+', '.join(_safe_key(key) for key in sorted(missing)))
    if any(registry.match_label(row['label'], True) != (row['character_id'], 1.0, False)
           for row in review.values() if row['status'] == 'linked'):
        fail('personal_unmapped_linked_label')
    overrides = {}
    aliases = validated(alias_name, lambda: parse_aliases(
        selected[prefix+alias_name].read_bytes(), registry.characters.keys()-review_ids,
        lambda label: exact if (exact := registry._exact_character(label)) not in review_ids else None,
        retired=context.defaults.get('retired_aliases', {}), language=registry.language,
        npc_overrides=overrides)) if prefix+alias_name in selected else {}
    aliases = store_rows(aliases, overrides)
    pool_path = prefix+POOL_FILE
    if pool_path in selected:
        raw_pool = validated(POOL_FILE, selected[pool_path].read_bytes)
        if hashlib.sha256(raw_pool).hexdigest() != hashes[pool_path]:
            fail('personal_pool_changed_during_read')
        pool = validated(POOL_FILE, lambda: NpcVoicePool(json_bytes(raw_pool)))
    else:
        pool = NpcVoicePool()
    registry.use_profile(registry.migrate_local_cast(profile))
    hidden_data = data('hidden-character-cards.json')
    if prefix+'hidden-character-cards.json' in selected:
        validated('hidden-character-cards.json', lambda: validate_hidden(hidden_data))
    hidden = set(hidden_data.get('hidden', ()))
    caches = {name: _cache_entries(selected, hashes, prefix+name+'/', fail) for name in CACHES}
    trash = {name: _cache_entries(selected, hashes, f'{prefix}{cache_trash.TRASH}/{name}/', fail)
             for name in CACHES}
    receipts = validated(cache_trash.LEDGER, lambda: cache_trash.ledger(game_root)['entries'])
    annotations = validated(cache_metadata.FILENAME, lambda: cache_metadata.load(game_root))
    for name in CACHES:
        kept = {(key, ':'.join(pair)) for key, pair in trash[name].items()}
        logged = {(key, identity) for key, events in receipts[name].items()
                  for identity, event in events.items() if event[0] == 'trashed'}
        if kept != logged:
            fail(f'personal_cache_trash_receipts_mismatch: {name}')
        for key, pair in caches[name].items():
            event = receipts[name].get(key, {}).get(':'.join(pair))
            if event is not None and event[0] != 'restored':
                fail(f'personal_cache_deleted_pair_active: {name}/{key}')
    relevant = {name.removeprefix(prefix): digest for name, digest in hashes.items()
                if name.startswith(prefix) and not (prefix == 'data/' and name.startswith('data/games/'))}
    settings = validated('config.json', lambda: split_config(_prepare_config(data('config.json')))[0])
    summary = dict(source=str(folder), game_id=game_id, characters=len(registry.characters),
                   visible_cards=sum(character_card_visible(registry, cid) and cid not in hidden
                                     for cid in registry.characters),
                   profile_assignments=len(profile.data['assignments']),
                   effective_assignments=sum(bool(item['voice_id']) for item in registry.characters.values()),
                   confirmed_names=sum(row['status']=='named' for row in review.values()),
                   wav={name:len(entries) for name,entries in caches.items()},
                   sha256={key:hashes.get(prefix+key) for key in keys},
                   fingerprint=fingerprint(relevant))
    return dict(summary=summary, game_id=context.game_id, alias_name=alias_name, profiles=profile.data['assignments'], review=review,
                playback=data('character-playback.json').get('characters', {}), aliases=aliases,
                hidden=hidden, pool=pool.config, caches=caches, settings=settings, receipts=receipts,
                annotations=annotations,
                subtitle=data('subtitle-profile.json'), scheduler=data('dialogue-scheduler.json'),
                catalog={row['id']:row for row in data('characters.json')['characters']},
                owner_character_details=data('characters.json').get(OWNER_DETAILS, {}),
                synthesis_policies=registry.synthesis_policies, language=data('characters.json').get('language', {}),
                voice_names=data('voice-display-names.json').get('names', {}))


def read_npc_removal_approval(value, personal, references, fail):
    if (not isinstance(value, dict) or set(value) - {'game_id'} != {
            'schema_version','operation','source','reference','group','reference_position',
            'source_pool_sha256','reference_pool_sha256'}
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['operation'] != 'remove_npc_voice'
            or 'game_id' in value and (not isinstance(value['game_id'], str)
                                      or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', value['game_id']))
            or value['group'] not in ('masculine','feminine')
            or type(value['reference_position']) is not int or value['reference_position'] < 1
            or any(not isinstance(value[key], str) or not re.fullmatch('[0-9a-f]{64}',value[key])
                   for key in ('source_pool_sha256','reference_pool_sha256'))
            or any(not isinstance(value[key], str) or not Path(value[key]).is_absolute()
                   for key in ('source','reference'))):
        fail('personal_approval_invalid_schema')
    reference = Path(value['reference'])
    if Path(value['source']) != personal or reference not in references:
        fail('personal_approval_source_or_reference_mismatch')
    return {**value,'reference':reference}


def confirm_npc_removal(current, reference, approval, fail):
    if (current['summary']['sha256'][POOL_FILE] != approval['source_pool_sha256']
            or reference['summary']['sha256'][POOL_FILE] != approval['reference_pool_sha256']):
        fail('personal_approval_pool_hash_changed: reconfirm the exact removal')
    group, position = approval['group'], approval['reference_position']
    old = reference['pool']
    voices = old['profiles'][group]
    if position > len(voices) or voices[position-1]['status'] != 'approved':
        fail('personal_approval_removal_mismatch')
    expected = {**old,'profiles':{**old['profiles'],group:voices[:position-1]+voices[position:]}}
    if current['pool'] != expected:
        fail('personal_approval_removal_mismatch: expected exactly one deletion')
    return group, position


def differences(current, reference, *, approved_npc_removal=None):
    if current['game_id'] != reference['game_id']:
        return ['characters.json/game_id: differs']
    result = []

    def compare(label, actual, expected):
        for key, entry in sorted(expected.items()):
            if key not in actual:
                result.append(f'{label}/{_safe_key(key)}: missing')
            elif actual[key] != entry:
                result.append(f'{label}/{_safe_key(key)}: differs')

    for label, key in (('characters.json','catalog'), ('voice-profile.json','profiles'),
                       ('characters.json/owner_character_details','owner_character_details'),
                       ('character-playback.json','playback'), ('characters.json/synthesis_policies','synthesis_policies'),
                       ('characters.json/language','language'),
                       (current['alias_name'],'aliases')):
        compare(label, current[key], reference[key])
    for name, key in (('config.json', 'settings'), ('subtitle-profile.json', 'subtitle'),
                      ('dialogue-scheduler.json', 'scheduler')):
        if current[key] != reference[key]:
            result.append(f'{name}: settings differ')
    for key, name in reference['voice_names'].items():
        if current['voice_names'].get(key) != name:
            result.append('voice-display-names.json: missing or different voice name')
    for key, old in sorted(reference['review'].items()):
        new = current['review'].get(key)
        label = f'speaker-review.json/{_safe_key(key)}'
        if new is None:
            result.append(f'{label}: missing')
        elif old['status'] in ('pending','verify'):
            if new['status'] in ('pending','verify') and (
                    new['count'] < old['count'] or old['status']=='verify' and new['status']=='pending'):
                result.append(f'{label}: observation history differs')
        elif any(new.get(field) != old.get(field) for field in ('status','character_id','voice_id')):
            result.append(f"{label}: decision {old['status']} -> {new['status']}")
    for key in sorted(reference['hidden'] - current['hidden']):
        result.append(f'hidden-character-cards.json/{_safe_key(key)}: missing')

    annotations, old_annotations = current['annotations'], reference['annotations']
    if set(old_annotations['tags']) - set(annotations['tags']):
        result.append('cache-metadata.json: missing tags')
    purged = cache_metadata.purged_keys(current['receipts'])
    for key, old in old_annotations['entries'].items():
        if key in purged:
            continue
        new = annotations['entries'].get(key)
        if not new or not _preserves_cache_annotation(new, old):
            result.append(f'cache-metadata.json/{key}: missing or older annotations')

    current_pool, old_pool = current['pool'], reference['pool']
    for key in ('enabled','model'):
        if current_pool[key]!=old_pool[key]:
            result.append(f'npc-voice-pools.json/{key}: differs')
    for group, previous in old_pool['profiles'].items():
        new = current_pool['profiles'][group]
        index = {item['voice_id']:(i,item) for i,item in enumerate(new)}
        kept_positions = []
        for position, item in enumerate(previous, 1):
            found = index.get(item['voice_id'])
            if found is None:
                if approved_npc_removal != (group,position):
                    result.append(f'npc-voice-pools.json/{group} #{position}: missing')
            else:
                kept_positions.append(found[0])
                if found[1] != item:
                    result.append(f'npc-voice-pools.json/{group} #{position}: differs')
        if kept_positions != sorted(kept_positions):
            result.append(f'npc-voice-pools.json/{group}: order differs')
    for cache in CACHES:
        before, after = reference['caches'][cache], current['caches'][cache]
        receipts = current['receipts'][cache]
        for key, versions in reference['receipts'][cache].items():
            for identity, prior in versions.items():
                event = receipts.get(key, {}).get(identity)
                if event is None or event[1] < prior[1] or (event[1] == prior[1] and event != prior):
                    result.append(f'{cache}/{key}: cache operation history missing or older')
        removed = {key for key, pair in before.items()
                   if receipts.get(key, {}).get(':'.join(pair), ('restored',))[0] != 'restored'}
        for state, keys in (
                ('missing', before.keys()-after.keys()-removed),
                ('different bytes', {key for key in before.keys() & after.keys() if before[key]!=after[key]}-removed)):
            if keys:
                samples=', '.join(sorted(keys)[:3])
                result.append(f'{cache}: {len(keys)} pairs {state} ({samples})')
    return result


def _preserves_cache_annotation(new, old):
    if (new['plays'] < old['plays'] or new['last_used_ns'] < old['last_used_ns']
            or set(old['characters']) - set(new['characters'])
            or set(old.get('speaker_types', ())) - set(new.get('speaker_types', ()))
            or ('origin' in old and new.get('origin') != old['origin'])):
        return False
    for field in ('favorite', 'review'):
        revision = f'{field}_ns'
        if new[revision] < old[revision] or (new[revision] == old[revision] and new[field] != old[field]):
            return False
    for tag, stamp in old['tags'].items():
        current = new['tags'].get(tag, 0)
        if current != stamp and abs(current) <= abs(stamp):
            return False
    return True
