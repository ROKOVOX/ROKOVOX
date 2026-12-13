"""Approved-only, session-frozen NPC voice pools. Candidates are never loaded."""
from dataclasses import dataclass
import copy
import hashlib
import json
import math
from pathlib import Path
import re

from desktop_app.paths import DATA
from .registry import VoiceRoute

DEFAULT_PATH = DATA / 'npc-voice-pools.json'
PROFILES = ('feminine', 'masculine')
SETTINGS = {'speed','stability','similarity_boost','style','use_speaker_boost'}


@dataclass(frozen=True)
class PoolSelection:
    route: VoiceRoute | None
    settings: dict | None
    reason: str
    binding_key: str
    model: str | None = None


class NpcVoicePool:
    def __init__(self, config=None, error=None):
        self.config = copy.deepcopy(config if config is not None else dict(schema_version=1, enabled=False,
            model='eleven_flash_v2_5', profiles={p:[] for p in PROFILES}))
        self.error = error
        self.bindings = {}
        self._epoch = None
        self._validate()

    @classmethod
    def load(cls, path=None):
        try:
            config=json.loads(Path(path or DEFAULT_PATH).read_text(encoding='utf-8'))
            if not isinstance(config,dict): raise ValueError('NPC pool must be an object')
            return cls(config)
        except FileNotFoundError:
            return cls(error='npc_pool_not_configured')
        except (OSError,ValueError,TypeError,KeyError):
            return cls(error='npc_pool_invalid_config')

    def _validate(self):
        c=self.config
        if (not isinstance(c,dict) or c.get('schema_version')!=1 or type(c.get('enabled')) is not bool
                or c.get('model') not in {'eleven_flash_v2_5','eleven_v4_turbo'} or not isinstance(c.get('profiles'),dict)
                or set(c['profiles'])!=set(PROFILES)):
            raise ValueError('Invalid NPC pool config')
        all_ids=set()
        for profile in PROFILES:
            voices=c['profiles'][profile]
            if not isinstance(voices,list): raise ValueError('NPC profile must be a list')
            for voice in voices:
                if not isinstance(voice,dict) or voice.get('status') not in {'approved','candidate','disabled'}:
                    raise ValueError('Explicit NPC approval status required')
                vid=voice.get('voice_id')
                if not isinstance(vid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',vid) or vid in all_ids:
                    raise ValueError('Invalid/duplicate/cross-profile NPC voice ID')
                all_ids.add(vid)
                if not isinstance(voice.get('voice_name'),str) or not voice['voice_name'].strip():
                    raise ValueError('NPC voice name required')
                s=voice.get('settings')
                if c['model']=='eleven_v4_turbo':
                    if not isinstance(s,dict) or s:
                        raise ValueError('Turbo NPC voices require server defaults: settings={}')
                    continue
                if not isinstance(s,dict) or set(s)!=SETTINGS or type(s['use_speaker_boost']) is not bool:
                    raise ValueError('Exact approved voice settings required')
                for k in SETTINGS-{'use_speaker_boost'}:
                    if type(s[k]) not in (int,float) or not math.isfinite(s[k]):
                        raise ValueError('Invalid NPC setting')
                if s['speed']!=1.0 or any(not 0<=s[k]<=1 for k in ('stability','similarity_boost','style')):
                    raise ValueError('Unsupported NPC setting range')

    def approved(self, profile):
        if self.error or not self.config['enabled']: return []
        return [v for v in self.config['profiles'].get(profile,[]) if v['status']=='approved']

    def select(self, resolution, *, model, voice_binding_key=None):
        key=voice_binding_key or resolution.speaker_key
        skip=lambda reason: PoolSelection(None,None,reason,key)
        if resolution.character_id is not None or resolution.status=='REGISTRY':
            return skip('registry_priority')
        if not resolution.scope_allowed: return skip('scope_excluded')
        if resolution.status!='PROFILE_READY' or resolution.selected_profile not in PROFILES:
            return skip('voice_profile_unknown')
        if not re.fullmatch(r'scene:\d+:npc-(?:named|generic):[a-f0-9]{20}(?:@\d+)?',key):
            return skip('unreliable_speaker_binding')
        if self.error: return skip(self.error)
        if not self.config['enabled']: return skip('npc_pool_inactive')
        if model!=self.config['model']: return skip('npc_pool_model_mismatch')
        voices=self.approved(resolution.selected_profile)
        if not voices: return skip('npc_pool_no_approved_voice')
        epoch=key.split(':',2)[1]
        if epoch!=self._epoch:
            self.bindings.clear(); self._epoch=epoch
        if key not in self.bindings:
            if len(self.bindings)>=128:self.bindings.pop(next(iter(self.bindings)))
            # Stable full speaker/scene key; never random choice per subtitle.
            index=int(hashlib.sha256(key.encode('utf-8')).hexdigest(),16)%len(voices)
            self.bindings[key]=(resolution.selected_profile,voices[index])
        profile,voice=self.bindings[key]
        if profile!=resolution.selected_profile: return skip('npc_profile_binding_conflict')
        return PoolSelection(VoiceRoute(None,'unknown',voice['voice_name'],voice['voice_id'],
            'generic','npc_pool_'+resolution.selected_profile),dict(voice['settings']),'approved_npc_pool',key,
            self.config['model'])


def audio_file_key(speaker_key):
    """Scene keys contain colons; never put them in Windows WAV filenames."""
    return 'npc_'+hashlib.sha256(speaker_key.encode('utf-8')).hexdigest()[:24]
