"""Private review decisions and atomic identity/voice promotion."""
from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from .speaker_aliases import NPC_TARGETS
from .language import legacy_language
from .voice_profiles import VoiceProfile

FILENAME = 'speaker-review.json'
LIMIT = 1024
MAX_BYTES = 2 * 1024 * 1024
LINK_STATUSES = {'linked', 'unlinked'}
STATUSES = {'pending', 'verify', 'deferred', 'ocr_error', 'named', *LINK_STATUSES, *NPC_TARGETS}
CONFLICTS = {'conflicting_subtitle_label', 'uncertain_subtitle_label', 'duplicate_speaker_label',
             'contradictory_bound_voice_profile', 'untrusted_speaker_key'}


def valid_label(text):
    return legacy_language().valid_review_label(text)


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate review field')
        result[key] = value
    return result


def load(path, *, language=None):
    language = language or legacy_language()
    try:
        with Path(path).open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(raw) > MAX_BYTES:
        raise ValueError('Review file too large')
    data = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(data, dict) or set(data) != {'schema_version', 'labels'} or data['schema_version'] != 1:
        raise ValueError('Invalid review schema')
    rows = data['labels']
    if not isinstance(rows, dict) or len(rows) > LIMIT:
        raise ValueError('Invalid review size')
    keys = {'label', 'count', 'first', 'last', 'observed_voice', 'status', 'ocr_suspect'}
    characters = {}
    for key, row in rows.items():
        if not isinstance(row, dict) or not language.valid_review_label(row.get('label')) or language.alias_key(row['label']) != key:
            raise ValueError('Invalid review label')
        status = row.get('status')
        fields = keys | ({'character_id', 'voice_id'} if status == 'named' else
                         {'character_id'} if status in LINK_STATUSES else set())
        if (set(row) != fields or status not in STATUSES or type(row['count']) is not int
                or not 0 <= row['count'] <= 2**31-1 or type(row['ocr_suspect']) is not bool
                or any(not isinstance(row[field], str) or len(row[field]) > 64 for field in ('first','last'))
                or not isinstance(row['observed_voice'], str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{0,128}', row['observed_voice'])):
            raise ValueError('Invalid review entry')
        if status == 'named':
            character = row['character_id']
            if character != character_id(key) or character in characters:
                raise ValueError('Invalid review character')
            characters[character] = assignment(row)
        if status in LINK_STATUSES and (not isinstance(row['character_id'], str)
                                   or not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', row['character_id'])):
            raise ValueError('Invalid linked character')
    VoiceProfile({**VoiceProfile.empty().data, 'assignments': characters})
    return rows


def save(path, rows, *, language=None):
    path = Path(path)
    payload = json.dumps({'schema_version':1, 'labels':rows}, ensure_ascii=False, indent=2)
    if len(rows) > LIMIT or len(payload.encode('utf-8')) > MAX_BYTES:
        raise ValueError('Review limit reached')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload.encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            load(temporary, language=language)
            os.replace(temporary, path)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


def character_id(key):
    return 'review_' + hashlib.sha256(key.encode()).hexdigest()[:20]


def assignment(row):
    return dict(primary_voice_id=row['voice_id'], label=row['label'],
                status='approved', identity_status='confirmed')


def _row(label):
    return dict(label=label.strip().removesuffix(':').rstrip(), count=0, first='', last='', observed_voice='',
                status='pending', ocr_suspect=False)


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def conflicting_name(registry, label):
    normalized = registry.language.registry_key(label)
    key = registry.language.alias_key(label)
    return bool(registry.aliases.get(normalized) or character_id(key) in registry.characters or any(
        len(normalized) >= 4 and SequenceMatcher(None, normalized, name).ratio() >= .86
        for name in registry.aliases))


def decide(path, registry, label, status, *, voice_id='', alias_confirmed=False):
    language = registry.language
    if not language.valid_review_label(label) or status not in STATUSES or status in LINK_STATUSES:
        raise ValueError('Проверьте метку и действие.')
    key = language.alias_key(label)
    rows = load(path, language=language)
    row = rows.get(key, _row(label))
    if row['status'] in {'named', 'linked'}:
        raise ValueError('Этот персонаж уже утверждён. Голос можно изменить на его карточке.')
    if row['status'] == 'unlinked':
        row.pop('character_id')
    if key in registry.protected_labels or registry._exact_character(label) or (
            key in registry.speaker_aliases and registry.speaker_aliases[key] not in NPC_TARGETS):
        raise ValueError('Метка защищена существующим Registry или словарём.')
    if status in NPC_TARGETS and key in registry.base_speaker_aliases and (
            registry.base_speaker_aliases[key] != status and not alias_confirmed):
        raise ValueError('Подтвердите переклассификацию существующего алиаса.')
    if status=='named':
        if key in language.roles or key in registry.base_speaker_aliases:
            raise ValueError('Роль или существующий алиас нельзя закрепить как новое имя.')
        if row['count'] < 2 or row['ocr_suspect']:
            if not alias_confirmed:
                raise ValueError('Подтвердите имя по игровому кадру.')
        if conflicting_name(registry, label):
            raise ValueError('Имя совпадает или слишком похоже на существующую метку.')
        row.update(character_id=character_id(key), voice_id=voice_id)
    row['status']=status
    rows[key]=row
    save(path, rows, language=language)


def record_link(path, label, character, *, language=None):
    language = language or legacy_language()
    if not language.valid_review_label(label):
        raise ValueError('Проверьте игровую метку.')
    key = language.alias_key(label)
    rows = load(path, language=language)
    row = rows.get(key, _row(label))
    if row['status'] not in {'pending', 'verify', 'deferred', 'unlinked'}:
        raise ValueError('Метка уже имеет принятое решение.')
    rows[key] = {**row, 'status': 'linked', 'character_id': character}
    save(path, rows, language=language)


def record_removed_links(path, character, registry):
    language = registry.language
    rows = load(path, language=language)
    changed = False
    for row in rows.values():
        if (row['status'] == 'linked' and row['character_id'] == character
                and registry.match_label(row['label'], True) != (character, 1.0, False)):
            row['status'] = 'unlinked'
            changed = True
    if changed:
        save(path, rows, language=language)


class EncounterBatch:
    """Session-only accumulation. Persisted once after Stop, never per frame."""
    def __init__(self, registry):
        self.language = getattr(registry, "language", None) or legacy_language()
        self.blocked = (set(getattr(registry, 'speaker_aliases', {}))
                        | set(getattr(registry, 'rejected_speaker_labels', ()))
                        | self.language.roles | set(getattr(registry, 'protected_labels', ())))
        self.rows = {}
        self.appearances = set()

    def observe(self, cue, resolution):
        if resolution.character_id or not cue.speaker.startswith('npc-named:'):
            return
        label = cue.speaker_text
        if not isinstance(label, str) or len(label) > 80:
            return
        key = self.language.alias_key(label)
        if (key in self.blocked or not cue.bounds or cue.fuzzy_correction or cue.confidence != 1.0
                or not self.language.plausible_label(key)):
            return
        token = (key,cue.appearance_id)
        if token in self.appearances or len(self.appearances)>=8192:
            return
        self.appearances.add(token)
        row = self.rows.setdefault(key, _row(label))
        now = timestamp()
        row['count'] += 1
        row['first'] = row['first'] or now
        row['last'] = now
        row['ocr_suspect'] |= resolution.evidence in CONFLICTS

    def voice(self, label, voice_id):
        if label and (row := self.rows.get(self.language.alias_key(label))):
            row['observed_voice'] = voice_id

    def publish(self, path):
        if not self.rows:
            return
        rows = load(path, language=self.language)
        for key, new in self.rows.items():
            if key not in rows and len(rows)>=LIMIT:
                continue
            row = rows.setdefault(key, _row(new['label']))
            row['count'] = min(2**31-1, row['count']+new['count'])
            row['first'] = row['first'] or new['first']
            row['last'] = new['last']
            row['ocr_suspect'] |= new['ocr_suspect']
            if new['observed_voice']:
                row['observed_voice'] = new['observed_voice']
        save(path, rows, language=self.language)
