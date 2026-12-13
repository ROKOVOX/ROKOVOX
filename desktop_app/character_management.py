"""Owner edits to the existing Registry, speaker review and VoiceProfile."""
import hashlib
import json
from pathlib import Path
import tempfile

from live_e2e.character_group import is_main_character, is_protagonist
from live_e2e.registry import CharacterRegistry, OWNER_DETAILS
from live_e2e.speaker_review import FILENAME as REVIEW, character_id, decide, record_link, record_removed_links
from live_e2e.voice_profiles import VoiceProfile
from live_e2e.synthesis_policy import POLICIES, encode_policies

from . import config_storage, voice_names
from .character_display import character_display_name
from .character_portraits import portrait_path
from .character_playback import FILENAME as PLAYBACK, PlaybackPreferences, validate as validate_playback

GROUPS = (('Основные', 'main'), ('Дополнительные', 'additional'))
PROFILE = 'voice-profile.json'


def card_group(registry, key):
    return 'main' if is_main_character(registry, key) else 'additional'


def card_name(registry, key, default=''):
    name = registry.characters.get(key, {}).get('display_name') or default
    return registry.character_details(key).get('display_name', character_display_name(registry, key, name))


def editor_details(registry, key):
    character = registry.characters.get(key, {})
    details = registry.character_details(key)
    name = card_name(registry, key)
    labels = details.get('labels')
    if labels is None:
        labels = list(dict.fromkeys(label for label in
                      (character.get('display_name', ''), *character.get('aliases', ()))
                      if label and registry.match_label(label, False) == (key, 1.0, False)))
    return name, labels, card_group(registry, key)


def load_cast(path, *, context=None):
    from live_e2e.game_profile import GameProfile

    context = context or GameProfile.open(path.parent, catalog=path)
    registry = CharacterRegistry(context=context)
    profile = context.voice_profile
    voice = (VoiceProfile.load(profile, game_id=context.game_id) if profile.exists()
             else VoiceProfile.empty(context.game_id))
    return registry.use_profile(registry.migrate_local_cast(voice), profile)


def _bytes(path):
    return path.read_bytes() if path.exists() else None


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')


class CharacterEdit:
    def __init__(self, registry, key=None):
        self.registry = registry
        self.key = key
        self.folder = registry.path.parent
        self.files = (registry.context.alias_filename, REVIEW, PROFILE, registry.path.name, PLAYBACK)
        self.original = {name: _bytes(self.folder / name) for name in self.files}
        self.original_portrait = _bytes(portrait_path(registry.game_id, key)) if key is not None else None

    def _check_source(self):
        if any(_bytes(self.folder / name) != raw for name, raw in self.original.items()):
            raise FileExistsError('Данные изменились. Откройте редактор заново.')

    def _portrait_change(self, key, portrait):
        path = portrait_path(self.registry.game_id, key)
        if _bytes(path) != self.original_portrait:
            raise FileExistsError('portrait_changed')
        path.parent.mkdir(parents=True, exist_ok=True)
        return path, portrait, self.original_portrait

    def save_card_details(self, portrait, voice_id, voice_name_change):
        self._check_source()
        with tempfile.TemporaryDirectory() as temporary:
            changes = []
            if portrait is not None:
                changes.append(self._portrait_change(self.key, portrait))
            if voice_name_change is not None:
                changes.append(self._stage_voice_name(Path(temporary), voice_id, voice_name_change))
            self._install(changes)

    def _stage_voice_name(self, stage, voice_id, voice_name_change):
        expected, name = voice_name_change
        if not voice_names.VOICE_ID.fullmatch(voice_id) or (name and not name.isprintable()):
            raise ValueError('Проверьте Voice ID и название голоса.')
        path = self.folder / voice_names.FILENAME
        previous = _bytes(path)
        staged = stage / voice_names.FILENAME
        if previous is not None:
            staged.write_bytes(previous)
        if voice_names.load(staged).get(voice_id, '') != expected:
            raise FileExistsError('Название голоса изменилось. Откройте редактор заново.')
        voice_names.rename(staged, voice_id, name)
        if _bytes(path) != previous:
            raise FileExistsError('Названия голосов изменились. Откройте редактор заново.')
        return path, _bytes(staged), previous

    def save(self, display_name, labels, voice_id, group, playback=None, *, link=None, protagonist=None,
             synthesis=None, description=None, portrait=None, voice_name_change=None):
        self._check_source()
        labels = [' '.join(label.strip().removesuffix(':').split()) for label in labels]
        if not display_name.strip() or not labels or not labels[0]:
            raise ValueError('Укажите отображаемое имя и игровую метку.')
        if len({self.registry.language.alias_key(label) for label in labels}) != len(labels):
            raise ValueError('Введены повторяющиеся игровые метки.')
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary)
            for name, raw in self.original.items():
                if raw is not None:
                    (stage / name).write_bytes(raw)
            catalog_path = stage / self.registry.path.name
            registry = CharacterRegistry(catalog_path, context=self.registry.context)
            key = self.key
            if key is None:
                if not voice_id:
                    raise ValueError('Укажите Voice ID персонажа.')
                decide(stage / REVIEW, registry, labels[0], 'named',
                       voice_id=voice_id, alias_confirmed=True)
                key = character_id(self.registry.language.alias_key(labels[0]))
                registry = CharacterRegistry(catalog_path, context=self.registry.context)
                if key not in registry.review_assignments:
                    raise ValueError('Не удалось закрепить игровую метку.')
            old_name, old_labels, old_group = editor_details(registry, key)
            catalog = json.loads(catalog_path.read_bytes())
            policies = dict(self.registry.synthesis_policies)
            if synthesis is not None:
                policies[key] = synthesis
            encoded = encode_policies(policies)
            migrated = catalog.get(POLICIES) != encoded
            catalog[POLICIES] = encoded
            details = dict(catalog.get(OWNER_DETAILS, {}).get(key, {}))
            if description is not None and description != details.get('description', ''):
                details['description'] = description
            if display_name != old_name:
                details['display_name'] = display_name
            if group != old_group:
                details['group'] = group
            was_protagonist = is_protagonist(registry, key)
            selected = was_protagonist if protagonist is None else bool(protagonist)
            selected = selected and group == 'main'
            if selected != was_protagonist or group != old_group:
                details['protagonist'] = selected
            if labels != old_labels:
                details['labels'] = labels
            if details != catalog.get(OWNER_DETAILS, {}).get(key, {}):
                catalog.setdefault(OWNER_DETAILS, {})[key] = details
                migrated = True
            if migrated:
                catalog_path.write_bytes(_json_bytes(catalog))

            validated = CharacterRegistry(catalog_path, context=self.registry.context)
            if labels != old_labels and any(validated.match_label(label, True) != (key, 1.0, False)
                                            for label in labels):
                raise ValueError('Проверьте уникальность игровых меток.')
            if link is not None:
                record_link(stage / REVIEW, link, key, language=validated.language)
            elif labels != old_labels:
                record_removed_links(stage / REVIEW, key, validated)
            profile_path = stage / PROFILE
            profile = (VoiceProfile.load(profile_path, game_id=validated.game_id) if profile_path.exists()
                       else VoiceProfile.empty(validated.game_id))
            stored_profile = profile
            profile = self.registry.migrate_local_cast(stored_profile)
            effective = validated.with_review_assignments(profile).data['assignments'].get(key, {})
            voice_changed = link is None and (effective.get('primary_voice_id', '') != voice_id or self.key is None)
            if voice_changed:
                entry = {**effective, 'primary_voice_id': voice_id, 'status': effective.get('status', 'approved')}
                profile.data['assignments'][key] = entry
            if voice_changed or profile is not stored_profile:
                raw = self.original[PROFILE]
                profile.save(profile_path, expected_sha256=hashlib.sha256(raw).hexdigest() if raw is not None else None)
            if playback is not None:
                path = stage / PLAYBACK
                if path.exists():
                    config_storage.read(path, validate_playback)
                PlaybackPreferences(path).save(key, *playback)
            changes = [(self.folder / name, _bytes(stage / name), self.original[name])
                       for name in self.files[1:]]
            if voice_name_change is not None:
                changes.append(self._stage_voice_name(stage, voice_id, voice_name_change))
            if portrait is not None:
                changes.append(self._portrait_change(key, portrait))
            self._check_source()
            self._install(changes)
        return key

    def link(self, label):
        name, labels, group = editor_details(self.registry, self.key)
        label = ' '.join(label.strip().removesuffix(':').split())
        if not label:
            raise ValueError('Укажите игровую метку.')
        if any(self.registry.language.alias_key(label) == self.registry.language.alias_key(old) for old in labels):
            raise ValueError('Метка уже закреплена за персонажем.')
        if not labels:
            raise ValueError('У выбранного персонажа нет основной игровой метки.')
        return self.save(name, [*labels, label], self.registry.resolve(self.key).voice_id or '',
                         group, link=label)

    def _install(self, changes):
        completed = []
        try:
            for path, raw, previous in changes:
                if raw is not None and raw != previous:
                    config_storage._atomic_replace(path, raw)
                    completed.append((path, previous))
        except OSError:
            for path, previous in reversed(completed):
                if previous is None:
                    path.unlink()
                else:
                    config_storage._atomic_replace(path, previous)
            raise
