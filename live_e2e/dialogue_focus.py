"""Conservative local admission evidence. No text/pitch/name importance guesses."""
from collections import deque,Counter
from dataclasses import dataclass
from enum import Enum
import math
from .character_group import is_protagonist


class FocusState(str,Enum):
    IDLE='IDLE'
    ACTIVE='ACTIVE'
    PROVISIONAL='PROVISIONAL'
    UNCERTAIN='IDLE'  # Compatibility name; no fifth runtime state.
    BACKGROUND='BACKGROUND'


def trusted_named(registry,speaker):
    item=registry.characters.get(speaker,{})
    if item.get('identity_status')=='provisional':return False
    return bool(item and (is_protagonist(registry, speaker) or
        item.get('identity_status')=='confirmed' or item.get('identity_evidence') or
        item.get('tier') in {'main','important'}))


@dataclass(frozen=True)
class VerifiedDialogueContext:
    """Explicit reviewed context contract, NOT supplied by current live capture.

    A scene epoch/nearby lead cue alone does not establish this evidence.
    """
    scene_key: str
    participants: frozenset[str]
    anchor_character: str | None
    provenance: str
    story_exchange: bool = False  # Explicit reviewed story context, never inferred from text.


@dataclass(frozen=True)
class FocusDecision:
    state: FocusState
    reason: str


class DialogueFocus:
    def __init__(self,registry,window_s=6.0,response_window_s=3.0,quiet_rearm_s=10.0):
        if not 0<response_window_s<=6 or not math.isfinite(quiet_rearm_s) or quiet_rearm_s<=response_window_s:
            raise ValueError('invalid_focus_windows')
        self.registry=registry
        self.window_s=window_s
        self.recent=deque(maxlen=32)
        self.scene=None
        self.last_known=None
        self.counts=Counter()
        self.state=FocusState.UNCERTAIN
        self.response_window_s=response_window_s
        self.opening_available=True
        self.pending=None
        self.bound=deque(maxlen=4)
        self.active_until=-1
        self.quiet_rearm_s=quiet_rearm_s
        self.last_turn_s=None
        self.context_key=None
        self.opening_remaining=2
        self.opening_deadline=-1
        self.opening_visible_key=None
        self.opening_hard_deadline=-1
        self.episode=0
        self.last_visible_s=None
        self.named_seen_s=None
        self.named_deadline=-1
        self.reply_key=None
        self.reply_profile=None
        self.reply_lane=None
        self.reply_seen_s=-1

    def observe_visible(self, speaker_keys, now_s):
        """Only already accepted, currently visible blocks; never future SRT ends."""
        if speaker_keys:self.last_visible_s=now_s
        # A still-visible accepted opening consumes time, not a new turn.
        # Preserve its second exposure after the visible line, but never let
        # unknown-only persistence extend the episode indefinitely (16s cap).
        if self.opening_remaining>0 and self.opening_visible_key in speaker_keys:
            self.opening_deadline=min(self.opening_hard_deadline,
                max(self.opening_deadline,now_s+8.0))
        if any(trusted_named(self.registry,key) for key in speaker_keys):
            self.named_seen_s=now_s;self.named_deadline=now_s+8.0
        if self.reply_key in speaker_keys:self.reply_seen_s=now_s

    def decide(self,speaker_key,now_s,*,scene_key,known_named=False,
               reliable_identity=False,context=None,verified_background=False,reliable_scene_change=False,
               voice_profile=None,lane=None,competing_npc=False,previous_end_s=None):
        if not math.isfinite(now_s) or now_s<0:raise ValueError('invalid_focus_time')
        known_named=known_named and trusted_named(self.registry,speaker_key)
        last=max((t for t in (self.last_turn_s,self.last_visible_s,previous_end_s) if t is not None),default=None)
        quiet=last is not None and now_s-last>=self.quiet_rearm_s
        if quiet or reliable_scene_change:
            self.pending=None;self.bound.clear();self.active_until=-1;self.opening_available=True;self.context_key=None
            self.opening_remaining=2;self.opening_deadline=-1;self.episode+=1
            self.opening_visible_key=None;self.opening_hard_deadline=-1
            self.named_seen_s=None;self.named_deadline=-1;self.reply_key=None
        self.last_turn_s=now_s
        if self.scene!=scene_key:
            self.recent.clear();self.last_known=None;self.scene=scene_key
            self.pending=None;self.bound.clear();self.active_until=-1;self.context_key=None
            self.opening_visible_key=None
            # Short resolver quiet-gap epochs do not independently reopen admission.
            if reliable_scene_change:self.opening_available=True
        while self.recent and now_s-self.recent[0][0]>self.window_s:self.recent.popleft()
        if known_named:
            if self.pending and now_s-self.pending[0]<=self.response_window_s:
                if self.pending[1] not in self.bound:self.bound.append(self.pending[1])
            self.pending=None;self.opening_available=True;self.opening_remaining=2;self.opening_deadline=-1
            self.opening_visible_key=None;self.opening_hard_deadline=-1
            self.last_known=now_s
            self.named_seen_s=now_s;self.named_deadline=now_s+8.0
            self.active_until=now_s+self.response_window_s
            state,reason=FocusState.ACTIVE,'trusted_named_character'
        elif verified_background:
            self.pending=None;self.bound.clear();self.active_until=-1;self.opening_available=False
            state,reason=FocusState.BACKGROUND,'verified_background_context'
            self.opening_remaining=0
        elif competing_npc:
            self.pending=None;self.reply_key=None
            state,reason=FocusState.UNCERTAIN,'competing_unknown_speakers'
        elif (reliable_identity and isinstance(context,VerifiedDialogueContext) and
              context.scene_key==scene_key and context.provenance.strip() and
              (context.story_exchange is True or
               (trusted_named(self.registry,context.anchor_character) and context.anchor_character in context.participants))
              and speaker_key in context.participants):
            signature=(context.scene_key,context.participants,context.anchor_character,context.provenance,context.story_exchange)
            if signature!=self.context_key:
                self.context_key=signature;self.active_until=now_s+self.response_window_s
            if now_s<=self.active_until:
                state,reason=FocusState.ACTIVE,'verified_direct_dialogue'
                if speaker_key not in self.bound:self.bound.append(speaker_key)
            else:state,reason=FocusState.BACKGROUND,'verified_context_window_expired'
            self.opening_available=False
        elif context is not None:
            state,reason=FocusState.UNCERTAIN,'invalid_or_unreliable_dialogue_context'
        elif (reliable_identity and voice_profile in {'masculine','feminine'} and now_s<=self.named_deadline
              and ((self.named_seen_s is not None and now_s-self.named_seen_s<=self.response_window_s)
                   or (voice_profile==self.reply_profile and lane==self.reply_lane and now_s-self.reply_seen_s<=self.response_window_s))):
            self.reply_key=speaker_key;self.reply_profile=voice_profile;self.reply_lane=lane;self.reply_seen_s=now_s
            state,reason=FocusState.ACTIVE,'anchored_episode_reply_or_continuation'
        elif reliable_identity and speaker_key in self.bound and now_s<=self.active_until:
            state,reason=FocusState.ACTIVE,'anchored_bound_response'
        elif (reliable_identity and self.opening_available and
              (self.opening_deadline<0 or now_s<=self.opening_deadline)):
            if self.opening_deadline<0:
                self.opening_deadline=now_s+8.0
                self.opening_hard_deadline=now_s+16.0
                self.opening_visible_key=speaker_key
            self.opening_remaining-=1;self.opening_available=self.opening_remaining>0
            self.pending=(now_s,speaker_key)
            self.recent.append((now_s,speaker_key))
            state,reason=FocusState.PROVISIONAL,'bounded_episode_opening'
        else:
            if now_s>self.opening_deadline>=0:self.opening_available=False;self.opening_remaining=0
            if reliable_identity and self.pending and self.pending[1]!=speaker_key:self.pending=None
            # Generic descriptor/block tokens do not prove distinct PEOPLE.
            if reliable_identity:self.recent.append((now_s,speaker_key))
            distinct=len({key for _,key in self.recent})
            if distinct>=3 and (self.last_known is None or now_s-self.last_known>self.window_s):
                state,reason=FocusState.BACKGROUND,'suspected_unanchored_multiple_speakers'
            elif reliable_identity and not self.opening_available:
                state,reason=FocusState.BACKGROUND,'provisional_opening_consumed_no_anchor'
            else:state,reason=FocusState.UNCERTAIN,'direct_dialogue_not_verified'
        self.counts[state.value]+=1
        self.state=state
        return FocusDecision(state,reason)
