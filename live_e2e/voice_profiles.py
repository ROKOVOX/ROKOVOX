"""External, versioned user casting. No speaker aliases, provider or cache I/O."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import uuid


from .game_profile import UNCONFIGURED, validate_game_id


class VoiceProfile:
    def __init__(self, data):
        self.data = copy.deepcopy(data)
        if (not isinstance(data, dict) or set(data) !=
                {'schema_version','game_id','display_name','assignments'} or
                data['schema_version'] != 1):
            raise ValueError('Invalid voice profile schema/game')
        validate_game_id(data['game_id'])
        self._label(data['display_name'])
        if not isinstance(data['assignments'], dict) or len(data['assignments']) > 1000:
            raise ValueError('Invalid voice assignments')
        for key, entry in data['assignments'].items():
            if not isinstance(key,str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,79}', key):
                raise ValueError('Invalid character ID')
            if not isinstance(entry,dict) or set(entry) - {
                    'primary_voice_id','backup_voice_id','label','status','voice_status','identity_status'}:
                raise ValueError('Invalid assignment fields')
            for field in ('primary_voice_id','backup_voice_id'):
                value = entry.get(field)
                if value is not None and (not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',value)):
                    raise ValueError('Invalid voice ID')
            if not entry.get('primary_voice_id') or entry.get('status') not in {'approved','provisional','legacy'}:
                raise ValueError('Invalid primary/status')
            if entry.get('identity_status','confirmed') not in {'confirmed','provisional'}:
                raise ValueError('Invalid identity status')
            if entry.get('voice_status','primary') not in {'primary','temporary','backup','generic'}:
                raise ValueError('Invalid voice status')
            if 'label' in entry: self._label(entry['label'])

    @staticmethod
    def _label(value):
        if not isinstance(value,str) or not value.strip() or len(value)>160 or any(c in value for c in '\r\n\\/:'):
            raise ValueError('Invalid profile label')

    @property
    def game_id(self):
        return self.data['game_id']

    def require_game(self, game_id):
        if game_id is not None and self.game_id != game_id:
            raise ValueError('Voice profile belongs to a different game')
        return self

    @classmethod
    def empty(cls, game_id=UNCONFIGURED):
        return cls(dict(schema_version=1,game_id=game_id,display_name='My cast',assignments={}))

    @classmethod
    def load(cls,path, *, game_id=None):
        if Path(path).stat().st_size > 1024*1024:
            raise ValueError('Profile too large')
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result: raise ValueError('Duplicate profile field')
                result[key]=value
            return result
        return cls(json.loads(Path(path).read_text(encoding='utf-8-sig'),object_pairs_hook=unique)).require_game(game_id)

    def save(self,path,*,expected_sha256=None):
        """Explicit replacement only, with conflict check and untouched backup.

        Single-app-writer foundation, not a cross-process transactional store.
        """
        VoiceProfile(self.data)
        path=Path(path)
        path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():
            raw=path.read_bytes()
            if expected_sha256 is None or hashlib.sha256(raw).hexdigest()!=expected_sha256:
                raise FileExistsError('Voice profile conflict')
            backup=path.with_name(path.stem+'.backup.json')
            backup.write_bytes(raw)
        elif expected_sha256 is not None:
            raise FileExistsError('Voice profile removed')
        temp=path.with_name('.voice-profile-'+uuid.uuid4().hex+'.tmp')
        try:
            temp.write_text(json.dumps(self.data,ensure_ascii=False,indent=2),encoding='utf-8')
            os.replace(temp,path)
        finally:
            temp.unlink(missing_ok=True)


def legacy_profile(data, *, game_id):
    """Registry is the legacy routing authority; stale config.voices never wins."""
    result=VoiceProfile.empty(game_id).data
    result['display_name']='Migrated user cast'
    for item in data['characters']:
        if item.get('voice_id') and item.get('voice_status') not in {'uncast','unassigned'}:
            result['assignments'][item['id']]=dict(primary_voice_id=item['voice_id'],
                label=item['voice_name'],status='legacy',voice_status=item['voice_status'])
    return VoiceProfile(result)


def load_or_migrate(path,registry_path,data, *, game_id):
    path=Path(path)
    if path.exists():
        return VoiceProfile.load(path, game_id=game_id)  # Corrupt profile NEVER reimports old voices.
    profile=legacy_profile(data, game_id=game_id)
    if profile.data['assignments']:
        backup=Path(registry_path).with_name('characters.before-voice-profile.json')
        if not backup.exists():
            with backup.open('xb') as stream:
                stream.write(Path(registry_path).read_bytes())
    profile.save(path)
    return profile
