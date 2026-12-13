"""General offline tempo decisions. No phrase IDs, network or runtime activation."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Observation:
    voice: str
    model: str
    characters: int
    duration: float
    available_s: float


@dataclass(frozen=True)
class Prediction:
    seconds: float
    evidence: str
    rushed: bool


def predict(text,voice,model,now,history=(),verified_cache_duration=None):
    if not text or not math.isfinite(now):raise ValueError('invalid_prediction')
    samples=[s.duration/s.characters for s in history if s.voice==voice and s.model==model
        and s.available_s<=now and s.characters>=20 and math.isfinite(s.duration) and .3<=s.duration<=60]
    if verified_cache_duration is not None:
        if not math.isfinite(verified_cache_duration) or not 0<verified_cache_duration<=60:
            raise ValueError('invalid_cache_duration')
        # Caller must verify exact voice/model/text/settings and complete audio.
        duration=verified_cache_duration;evidence='verified_exact_cache'
    elif len(samples)>=3:
        duration=len(text)*sorted(samples)[math.ceil(.75*len(samples))-1]*1.10+.10
        evidence='same_voice_model_history'
    else:
        duration=len(text)*.07*1.10+.10;evidence='conservative_length_only'
    # Short expressive speech does not receive a tag because a prior take was slow.
    long=len(text)>=60 and duration>=5
    confident=evidence!='conservative_length_only' or len(text)>=80
    return Prediction(duration,evidence,model=='eleven_v4_turbo' and long and confident)


def playback_speed(prediction,backlog_s,*,native_rushed=False):
    if not math.isfinite(backlog_s) or backlog_s<0:raise ValueError('invalid_backlog')
    if native_rushed:
        return 1.15 if backlog_s>=.5 and prediction.seconds>=3.2 else 1.0
    if backlog_s>=.75 and prediction.seconds>=3.2:
        return 1.20
    return 1.15 if backlog_s>=.35 or prediction.seconds>=3.2 else 1.0
