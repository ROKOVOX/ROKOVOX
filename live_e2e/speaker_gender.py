"""Conservative first-person voice-profile hints, separate from identity."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class GenderHint:
    profile: str
    reason: str
    evidence: tuple[str, ...] = ()


def infer_profile(text, *, language, policy):
    unknown=lambda reason: GenderHint('unknown',reason)
    rules = policy.gender_hint
    if language != rules['source_language']:
        return unknown(rules['language_mismatch_reason'])
    if not isinstance(text,str) or len(text)>2000:return unknown('unsupported_text')
    if any(c in text for c in '\'"«»“”„‘’():[]/') or ',' in text:
        return unknown('quoted_or_complex_clause')
    text = text.casefold().translate(policy.fold)
    words = rules['word_pattern'].findall(text)
    if any(w in rules['blocked_words'] for w in words):
        return unknown('other_subject_or_ambiguous_clause')
    found=[]
    forms = rules['forms']
    for clause in re.split(r'[.!?;\n]+', text):
        tokens = rules['word_pattern'].findall(clause)
        if not tokens:continue
        if tokens[0] != rules['first_person']:return unknown('explicit_first_person_required')
        rest=tokens[1:]
        for _ in range(3):
            if rest and rest[0] in rules['modifiers']:rest=rest[1:]
            else:break
        if not rest or rest[0] not in forms:return unknown('unsupported_first_person_predicate')
        signals=[w for w in rest if w in forms]
        found.extend(signals)
    if not found:return unknown('no_first_person_evidence')
    profiles={forms[w] for w in found}
    if len(profiles)!=1:return unknown('contradictory_first_person_forms')
    return GenderHint(profiles.pop(),'explicit_first_person_predicate',tuple(found))


def infer_russian_profile(text, *, language):
    from .language import legacy_language

    return infer_profile(text, language=language, policy=legacy_language())
