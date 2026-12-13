"""Small deterministic approved-frame policy; no candidate generation or network."""
from dataclasses import dataclass
from .lexicon_mode import LexiconMode


@dataclass(frozen=True)
class LexiconResult:
    text: str
    changed: bool = False
    rule_id: str | None = None
    rule_version: int | None = None
    skip_reason: str | None = None


class LexiconPolicy:
    def __init__(self, rules=None):
        if rules is None:
            from .lexicon_rules import APPROVED_RULES
            rules = APPROVED_RULES
        self._rules = {}
        for rule in rules:
            if rule.status != 'approved':
                continue
            if rule.mode is LexiconMode.ORIGINAL or not rule.rule_id or rule.version < 1:
                raise ValueError('Invalid approved lexical rule')
            key = rule.mode, rule.source
            if key in self._rules:
                raise ValueError('Ambiguous approved lexical frame')
            self._rules[key] = rule

    def transform(self, text: str, *, speaker: str | None, mode: LexiconMode) -> LexiconResult:
        # Caller MUST bypass even construction/dispatch in Original.
        if mode is LexiconMode.ORIGINAL:
            raise ValueError('Original must bypass LexiconPolicy at the caller')
        if len(text) > 180:
            return LexiconResult(text, skip_reason='input_limit')
        rule = self._rules.get((mode, text))
        if rule is None:
            return LexiconResult(text, skip_reason='no_approved_frame')
        output = rule.output
        if len(output) > min(180, len(text) + min(8, len(text)//5)):
            return LexiconResult(text, skip_reason='growth_limit')
        return LexiconResult(output, output != text, rule.rule_id, rule.version)
