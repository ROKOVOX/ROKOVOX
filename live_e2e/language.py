"""Compile the active game's text and provider-language policy once."""
from functools import lru_cache
import json
import re
import unicodedata


_TTS_CODE = re.compile(r'[a-z]{2}')
_OCR_TAG = re.compile(r'[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*')
_TEXT_SEPARATOR = re.compile(r'[\W_]+')
_NAME = r"[^\W\d_]+(?:[-’' ][^\W\d_]+)*"


def valid_tts_code(value):
    return value is None or isinstance(value, str) and bool(_TTS_CODE.fullmatch(value))


class LanguagePolicy:
    def __init__(self, *, ocr_tag=None, tts_code=None, preview_phrase='Hello! This is a voice preview.',
                 readiness_phrase='Ready.', fold=None, registry_exclude_pattern=r'[\W_]',
                 reserved_labels=(), alias_pattern=_NAME, review_pattern=_NAME, word_sets=(),
                 scripts=(), npc_names=None, descriptors=None, roles=(), gender_hint=None,
                 label_separator=':', overlay_counter_tail=None,
                 system_patterns=(), accept_legacy_hud_patterns=False,
                 hud_structures=(), language_marker=None, continuation_script=None,
                 foreign_continuation_script=None,
                 mixed_edit_script=None, lookalikes=(), marked_internal_glyph=None,
                 strip_name_accents=False, numeric_interjections=None):
        if (ocr_tag is not None and (not isinstance(ocr_tag, str) or not _OCR_TAG.fullmatch(ocr_tag))
                or not valid_tts_code(tts_code)):
            raise ValueError('Invalid game language tag')
        if not all(isinstance(item, str) and item.strip() and len(item) <= 240
                   and any(char.isalnum() for char in item) and not any(char in item for char in '[]<>\r\n')
                   for item in (preview_phrase, readiness_phrase)):
            raise ValueError('Invalid game preview or readiness phrase')
        self.ocr_tag, self.tts_code = ocr_tag, tts_code
        if numeric_interjections is not None and (
                not isinstance(numeric_interjections, dict)
                or numeric_interjections.keys() - {'00', '000'}
                or any(not isinstance(value, str) or not re.fullmatch(_NAME, value)
                       for value in numeric_interjections.values())):
            raise ValueError('Invalid numeric OCR interjections')
        russian_ocr = ocr_tag and ocr_tag.split('-')[0].lower() == 'ru'
        self.numeric_interjections = (numeric_interjections or {}) if russian_ocr else {}
        self.preview_phrase, self.readiness_phrase = preview_phrase, readiness_phrase
        self.fold = str.maketrans(fold or {})
        self.strip_name_accents = strip_name_accents
        self.registry_exclude = re.compile(registry_exclude_pattern)
        self.alias_pattern = re.compile(alias_pattern)
        self.review_pattern = re.compile(review_pattern)
        if (not isinstance(label_separator, str) or len(label_separator) != 1
                or not unicodedata.category(label_separator).startswith('P')):
            raise ValueError('Invalid subtitle speaker separator')
        self.label_separator = label_separator
        self.separator_spacing = re.compile(r'\s+' + re.escape(label_separator))
        self.overlay_counter_tail = re.compile(overlay_counter_tail) if overlay_counter_tail else None
        self.reserved_labels = frozenset(reserved_labels)
        self.word_sets = tuple((re.compile(word), re.compile(vowels)) for word, vowels in word_sets)
        self.scripts = tuple(scripts)
        self.npc_names = {kind: frozenset(names) for kind, names in (npc_names or {}).items()}
        self.descriptors = descriptors or {}
        self.roles = frozenset(roles)
        self.gender_hint = ({
            **gender_hint,
            'word_pattern': re.compile(gender_hint['word_pattern']),
            'blocked_words': frozenset(gender_hint['blocked_words']),
            'modifiers': frozenset(gender_hint['modifiers']),
        } if gender_hint else None)
        self.system_patterns = tuple(re.compile(pattern, re.IGNORECASE) for pattern in system_patterns)
        self.accept_legacy_hud_patterns = accept_legacy_hud_patterns
        self.hud_structures = tuple((name, re.compile(pattern, re.IGNORECASE))
                                    for name, pattern in hud_structures)
        self.language_marker = re.compile(language_marker, re.IGNORECASE) if language_marker else None
        self.continuation_script = re.compile(continuation_script) if continuation_script else None
        self.foreign_continuation_script = (
            re.compile(foreign_continuation_script) if foreign_continuation_script else None)
        self.mixed_edit_script = re.compile(mixed_edit_script) if mixed_edit_script else None
        self.lookalikes = frozenset(lookalikes)
        self.marked_internal_glyph = re.compile(marked_internal_glyph) if marked_internal_glyph else None
        if self.marked_internal_glyph and self.marked_internal_glyph.groups != 1:
            raise ValueError('The OCR insertion rule requires one capture group')

    def _case(self, text):
        return unicodedata.normalize('NFC', text).casefold().translate(self.fold)

    def _name(self, text):
        if self.strip_name_accents:
            return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold())
                           if not unicodedata.combining(c)).translate(self.fold)
        return self._case(text)

    def registry_key(self, text):
        return self.registry_exclude.sub('', self._name(text))

    def alias_key(self, text):
        return ' '.join(self._case(text.strip().removesuffix(':')).split())

    def npc_key(self, text):
        return self._name(text).strip()

    def text_key(self, text):
        return _TEXT_SEPARATOR.sub(' ', text.casefold().translate(self.fold)).strip()

    def plausible_label(self, key):
        parts = key.split()
        if not 1 <= len(parts) <= 3:
            return False
        if not self.word_sets:
            return all(len(word) >= 2 and self.alias_pattern.fullmatch(word) for word in parts)
        for word in parts:
            vowels = next((vowels for pattern, vowels in self.word_sets if pattern.fullmatch(word)), None)
            if vowels is None:
                return False
            for part in word.split('-'):
                letters = part.replace('’', '').replace("'", '')
                if len(letters) < 2 or not vowels.search(letters):
                    return False
        return True

    def valid_review_label(self, text):
        if not isinstance(text, str) or len(text) > 80:
            return False
        key = self.alias_key(text)
        if self.word_sets and sum(bool(pattern.search(key)) for pattern, _ in self.word_sets) > 1:
            return self.plausible_label(key)
        return bool(self.review_pattern.fullmatch(key))


@lru_cache(maxsize=12)
def _compiled(serialized):
    return LanguagePolicy(**json.loads(serialized))


def language_policy(defaults=None, override=None):
    if override is not None and not isinstance(override, dict):
        raise ValueError('Invalid game language policy')
    options = {**(defaults or {}), **(override or {})}
    if override and 'system_patterns' in override:
        options['accept_legacy_hud_patterns'] = False
    try:
        return _compiled(json.dumps(options, sort_keys=True))
    except (TypeError, KeyError, re.error) as exc:
        raise ValueError('Invalid game language policy') from exc


@lru_cache(maxsize=1)
def legacy_language():
    """Compatibility for standalone replay and legacy utility entry points."""
    from .game_profile import profile_defaults

    return language_policy(profile_defaults('gtavi')['language'])
