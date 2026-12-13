"""Small, explicit text-to-speech presentation fixes; OCR evidence stays intact."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from enum import Enum


FLASH_MODEL = "eleven_flash_v2_5"
TURBO_MODEL = "eleven_v4_turbo"


class DeliveryIntent(str, Enum):
    NEUTRAL = "neutral"
    SARCASTIC = "sarcastic"
    PLAYFUL = "playful"
    ANNOYED = "annoyed"
    ANGRY = "angry"
    CURIOUS = "curious"
    WHISPERS = "whispers"
    SIGHS = "sighs"
    EXCITED = "excited"
    HESITATION = "hesitation"


_TAGS = {
    DeliveryIntent.SARCASTIC: "[sarcastic]",
    DeliveryIntent.PLAYFUL: "[mischievously]",
    DeliveryIntent.ANNOYED: "[annoyed]",
    DeliveryIntent.ANGRY: "[angry]",
    DeliveryIntent.CURIOUS: "[curious]",
    DeliveryIntent.WHISPERS: "[whispers]",
    DeliveryIntent.SIGHS: "[sighs]",
    DeliveryIntent.EXCITED: "[excited]",
}
_EXPERIMENTAL_TAG = re.compile(
    r"\[\s*(?:sarcastic|mischievously|annoyed|angry|curious|whispers|sighs|excited)\s*\]",
    re.IGNORECASE,
)
_MARKUP = re.compile(r"[<>\[\]]")


class CueFormatError(ValueError):
    """Untrusted source markup that must not reach synthesis."""


@dataclass(frozen=True)
class ModelProsodyResult:
    model_id: str
    intent: DeliveryIntent
    ocr_text: str
    tts_text: str
    preparation_s: float
    rule: str


@dataclass(frozen=True)
class ProsodyResult:
    ocr_text: str
    tts_text: str
    preparation_s: float
    rule: str


class ProsodyPolicy:
    def prepare(self, speaker: str, ocr_text: str) -> ProsodyResult:
        started = time.perf_counter()
        return ProsodyResult(ocr_text, ocr_text, time.perf_counter() - started, "unchanged")

    def prepare_for_model(self, speaker: str, text: str, *, model_id: str,
                          intent_hint: DeliveryIntent | str = DeliveryIntent.NEUTRAL,
                          raw_ocr_text: str | None = None) -> ModelProsodyResult:
        """Format an explicit intent; never infer emotion from text or profanity.

        `text` is post-lexicon plain input, not another model's formatted output.
        Runtime passes no hints. Experimental hints come from approved test data.
        """
        started = time.perf_counter()
        if model_id not in (FLASH_MODEL, TURBO_MODEL):
            raise ValueError("Unsupported prosody model")
        intent = DeliveryIntent(intent_hint)  # Unknown hints fail closed.
        if model_id == FLASH_MODEL and _EXPERIMENTAL_TAG.search(text):
            raise CueFormatError("Experimental audio tags are forbidden in Flash input")
        if _MARKUP.search(text) or (raw_ocr_text is not None and raw_ocr_text != text and
                                    _MARKUP.search(raw_ocr_text)):
            raise CueFormatError("TTS requires plain source without SSML/audio tags")
        final_text, rule = text, "unchanged"
        if model_id == TURBO_MODEL:
            tag = _TAGS.get(intent)
            if tag:
                final_text = tag + " " + final_text
                rule = "turbo_explicit_" + intent.value
        return ModelProsodyResult(model_id, intent,
                                  text if raw_ocr_text is None else raw_ocr_text,
                                  final_text, time.perf_counter() - started, rule)
