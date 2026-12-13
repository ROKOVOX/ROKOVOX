"""Private portraits scoped to one game and stable character IDs."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re

from PIL import Image, ImageOps

from live_e2e.game_profile import validate_game_id
from .paths import DATA


DIRECTORY = 'character-portraits'
MAX_BYTES = 2 * 1024 * 1024
MAX_EDGE = 512


def portrait_path(game_id, character_id, *, data=None):
    root = DATA if data is None else Path(data)
    return root / DIRECTORY / validate_game_id(game_id) / (sha256(character_id.encode('utf-8')).hexdigest() + '.png')


def validate_record(path):
    if not re.fullmatch(r'[0-9a-f]{64}\.png', path.name) or path.stat().st_size > MAX_BYTES:
        raise ValueError('invalid_character_portrait')
    if path.stat().st_size == 0:  # Explicit removal survives migration and overrides any local fallback.
        return
    with Image.open(path, formats=['PNG']) as image:
        if max(image.size) > MAX_EDGE:
            raise ValueError('invalid_character_portrait')
        image.load()


def import_image(path):
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError('Портрет должен занимать не больше 16 МБ.')
    try:
        with Image.open(path, formats=['PNG', 'JPEG', 'WEBP']) as source:
            if source.width * source.height > 25_000_000:
                raise ValueError('Изображение слишком большое.')
            image = ImageOps.exif_transpose(source).convert('RGBA')
            image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
            image.info.clear()
            output = BytesIO()
            image.save(output, format='PNG')
            return output.getvalue()
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError('Не удалось открыть PNG, JPEG или WebP.') from exc
