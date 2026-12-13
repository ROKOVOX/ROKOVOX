"""Offline packaged GUI acceptance, invoked explicitly on a test copy."""
import json
from pathlib import Path
import socket
import struct
import tempfile
import time
import wave
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from . import audio_output, voice_preview
from .cache import AudioCache, CacheRequest
from .character_cards import VoiceEditorDialog
from .main import MainWindow
from .paths import APP_ROOT, LOGS
from .session import active_game_profile, read_config
from .speaker_review_ui import SpeakerReviewDialog
from .tts_models import request_settings, selected_model
from live_e2e.prosody import TURBO_MODEL


def run():
    if (APP_ROOT / '.env').exists():
        return 2
    profile = active_game_profile()
    config = read_config(profile)
    if not config['dry_run'] or not config.get('cache_only'):
        return 2
    app = QApplication.instance() or QApplication([])
    checks, samples = {}, []
    window = None

    class Output:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def write(self, chunk):
            samples.extend(chunk[:, 0])

    try:
        with (patch.object(MainWindow, 'refresh_devices', lambda *_: None),
              patch.object(socket.socket, 'connect', side_effect=AssertionError('Network forbidden')),
              patch.object(socket.socket, 'connect_ex', side_effect=AssertionError('Network forbidden')),
              patch.object(voice_preview, '_generate', side_effect=AssertionError('Synthesis forbidden')) as generate,
              patch.object(audio_output, 'resolve', return_value=0),
              patch.object(voice_preview.sd, 'OutputStream', return_value=Output())):
            window = MainWindow(profile)
            window.show()
            window.tabs.setCurrentWidget(window.character_page)
            window.audio_input.clear()
            window.audio_input.addItem('Fixture', dict(name='Fixture', hostapi=None, available=True))
            app.processEvents()
            voice_id = window.registry.resolve('jason').voice_id
            if not voice_id:
                raise ValueError('Missing fixture voice')
            phrase = window.preview_phrase_input.text()
            model = selected_model(config)
            settings = request_settings(model, None, phrase, {} if model == TURBO_MODEL else voice_preview.FLASH_SETTINGS)
            request = CacheRequest('elevenlabs', model, voice_id, phrase, settings,
                                   language_code=window.registry.language.tts_code)
            cache = AudioCache(profile.root / voice_preview.CACHE_FOLDER)
            with tempfile.TemporaryDirectory(dir=LOGS) as directory:
                wav_path = Path(directory) / 'preview.wav'
                with wave.open(str(wav_path), 'wb') as wav:
                    wav.setparams((1, 2, 24000, 960, 'NONE', 'not compressed'))
                    wav.writeframes(struct.pack('<h', 1024) * 960)
                cache.store(wav_path, request, provenance={'type': 'voice_preview'})

            def inspect(name, dialog_type, activate, verify):
                def observed():
                    dialog = app.activeModalWidget()
                    if dialog is None:
                        return
                    try:
                        checks[name] = isinstance(dialog, dialog_type) and dialog.isVisible() and verify(dialog)
                    finally:
                        dialog.reject()

                QTimer.singleShot(0, observed)
                activate()
                if not checks.get(name):
                    raise AssertionError(name)

            def preview(dialog):
                picker = dialog.voice_picker
                picker.search.setText(voice_id)
                choice = picker.choices.findData(voice_id)
                assert choice > 0
                picker.primary.setText(picker.choices.itemData(choice))
                assert not samples and window.preview_thread is None
                picker.play.click()
                deadline = time.monotonic() + 4
                while window.preview_thread is not None and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(.01)
                return (len(samples) == 960 and all(sample > 0 for sample in samples)
                        and window.preview_thread is None
                        and picker.play.property('previewState') == 'idle' and picker.play.isEnabled())

            inspect('add', VoiceEditorDialog, window.add_character_button.click,
                    lambda dialog: not dialog.protagonist.isEnabled())
            def editor(dialog):
                voice_tab = dialog.sections.currentIndex()
                synthesis_tab = next(index for index in range(dialog.sections.count())
                                     if dialog.sections.tabText(index) == 'Синтез')
                dialog.sections.setCurrentIndex(synthesis_tab)
                app.processEvents()
                checks['character_settings'] = all(widget.isVisible() for widget in (
                    dialog.connection, dialog.cache_policy, dialog.stability))
                dialog.sections.setCurrentIndex(voice_tab)
                return preview(dialog)

            inspect('edit_and_cached_preview', VoiceEditorDialog, window.cast_edit_buttons['jason'].click, editor)
            page = window.cache_page
            window.tabs.setCurrentWidget(page)
            deadline = time.monotonic() + 8
            while page.worker is not None and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.01)
            checks['cache_manager'] = (page.isVisible() and page.stores is not None
                                       and len(page.stores) == 2
                                       and any(entry.path.name == request.key() + '.wav'
                                               for entry in page.stores[1].entries))
            inspect('speaker_review', SpeakerReviewDialog, window.speaker_review_button.click,
                    lambda dialog: dialog.voice.choices.findData(voice_id) > 0 and hasattr(dialog, 'protagonist'))
            checks['modes'] = [window.scope_input.itemText(i) for i in range(window.scope_input.count())] == [
                'Главные герои', 'Основные персонажи', 'Именованные персонажи', 'Все персонажи']
            checks['no_provider'] = generate.call_count == 0
    except Exception as exc:
        checks['error'] = type(exc).__name__
    finally:
        if window is not None:
            window.close()
    passed = all(checks.get(name) for name in ('add', 'edit_and_cached_preview', 'speaker_review', 'modes', 'no_provider',
                                                'character_settings', 'cache_manager'))
    (LOGS / 'character-dialog-check.json').write_text(json.dumps(
        dict(passed=passed, checks=checks, frames=len(samples)), indent=2), encoding='utf-8')
    return 0 if passed else 1
