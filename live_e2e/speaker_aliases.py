"""Validated external speaker labels, with no voice settings or secrets."""

import json
import logging
from .language import legacy_language


FILENAME = "speaker-aliases.json"
NPC_TARGETS = {"npc_masculine": "masculine", "npc_feminine": "feminine"}


def npc_value(value):
    """An explicit owner entry replaces a seed or review decision, including suppression."""
    if not isinstance(value, dict):
        return value
    if set(value) != {'npc'} or value['npc'] not in (*NPC_TARGETS, None):
        raise ValueError('Недопустимое переопределение обозначения NPC')
    return value['npc']


def store_rows(aliases, npc_overrides):
    return {npc_overrides.get(key, key): {'npc': target} if key in npc_overrides else target
            for key, target in aliases.items()}


def label_key(text):
    return legacy_language().alias_key(text)


def plausible_new_label(key):
    return legacy_language().plausible_label(key)


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("повтор ключа JSON")
        result[key] = value
    return result


def parse(raw, character_ids, exact_character, *, retired=None, language=None, npc_overrides=None):
    """Validate aliases without I/O so GUI edits use the same rules as the loader."""
    if len(raw) > 65536:
        raise ValueError("размер файла превышает 64 КБ")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
    if (not isinstance(data, dict) or set(data) != {"schema_version", "aliases"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["aliases"], dict)):
        raise ValueError("ожидаются schema_version=1 и объект aliases")
    language = language or legacy_language()
    aliases = {}
    overrides = {}
    for label, value in data["aliases"].items():
        key = language.alias_key(label)
        if len(label) > 80 or not language.alias_pattern.fullmatch(key):
            raise ValueError("недопустимая метка")
        if key in aliases:
            raise ValueError("повтор метки после нормализации")
        target = npc_value(value)
        if target is not None and (not isinstance(target, str)
                or target not in character_ids and target not in NPC_TARGETS):
            raise ValueError("назначение должно быть существующим character_id, NPC-пулом или null")
        exact = exact_character(label.strip().removesuffix(":").strip())
        # Upgrade only retired defaults for these now-confirmed headers.
        previous = retired.get(key) if retired else None
        if not isinstance(value, dict) and previous and exact == previous[0] and target in previous[1:]:
            target = exact
        if exact is not None and target != exact:
            raise ValueError("конфликт с точной меткой Character Registry")
        aliases[key] = target
        if isinstance(value, dict):
            overrides[key] = label
    if npc_overrides is not None:
        npc_overrides.update(overrides)
    return aliases


def load(path, character_ids, exact_character, *, retired=None, language=None, npc_overrides=None):
    log = logging.getLogger(__name__)
    try:
        with path.open("rb") as stream:
            raw = stream.read(65537)
        aliases = parse(raw, character_ids, exact_character, retired=retired, language=language,
                        npc_overrides=npc_overrides)
    except FileNotFoundError:
        return {}
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        log.warning("%s: повреждённый JSON, словарь отключён", FILENAME)
        return {}
    except OSError:
        log.warning("%s: не удалось прочитать файл, словарь отключён", FILENAME)
        return {}
    except ValueError as error:
        log.warning("%s: %s, словарь отключён", FILENAME, error)
        return {}
    log.info("%s: внешний словарь загружен (%d меток)", FILENAME, len(aliases))
    return aliases
