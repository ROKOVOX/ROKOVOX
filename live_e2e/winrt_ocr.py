"""Explicit language selection for the installed PyWinRT projection."""
import asyncio
from concurrent.futures import ThreadPoolExecutor

from screen_ocr._base import OcrLine, OcrResult, OcrWord


class WinRtBackend:
    def __init__(self, language_tag=None):
        self._executor = ThreadPoolExecutor(max_workers=1)
        try:
            self._executor.submit(self._init_winrt, language_tag).result()
        except BaseException:
            self._executor.shutdown(wait=True)
            raise

    def _init_winrt(self, language_tag):
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter

        engine = (OcrEngine.try_create_from_language(Language(language_tag)) if language_tag else
                  OcrEngine.try_create_from_user_profile_languages())
        if engine is None:
            raise RuntimeError('Windows OCR language unavailable: ' + (language_tag or 'system'))

        async def recognize(image):
            writer = DataWriter()
            writer.write_bytes(image.convert('RGBA').tobytes())
            bitmap = SoftwareBitmap(BitmapPixelFormat.RGBA8, image.width, image.height)
            bitmap.copy_from_buffer(writer.detach_buffer())
            result = await engine.recognize_async(bitmap)
            return OcrResult([OcrLine([
                OcrWord(word.text, word.bounding_rect.x, word.bounding_rect.y,
                        word.bounding_rect.width, word.bounding_rect.height)
                for word in line.words
            ]) for line in result.lines])

        self._recognize = recognize

    def run_ocr(self, image):
        return self._executor.submit(lambda: asyncio.run(self._recognize(image))).result()

    def close(self):
        self._executor.shutdown(wait=True)
        self._recognize = None
