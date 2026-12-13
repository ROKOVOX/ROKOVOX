"""Data-driven character identity and explicit voice routing."""

from __future__ import annotations

import json
import copy
import hashlib
import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

from desktop_app.paths import DATA
from . import speaker_aliases
from .catalog_migration import project_catalog
from .character_group import is_protagonist, seed_classification
from .game_profile import GameProfile, UNCONFIGURED, validate_game_id
from .language import legacy_language
from .synthesis_policy import DEFAULT, POLICIES, project_policies

DEFAULT_PATH = DATA / "characters.json"
TIERS = {"main", "important", "minor", "unknown"}
STATUSES = {"primary", "temporary", "backup", "uncast", "generic", "unassigned"}
SCOPES = {'story','background','unknown'}
OWNER_DETAILS = 'owner_character_details'


def normalize(value: str) -> str:
    return legacy_language().registry_key(value)


@dataclass(frozen=True)
class VoiceRoute:
    character_id: str | None
    tier: str
    voice_name: str | None
    voice_id: str | None
    voice_status: str
    source: str


class CharacterRegistry:
    def __init__(self, path: Path | None = None, *, context: GameProfile | None = None):
        self.path = Path(path) if path is not None else context.catalog if context else DEFAULT_PATH
        if context is not None and context.game_id == UNCONFIGURED and not self.path.exists():
            self.data = dict(schema_version=1, game_id=UNCONFIGURED, characters=[],
                             generic_voices={}, fallback={})
        else:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        if self.data.get("schema_version") != 1:
            raise ValueError("Unsupported character registry")
        declared = self.data.get('game_id', UNCONFIGURED)
        if 'game_id' in self.data:
            validate_game_id(declared)
            if context is not None and declared != context.game_id:
                raise ValueError('Catalog belongs to a different game')
        self.context = context.at_catalog(self.path) if context else GameProfile(declared, self.path)
        self.game_id = self.context.game_id
        self.language = self.context.language(self.data)
        defaults = self.context.defaults
        self.protected_labels = frozenset(defaults.get('protected_labels', ()))
        self.fuzzy_exclusions = frozenset(defaults.get('fuzzy_exclusions', ()))
        self.data = project_catalog(self.data, defaults)
        self.characters = {}
        aliases = {}
        headers = defaults.get('exact_headers', {})
        canonical_labels = defaults.get('canonical_labels', {})
        self.exact_header_ids = frozenset(headers)
        self.exact_headers = {label.casefold(): key for key, labels in headers.items() for label in labels}
        for item in self.data["characters"]:
            if item.get('scope','unknown') not in SCOPES:
                raise ValueError('Invalid character scope')
            if item["id"] in self.characters or item["tier"] not in TIERS or item["voice_status"] not in STATUSES:
                raise ValueError("Invalid or duplicate character")
            if item["tier"] == "main" and not item.get("voice_id") and item['voice_status'] not in {'uncast','unassigned'}:
                raise ValueError("Main character requires a dedicated voice")
            if bool(item.get("voice_id")) != bool(item.get("voice_name")):
                raise ValueError("Voice ID and name must be assigned together")
            self.characters[item["id"]] = item
            canonical=canonical_labels.get(item['id']) if item.get('identity_status')!='provisional' else None
            for alias in [item["id"], item["display_name"], *item["aliases"], *([canonical] if canonical else [])]:
                key = self.language.registry_key(alias)
                if not key or key in aliases and aliases[key] != item["id"]:
                    raise ValueError(f"Ambiguous character alias: {alias}")
                aliases[key] = item["id"]
        self.aliases = aliases
        self.npc_overrides = {}
        self.speaker_aliases = speaker_aliases.load(
            self.context.aliases, self.characters, self._exact_character,
            retired=defaults.get('retired_aliases', {}), language=self.language,
            npc_overrides=self.npc_overrides)
        self.base_speaker_aliases = dict(self.speaker_aliases)
        self.review_assignments = {}
        self.rejected_speaker_labels = set()
        self._apply_speaker_review()
        for item in self.characters.values():
            seed_classification(item, defaults.get('classification', {}).get(item['id'], {}))
        self._apply_owner_details()
        self.synthesis_policies = project_policies(self.data, self)

    def synthesis_policy(self, character_id):
        return self.synthesis_policies.get(character_id, DEFAULT)

    def migrate_local_cast(self, profile):
        """Project the formerly approved provisional assignments on legacy profiles."""
        if POLICIES in self.data:
            return profile
        upgrades = self.context.defaults.get('legacy_cast_confirmations', {})
        if not upgrades:
            return profile
        data = copy.deepcopy(profile.data)
        for key, label in upgrades.items():
            entry = data['assignments'].get(key, {})
            if (entry.get('identity_status') == 'provisional' and entry.get('status') == 'approved'
                    and entry.get('label') == label):
                entry['identity_status'] = 'confirmed'
        return type(profile)(data) if data != profile.data else profile

    def _apply_owner_details(self):
        rows = self.data.get(OWNER_DETAILS, {})
        if not isinstance(rows, dict) or rows.keys() - self.characters.keys():
            raise ValueError('Некорректные пользовательские настройки персонажей.')
        for cid, row in rows.items():
            if not isinstance(row, dict) or row.keys() - {'display_name', 'group', 'labels', 'protagonist', 'description'}:
                raise ValueError('Некорректные настройки персонажа.')
            if not isinstance(row.get('description', ''), str):
                raise ValueError('Описание персонажа должно быть текстом.')
            if 'display_name' in row:
                name = row['display_name']
                if (not isinstance(name, str) or not name.strip() or len(name) > 80
                        or any(unicodedata.category(c).startswith('C') for c in name)):
                    raise ValueError('Укажите отображаемое имя длиной до 80 символов.')
            if 'group' in row and row['group'] not in ('main', 'additional'):
                raise ValueError('Выберите группу персонажа.')
            if 'group' in row:
                self.characters[cid]['card_group'] = row['group']
            if 'protagonist' in row:
                if type(row['protagonist']) is not bool:
                    raise ValueError('Некорректный признак главного героя.')
                self.characters[cid]['protagonist'] = row['protagonist']
            if 'labels' not in row:
                continue
            labels = row['labels']
            if not isinstance(labels, list) or not 1 <= len(labels) <= 16 or not all(map(self.language.valid_review_label, labels)):
                raise ValueError('Проверьте игровую и альтернативные метки.')
            for label in labels:
                key = self.language.alias_key(label)
                normalized = self.language.registry_key(label)
                if (not normalized or self.aliases.get(normalized, cid) != cid
                        or self.exact_headers.get(label.casefold(), cid) != cid
                        or self.speaker_aliases.get(key, cid) != cid
                        or key in self.language.roles
                        or (key in self.protected_labels and self.base_speaker_aliases.get(key) != cid)
                        or key in self.rejected_speaker_labels):
                    raise ValueError(f'Игровая метка «{label}» уже используется или защищена.')
                self.aliases[normalized] = cid
        for cid, row in rows.items():
            if 'labels' not in row:
                continue
            labels = row['labels']
            retained = {self.language.registry_key(cid), *map(self.language.registry_key, labels)}
            self.aliases = {key: value for key, value in self.aliases.items() if value != cid or key in retained}
            self.exact_headers = {key: value for key, value in self.exact_headers.items() if value != cid}
            self.exact_headers.update({label.casefold(): cid for label in labels})
            # External aliases keep their authority. Review history keeps the
            # original observation key even when the owner changes its header.
            self.speaker_aliases = {key: value for key, value in self.speaker_aliases.items()
                                    if value != cid or key in self.base_speaker_aliases}

    def character_details(self, cid):
        return self.data.get(OWNER_DETAILS, {}).get(cid, {})

    def _apply_speaker_review(self):
        from .speaker_review import FILENAME, assignment, load
        try:
            rows = load(self.path.with_name(FILENAME), language=self.language)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            logging.getLogger(__name__).warning('speaker_review_unavailable; review decisions disabled')
            return
        for key, row in rows.items():
            label = row['label']
            normalized = self.language.registry_key(label)
            if (not normalized or normalized in self.aliases or key in self.protected_labels or key in self.npc_overrides
                    or (key in self.base_speaker_aliases
                        and self.base_speaker_aliases[key] not in speaker_aliases.NPC_TARGETS)):
                continue
            if row['status'] in speaker_aliases.NPC_TARGETS:
                self.speaker_aliases[key] = row['status']
            elif row['status'] == 'ocr_error' and key not in self.base_speaker_aliases:
                self.rejected_speaker_labels.add(key)
            elif row['status'] == 'named' and key not in self.base_speaker_aliases:
                cid = row['character_id']
                if cid in self.characters:
                    continue
                item = dict(id=cid, display_name=label, aliases=[label], gender=None, tier='unknown',
                            scope='unknown', voice_id=None, voice_name=None, voice_status='unassigned',
                            identity_status='confirmed', identity_evidence='owner_reviewed_header')
                self.data['characters'].append(item)
                self.characters[cid] = item
                self.exact_headers[label.casefold()] = cid
                self.exact_header_ids |= {cid}
                self.aliases[normalized] = cid
                self.speaker_aliases[key] = cid
                self.review_assignments[cid] = assignment(row)

    def _exact_character(self, text):
        exact = self.exact_headers.get(text.strip().casefold())
        if exact:
            return exact
        character = self.aliases.get(self.language.registry_key(text))
        return character if character not in self.exact_header_ids else None

    def match_label(self, text, allow_npc):
        """Match a delimited header after the Gate's existing checks."""
        from .speaker_labels import provisional_speaker

        key = self.language.alias_key(text)
        if (exact := self._exact_character(text)) is not None:
            return exact, 1.0, False
        if key in self.speaker_aliases:
            target = self.speaker_aliases[key]
            if target in self.characters:
                return target, 1.0, False
            if target is None:
                return None, 0.0, False
        elif key in self.protected_labels:
            return None, 0.0, False
        speaker, confidence, corrected = self.match(text)
        if speaker is None and allow_npc:
            speaker = provisional_speaker(text, self.speaker_aliases, language=self.language)
            if speaker is not None:
                return speaker, 1.0, False  # Syntax confidence, not person identity.
        return speaker, confidence, corrected

    def npc_target(self, label):
        """Report the configured designation if this label actually resolves as a generic NPC."""
        from .speaker_labels import label_profile

        profile = label_profile(label, self.speaker_aliases, language=self.language)
        if profile is None or not profile.generic:
            return None
        speaker, _, _ = self.match_label(label, allow_npc=True)
        if speaker and speaker.startswith('npc-generic:'):
            return next((target for target, name in speaker_aliases.NPC_TARGETS.items() if name == profile.profile), None)
        return None

    def match(self, text: str) -> tuple[str | None, float, bool]:
        if (exact := self._exact_character(text)) is not None:
            return exact, 1.0, False
        sample = self.language.registry_key(text)
        if not sample:
            return None, 0.0, False
        if sample in self.aliases:
            return None, 0.0, False
        key = self.language.alias_key(text)
        # External and unverified headers must not fuzzy-match a cast name.
        if (sample in self.language.reserved_labels or sample in self.fuzzy_exclusions
                or key in self.speaker_aliases or key in self.protected_labels):
            return None, 0.0, False
        scores = sorted(((max(SequenceMatcher(None, sample, alias).ratio()
                              for alias, person in self.aliases.items() if person == char_id), char_id)
                         for char_id in self.characters if char_id not in self.exact_header_ids), reverse=True)
        if not scores:
            return None, 0.0, False
        best, character = scores[0]
        runner_up = scores[1][0] if len(scores) > 1 else 0.0
        if best < 0.74 or best - runner_up < 0.12:
            return None, best, False
        return character, best, True

    def character_scope(self, character_id):
        item=self.characters.get(character_id)
        if item is None: return 'unknown'
        # Legacy user registries need no migration; only the two confirmed leads
        # have a built-in story classification. Tier/name/gender imply nothing.
        return 'story' if is_protagonist(self, character_id) else item.get('scope', 'unknown')

    def resolve(self, character_id: str | None, gender_hint: str | None = None) -> VoiceRoute:
        character = self.characters.get(character_id) if character_id else None
        if character and character.get("voice_id") and character["voice_status"] not in {"uncast", "unassigned"}:
            return VoiceRoute(character_id, character["tier"], character["voice_name"],
                              character["voice_id"], character["voice_status"], "dedicated")
        tier = character["tier"] if character else "unknown"
        gender = character.get("gender") if character else gender_hint
        if gender not in {"male", "female"}:
            return VoiceRoute(character_id, tier, None, None, "unassigned", "no_voice_assigned")
        fallback = self.data["fallback"]
        policy_key = ("uncast_important_" if tier == "important" else "unknown_") + gender
        slot_name = fallback.get(policy_key)
        slot = self.data["generic_voices"].get(slot_name, {})
        if slot.get("voice_id"):
            return VoiceRoute(character_id, tier, slot["voice_name"], slot["voice_id"],
                              "generic", slot_name)
        if gender == "male" and slot_name == "generic_male":
            temporary = fallback.get("temporary_male_fallback", {})
            if temporary.get("voice_id"):
                return VoiceRoute(character_id, tier, temporary["voice_name"], temporary["voice_id"],
                                  temporary["voice_status"], "temporary_male_fallback")
        return VoiceRoute(character_id, tier, None, None, "unassigned", "no_voice_assigned")

    def save(self) -> None:
        if hasattr(self, '_profile_path'):
            # GUI voice edits change only this user's profile, never identity data.
            if self._identity_data(self.data) != self._identity_snapshot:
                raise ValueError('Voice profile cannot change character identity')
            from .voice_profiles import VoiceProfile
            data = copy.deepcopy(self._profile.data)
            for item in self.data['characters']:
                key = item['id']
                if not item.get('voice_id') or item['voice_status'] in {'uncast','unassigned'}:
                    data['assignments'].pop(key,None)
                    continue
                entry = data['assignments'].setdefault(key,{})
                entry.update(primary_voice_id=item['voice_id'],label=item['voice_name'],
                             voice_status=item['voice_status'])
                entry.setdefault('status','approved')
            profile = VoiceProfile(data)
            profile.save(self._profile_path,expected_sha256=self._profile_digest)
            self._profile = profile
            self._profile_digest = hashlib.sha256(self._profile_path.read_bytes()).hexdigest()
            _load_default.cache_clear()
            return
        # Validate the complete edit before replacing the visible registry.
        temporary = self.path.with_suffix(".json.tmp")
        try:
            temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            CharacterRegistry(temporary, context=self.context)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
        _load_default.cache_clear()

    @staticmethod
    def _identity_data(data):
        voice_fields={'voice_id','voice_name','voice_status','voice_alternatives'}
        return [{k:v for k,v in p.items() if k not in voice_fields} for p in data['characters']]

    def use_profile(self, profile, path=None):
        """Project voices onto known identities; never create labels from casting."""
        profile = self.with_review_assignments(profile)
        self.data = copy.deepcopy(self.data)
        self.characters = {p['id']:p for p in self.data['characters']}
        for item in self.characters.values():
            entry = profile.data['assignments'].get(item['id'],{})
            assigned = (entry.get('identity_status','confirmed') == 'confirmed'
                        and entry.get('primary_voice_id'))
            item.update(voice_id=entry['primary_voice_id'] if assigned else None,
                        voice_name=entry.get('label',item['display_name']) if assigned else None,
                        voice_status=entry.get('voice_status','primary') if assigned else 'unassigned')
        # No inheritance from old generic/TEMP slots when an external profile is used.
        for slot in self.data['generic_voices'].values():
            slot.update(voice_id=None,voice_name=None,voice_status='unassigned')
        self.data['fallback']['temporary_male_fallback']={}
        self._profile=profile
        if path is not None:
            self._profile_path=Path(path)
            try:
                self._profile_digest=hashlib.sha256(self._profile_path.read_bytes()).hexdigest() if self._profile_path.exists() else None
            except OSError:
                self._profile_digest=None  # Unreadable existing file will fail save conflict checks.
            self._identity_snapshot=copy.deepcopy(self._identity_data(self.data))
        return self

    def with_review_assignments(self, profile):
        profile.require_game(self.game_id)
        if not self.review_assignments:
            return profile
        from .voice_profiles import VoiceProfile
        return VoiceProfile({**profile.data, 'assignments': {
            **self.review_assignments, **profile.data['assignments'],
        }})


@lru_cache(maxsize=4)
def _load_default(context, stamps):
    from .voice_profiles import VoiceProfile, load_or_migrate

    registry = CharacterRegistry(context=context)
    path = context.voice_profile
    if context.game_id == UNCONFIGURED and stamps[0] == -1:
        return registry.use_profile(VoiceProfile.empty(UNCONFIGURED), path)
    try:
        profile = load_or_migrate(path, context.catalog, registry.data, game_id=context.game_id)
        registry.profile_status = 'loaded'
    except (OSError, ValueError, TypeError, KeyError):
        logging.getLogger(__name__).warning('voice_profile_unavailable; assignments disabled')
        profile = VoiceProfile.empty(context.game_id)
        registry.profile_status = 'unavailable'
    return registry.use_profile(registry.migrate_local_cast(profile), path)


def default_registry(context: GameProfile | None = None) -> CharacterRegistry:
    from .speaker_review import FILENAME

    context = context or GameProfile.open(DEFAULT_PATH.parent, catalog=DEFAULT_PATH)
    paths = (context.catalog, context.voice_profile, context.catalog.with_name(FILENAME), context.aliases)
    stamps = tuple(path.stat().st_mtime_ns if path.exists() else -1 for path in paths)
    return _load_default(context, stamps)
