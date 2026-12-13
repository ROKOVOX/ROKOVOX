"""Portable projections of the JSON data owned by a game."""

from copy import deepcopy
from hashlib import sha256
import re

from live_e2e import speaker_aliases, speaker_review
from live_e2e.game_profile import GameProfile
from live_e2e.npc_voice_pool import NpcVoicePool
from live_e2e.registry import CharacterRegistry, OWNER_DETAILS
from live_e2e.subtitle_gate import SubtitleProfile
from live_e2e.synthesis_policy import SynthesisPolicy, encode_policies
from live_e2e.voice_profiles import VoiceProfile, legacy_profile

from . import cache_transfer as transfer, character_playback, voice_names
from .cache_metadata import CHARACTER_ID


MAX_JSON = 4 * 1024**2
JSON_COMPONENTS = frozenset({'config', 'cards', 'voices', 'npc', 'decisions', 'annotations'})
CONFIG_TYPES = {
    **dict.fromkeys(('character_scope_mode', 'cache_character_scope', 'model', 'lexicon_mode',
                     'turbo_connection_mode', 'voice_preview_phrase'), (str,)),
    **dict.fromkeys(('adaptive_speed', 'previous_text', 'dry_run', 'cache_only', 'use_tts_cache',
                     'tts_resilience', 'streaming_tempo'), (bool,)),
    **dict.fromkeys(('speed', 'ocr_fps', 'stabilize_s'), (int, float)),
    **dict.fromkeys(('elevenlabs_credit_reserve', 'elevenlabs_session_credit_limit',
                     'max_new_chars_per_session'), (int, type(None))),
    'ocr_region': (list,),
}
CARD_FIELDS = frozenset({
    'id', 'display_name', 'aliases', 'tier', 'scope', 'gender', 'card_group', 'protagonist',
    'protagonist_order', 'recurring_turbo', 'identity_status', 'approved_speaker_header',
    'allow_provisional_profile',
})
DECISIONS = {'named', 'linked', 'ocr_error', *speaker_aliases.NPC_TARGETS}
PRIVATE_TEXT = re.compile(
    r'(?i)(?:\b[A-Z]:[\\/]|\\\\|(?:^|\s)/(?:[^\s/]+/)+[^\s/]+|\bfile:|\bsocks5h?://|'
    r'\b(?:ELEVENLABS_API_KEY|Authorization)\s*[:=]|\bsk[_-][A-Za-z0-9]{20,}|'
    r'\b\d{8}-\d{6}-\d{6}-[a-f0-9]{8}\b)'
)


def fields(value, expected):
    if not isinstance(value, dict) or set(value) != set(expected):
        raise ValueError('Invalid profile component fields')


def private_text_check(value):
    if isinstance(value, str) and PRIVATE_TEXT.search(value):
        raise ValueError('Profile contains a local path, credential or session identifier')
    if isinstance(value, dict):
        for key, child in value.items():
            private_text_check(key)
            private_text_check(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            private_text_check(child)


def read_json(path, default=None):
    path = transfer.trash._safe(path)
    try:
        with path.open('rb') as stream:
            raw = stream.read(MAX_JSON + 1)
    except FileNotFoundError:
        if default is not None:
            return default
        raise
    if len(raw) > MAX_JSON:
        raise ValueError('Oversized game profile JSON')
    return transfer._decode(raw)


def load_registry(profile):
    read_json(profile.catalog)
    transfer.trash._safe(profile.aliases)
    transfer.trash._safe(profile.root / speaker_review.FILENAME)
    registry = CharacterRegistry(context=profile)
    speaker_review.load(profile.root / speaker_review.FILENAME, language=registry.language)
    if profile.aliases.exists():
        with profile.aliases.open('rb') as stream:
            raw = stream.read(65537)
        speaker_aliases.parse(raw, registry.characters, registry._exact_character,
                              retired=profile.defaults.get('retired_aliases'), language=registry.language)
    return registry


def registry_labels(registry):
    labels = dict(registry.aliases)
    labels.update((registry.language.registry_key(label), key)
                  for label, key in registry.exact_headers.items() if key in registry.characters)
    return labels


def identities(registry):
    """Hash the actual speaker labels and omit aliases supplied only by the ID."""
    labels = {key: set() for key in registry.characters}
    for label, key in registry_labels(registry).items():
        row = registry.characters[key]
        declared = (row['display_name'], *row['aliases'], *registry.character_details(key).get('labels', ()))
        if label and (label != registry.language.registry_key(key)
                      or any(label == registry.language.registry_key(text) for text in declared)):
            labels[key].add(label)
    return {key: sha256(transfer._json(sorted(values))).hexdigest()
            for key, values in labels.items() if values}


def cards(registry):
    details = deepcopy(registry.data.get(OWNER_DETAILS, {}))
    for key in registry.review_assignments:
        # A reviewed character is materialized in the portable catalog with its existing ID.
        exact = [label for label, target in registry.exact_headers.items() if target == key]
        if exact:
            details.setdefault(key, {}).setdefault('labels', registry.characters[key]['aliases'])
    return dict(characters=[{key: value for key, value in row.items() if key in CARD_FIELDS}
                            for row in registry.characters.values()], details=details,
                aliases={key: target for key, target in registry.base_speaker_aliases.items()
                         if target not in speaker_aliases.NPC_TARGETS and key not in registry.npc_overrides})


def voices(registry):
    profile = registry.context
    path = transfer.trash._safe(profile.voice_profile)
    cast = (VoiceProfile.load(path, game_id=profile.game_id) if path.exists()
            else legacy_profile(registry.data, game_id=profile.game_id))
    cast = registry.with_review_assignments(registry.migrate_local_cast(cast))
    playback = read_json(profile.root / character_playback.FILENAME, dict(schema_version=1, characters={}))
    names = read_json(profile.root / voice_names.FILENAME, dict(schema_version=1, names={}))
    return dict(cast=cast.data, playback=playback, synthesis=encode_policies(registry.synthesis_policies), names=names)


def config(registry):
    root = registry.context.root
    settings = read_json(root / 'config.json', {})
    return dict(settings={key: value for key, value in settings.items() if key in CONFIG_TYPES},
                display_name=registry.data.get('display_name'), language=registry.data.get('language', {}),
                subtitle=read_json(root / 'subtitle-profile.json', {}),
                scheduler=read_json(root / 'dialogue-scheduler.json', {}))


def npc(registry):
    pools = read_json(registry.context.root / 'npc-voice-pools.json', NpcVoicePool().config)
    pools = {key: pools[key] for key in ('schema_version', 'enabled', 'model', 'profiles')}
    pools['profiles'] = {
        group: [{key: row[key] for key in ('voice_id', 'voice_name', 'status', 'settings')} for row in rows]
        for group, rows in pools['profiles'].items()
    }
    aliases = {key: target for key, target in registry.speaker_aliases.items()
               if target in speaker_aliases.NPC_TARGETS or key in registry.npc_overrides}
    return dict(pools=pools, aliases=speaker_aliases.store_rows(aliases, registry.npc_overrides))


def decisions(registry, *, include_overridden_npc=False):
    rows = speaker_review.load(registry.context.root / speaker_review.FILENAME, language=registry.language)
    return {key: {field: row[field] for field in ('label', 'status', 'character_id') if field in row}
            for key, row in rows.items() if row['status'] in DECISIONS
            and (include_overridden_npc or row['status'] not in speaker_aliases.NPC_TARGETS
                 or key not in registry.npc_overrides)}


def validate_cards(data, game_id, language, stage):
    fields(data, {'characters', 'details', 'aliases'})
    if not isinstance(data['characters'], list) or not isinstance(data['details'], dict):
        raise ValueError('Invalid cards')
    characters = []
    for row in data['characters']:
        if (not isinstance(row, dict) or row.keys() - CARD_FIELDS
                or not CHARACTER_ID.fullmatch(row.get('id', ''))
                or not isinstance(row.get('display_name'), str) or not row['display_name'].strip()
                or not isinstance(row.get('aliases'), list)
                or not all(isinstance(alias, str) for alias in row['aliases'])):
            raise ValueError('Invalid character card')
        characters.append(dict(row, voice_id=None, voice_name=None, voice_status='unassigned'))
    catalog = stage / 'characters.json'
    catalog.write_bytes(transfer._json(dict(schema_version=1, game_id=game_id, language=language,
                                            characters=characters, generic_voices={}, fallback={},
                                            owner_character_details=data['details'])))
    registry = CharacterRegistry(context=GameProfile(game_id, catalog))
    if set(registry.characters) != {row['id'] for row in characters}:
        raise ValueError('Archive omits game-defined identities')
    if any(target is not None and target not in registry.characters for target in data['aliases'].values()):
        raise ValueError('Invalid named alias target')
    speaker_aliases.parse(transfer._json(dict(schema_version=1, aliases=data['aliases'])), registry.characters,
                          registry._exact_character, language=registry.language)
    return registry


def validate_npc(data, language, registry):
    fields(data, {'pools', 'aliases'})
    pools = data['pools']
    fields(pools, {'schema_version', 'enabled', 'model', 'profiles'})
    if type(pools['schema_version']) is not int:
        raise ValueError('Invalid NPC-pool schema')
    for rows in pools['profiles'].values():
        for row in rows:
            fields(row, {'voice_id', 'voice_name', 'status', 'settings'})
    NpcVoicePool(pools)
    if not all(isinstance(value, dict) or isinstance(value, str) and value in speaker_aliases.NPC_TARGETS
               for value in data['aliases'].values()):
        raise ValueError('Invalid NPC alias target')
    speaker_aliases.parse(transfer._json(dict(schema_version=1, aliases=data['aliases'])), (),
                          registry._exact_character if registry else lambda _: None, language=language)


def validate_voices(data, game_id):
    fields(data, {'cast', 'playback', 'synthesis', 'names'})
    if any(type(data[key]['schema_version']) is not int for key in ('cast', 'names')):
        raise ValueError('Invalid voice component schema')
    cast = VoiceProfile(data['cast']).require_game(game_id)
    character_playback.validate(data['playback'])
    voice_names.validate(data['names'])
    for key, payload in data['synthesis'].items():
        settings = dict(payload)
        revision = settings.pop('cache_revision', None)
        if not CHARACTER_ID.fullmatch(key) or revision is not None and (type(revision) is not int or revision != 1):
            raise ValueError('Invalid synthesis policy ID or revision')
        SynthesisPolicy(**settings)
    return set(cast.data['assignments']) | set(data['playback']['characters']) | set(data['synthesis'])


def validate_config(data, game_id):
    from live_e2e.character_scope import ScopeMode
    from .session import _prepare_config
    from .dialogue import DialoguePolicy
    from .voice_preview import PHRASE_KEY, validate_phrase

    fields(data, {'settings', 'display_name', 'language', 'subtitle', 'scheduler'})
    settings = data['settings']
    if not isinstance(settings, dict) or settings.keys() - CONFIG_TYPES.keys():
        raise ValueError('Unsupported portable game settings')
    defaults = dict(ocr_region=[0, 0, 1920, 1080], speed=1.0, adaptive_speed=False, previous_text=False, voices={})
    for key, value in settings.items():
        expected = CONFIG_TYPES[key]
        if type(value) not in expected:
            raise ValueError('Invalid portable setting type')
    _prepare_config({**defaults, **settings})
    if 'character_scope_mode' in settings:
        ScopeMode(settings['character_scope_mode'])
    if settings.get('turbo_connection_mode', 'legacy') not in ('legacy', 'persistent'):
        raise ValueError('Invalid Turbo connection mode')
    if PHRASE_KEY in settings:
        validate_phrase(settings[PHRASE_KEY])
    if data['display_name'] is not None:
        from .game_storage import _game_name
        _game_name(data['display_name'])
    SubtitleProfile(**data['subtitle'])
    policy = DialoguePolicy(**data['scheduler'])
    if any(not CHARACTER_ID.fullmatch(key) for key in policy.priority_overrides):
        raise ValueError('Invalid scheduler character ID')
    return GameProfile(game_id, None).language({'language': data['language']})


def validate_decisions(data, language, stage):
    if not isinstance(data, dict):
        raise ValueError('Invalid decisions')
    rows = {}
    for key, row in data.items():
        status = row.get('status')
        if status not in DECISIONS:
            raise ValueError('Only confirmed decisions are portable')
        identity = status in {'named', 'linked'}
        fields(row, {'label', 'status', 'character_id'} if identity else {'label', 'status'})
        rows[key] = {**speaker_review._row(row['label']), **row}
        if status == 'named':
            # The legacy review validator requires a voice. Actual assignments are a separate component.
            rows[key]['voice_id'] = 'validation-only'
    review = stage / speaker_review.FILENAME
    review.write_bytes(transfer._json(dict(schema_version=1, labels=rows)))
    speaker_review.load(review, language=language)
    return {row['character_id'] for row in data.values() if 'character_id' in row}
