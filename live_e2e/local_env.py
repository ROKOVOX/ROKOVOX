"""Read local provider configuration without inheriting shell credentials."""
import re
from pathlib import Path


def load_env(path):
    """Read secrets only from this .env; do not inherit possibly billable shell keys."""
    result = {}
    if not Path(path).exists():
        return result
    for number, raw in enumerate(Path(path).read_text('utf-8-sig').splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.removeprefix('export ').partition('=')
        if not sep or not re.fullmatch(r'[A-Z][A-Z0-9_]*', key.strip()):
            raise ValueError(f'Invalid .env line {number}')
        value = value.strip()
        if value[:1] in ('"', "'"):
            if len(value) < 2 or value[-1] != value[0]:
                raise ValueError(f'Unclosed quote on .env line {number}')
            value = value[1:-1]
        else:
            value = re.split(r'\s+#', value, maxsplit=1)[0].strip()
        result[key.strip()] = value
    return result
