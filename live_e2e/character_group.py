"""Classification from the active catalog."""

def seed_classification(item, defaults):
    for key, value in defaults.items():
        item.setdefault(key, value)
    item.setdefault('card_group', 'additional')
    item.setdefault('protagonist', False)
    item.setdefault('recurring_turbo', False)


def is_main_character(registry, character_id):
    return registry.characters.get(character_id, {}).get('card_group') == 'main'


def is_protagonist(registry, character_id):
    item = registry.characters.get(character_id, {})
    return item.get('card_group') == 'main' and item.get('protagonist') is True


def protagonist_ids(registry):
    return tuple(sorted((key for key in registry.characters if is_protagonist(registry, key)),
                        key=lambda key: registry.characters[key].get('protagonist_order', 2)))
