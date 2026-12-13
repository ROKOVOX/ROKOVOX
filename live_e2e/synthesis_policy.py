"""Per-character synthesis settings and the legacy catalog projection."""
from dataclasses import asdict, dataclass, replace

POLICIES = 'synthesis_policies'
READ_WRITE, READ_ONLY, BYPASS = 'read_write', 'read_only', 'bypass'
CACHE_MODES = (READ_WRITE, READ_ONLY, BYPASS)
ONE_SHOT, PERSISTENT = 'one_shot', 'persistent'
VOICE_SETTING_STEPS = tuple(step / 20 for step in range(21))
VOICE_OVERRIDE_FIELDS = ('stability', 'similarity_boost')


def valid_voice_setting(value):
    return type(value) in (int, float) and value in VOICE_SETTING_STEPS


def voice_overrides(stability, similarity_boost):
    return {key: float(value) for key, value in zip(VOICE_OVERRIDE_FIELDS, (stability, similarity_boost))
            if value is not None}


@dataclass(frozen=True)
class SynthesisPolicy:
    connection: str = ONE_SHOT
    cache: str = READ_WRITE
    stability: float | None = None
    idle_after_turn: bool = False
    one_shot_cache: str | None = None
    similarity_boost: float | None = None

    def __post_init__(self):
        if (self.connection not in (ONE_SHOT, PERSISTENT) or self.cache not in CACHE_MODES
                or (self.one_shot_cache is not None and self.one_shot_cache not in CACHE_MODES)
                or type(self.idle_after_turn) is not bool
                or (self.connection == ONE_SHOT and (self.idle_after_turn or self.one_shot_cache is not None))):
            raise ValueError('Недопустимое сочетание подключения и кеша.')
        for name, value in (('Стабильность (Stability)', self.stability),
                            ('Сходство голоса (Similarity)', self.similarity_boost)):
            if value is not None and not valid_voice_setting(value):
                raise ValueError(f'{name} — допустимы значения от 0 до 1 с шагом 0,05.')

    def voice_overrides(self):
        return voice_overrides(self.stability, self.similarity_boost)

    def cache_for(self, persistent):
        if not persistent and self.one_shot_cache is not None:
            return self.one_shot_cache
        return self.cache


DEFAULT = SynthesisPolicy()


def project_policies(catalog, registry):
    characters = registry.characters
    if POLICIES in catalog:
        rows = catalog[POLICIES]
        if not isinstance(rows, dict) or rows.keys() - characters.keys():
            raise ValueError('Некорректные настройки синтеза.')
        result = {}
        for key, row in rows.items():
            fields = dict(row)
            revision = fields.pop('cache_revision', None)
            policy = SynthesisPolicy(**fields)
            # Old catalogs materialized all inherited policies on the first edit.
            # The inherited patterns had no override provenance in that format.
            if (revision is None and policy.connection == PERSISTENT and policy.one_shot_cache == READ_WRITE
                    and policy.cache == (READ_ONLY if policy.idle_after_turn else BYPASS)):
                policy = replace(policy, cache=READ_WRITE)
            result[key] = policy
        return result
    # A legacy catalog still carries effective groups and owner overrides.
    # Project once, before any edits, to preserve each existing route.
    from .character_group import is_protagonist

    result = {}
    for key, item in characters.items():
        lead = is_protagonist(registry, key)
        recurring = bool(item.get('recurring_turbo')) and not lead
        if lead or recurring:
            result[key] = SynthesisPolicy(PERSISTENT, READ_WRITE,
                                          idle_after_turn=recurring, one_shot_cache=READ_WRITE)
    return result


def encode_policies(policies):
    rows = {key: asdict(policy) for key, policy in policies.items() if policy != DEFAULT}
    for row in rows.values():
        if row['connection'] == PERSISTENT:
            row['cache_revision'] = 1
        if row['similarity_boost'] is None:
            del row['similarity_boost']
    return rows
