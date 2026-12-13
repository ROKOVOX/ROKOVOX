"""Bounded temporary *voice* continuity; never establishes NPC identity."""
import hashlib


class DialogueVoiceBinding:
    def __init__(self):
        self.episode=None;self.slots={};self.sequence=0

    def observe_visible(self,keys,now_s):
        for slot in self.slots.values():
            if slot['block'] in keys:slot['seen']=now_s

    def choose(self,resolution,*,now_s,episode,lane,visible_profiles,scene_change=False):
        if scene_change or episode!=self.episode:
            self.slots.clear();self.episode=episode
        profile=resolution.selected_profile;key=resolution.speaker_key
        if resolution.status!='PROFILE_READY' or profile not in {'feminine','masculine'}:
            return None,'voice_profile_unknown'
        if ':npc-generic:' not in key:return key,'explicit_label_binding'
        competing=any(k!=key and p==profile for k,p in visible_profiles.items())
        if competing:
            self.slots.pop(profile,None)
            return None,'overlapping_competing_npc'
        old=self.slots.get(profile)
        if old and lane==old['lane'] and 0<=now_s-old['seen']<=3:
            old.update(block=key,seen=now_s)
            return old['voice_key'],'temporary_compatible_turn'
        self.sequence+=1
        digest=hashlib.sha256(f'voice-role:{profile}:{self.sequence}'.encode()).hexdigest()[:20]
        voice_key=f'scene:{episode}:npc-generic:{digest}@{self.sequence}'
        self.slots[profile]=dict(block=key,seen=now_s,lane=lane,voice_key=voice_key)
        return voice_key,'new_temporary_role_not_identity'
