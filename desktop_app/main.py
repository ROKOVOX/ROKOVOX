"""PySide6 shell; capture/OCR/TTS stay in desktop_app.session and the existing core."""

from __future__ import annotations

import json
import sys
import threading
import tempfile
import wave
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, QThread, QTimer, Signal, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QFrame, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton,
    QInputDialog, QMenu, QPlainTextEdit, QScrollArea, QStackedWidget, QTabBar, QTabWidget,
    QToolButton, QVBoxLayout, QWidget, QStyle, QSizePolicy,
)

from live_e2e.registry import default_registry
from live_e2e.game_profile import GameProfile, UNCONFIGURED
from live_e2e.character_scope import CACHE_SCOPE_KEY, SCOPE_OPTIONS, configured_cache_scope, configured_mode
from live_e2e.character_group import is_protagonist, protagonist_ids
from live_e2e.speaker_review import FILENAME as SPEAKER_REVIEW_FILENAME, load as load_speaker_review

from .startup_diagnostics import StartupDiagnostics, thread_failure
from .session import (ROOT, WORK, SessionStop, check_balance, check_connection, device_status,
                      read_config, run_session, save_config, validate_ocr_region)
from .elevenlabs_key_settings import KeySettings
from .paths import CREDENTIALS, USER_ROOT
from .style import apply_theme, settings_layout, settings_primary, settings_surface
from .scroll_safe_combo import ScrollSafeComboBox
from .ui_preferences import theme_settings,load_theme,save_theme
from .ui_language import add_labeled_row, install_ui_language
from .toggle import ToggleSwitch
from .tts_models import MODEL_OPTIONS, selected_model
from . import tts_readiness
from .persistent_turbo import MODE_KEY, PROXY_KEY, turbo_mode
from live_e2e.elevenlabs_route import socks_proxy
from live_e2e.prosody import TURBO_MODEL
from live_e2e.elevenlabs_account import CreditLimitError
from live_e2e.ocr import OCRFrameFailureLimit
from live_e2e.video_source import CaptureSignalError
from .voice_profile_ui import VoiceProfileActions
from .game_archive_ui import GameArchiveActions
from .cast_editor import CastStatusCombo,editor_rows,save_editor
from .character_cards import CharacterCard, CharacterGrid, ElidedLabel, VoiceEditorDialog, preview_icon
from .character_display import character_card_visible, character_portrait
from .character_management import CharacterEdit, GROUPS, card_group, card_name, editor_details, load_cast
from .last_cue import LastCueCard
from .npc_pool_settings import NpcPoolSettings
from .npc_alias_settings import NpcAliasSettings
from .speaker_review_ui import SpeakerReviewDialog, awaiting_review
from . import character_visibility
from .branding import apply_app_icon, gamepad_icon
from .build_info import read_build_info
from .version import APP_VERSION
from .diagnostics_view import (DiagnosticExportDialog, DiagnosticsView, json_for_display, latest_session,
                               saved_game_name, saved_summary, session_date)
from .config_storage import ConfigReadError, ConfigWriteError
from .session import active_game_profile, create_game_profile, existing_game_profile, recover_config
from .game_settings import GameDetailsDialog
from .credit_settings import CREDIT_MESSAGES, credit_limit, parse_limit, LIMIT_KEY
from . import audio_output
from .cache import CACHE_ENABLED_KEY, use_tts_cache
from .offline_cache import enabled as offline_enabled
from .tts_notices import ActiveNotices
from .notification_bar import NotificationBar
from . import cache_cleanup, cache_metadata, cache_trash, game_storage, voice_names
from .paths import DATA
from .character_playback import FILENAME as PLAYBACK_FILENAME, PlaybackPreferences, eligible as playback_eligible
from . import voice_preview
from .cache_catalog import verify_audio
from .cache_page import CachePage
from .cache_trash import CacheOperationError
from .session_chips import SessionChips, VOICE_SCOPE_LABELS
from .layout_helpers import CompactActionRow, LiveStatusGrid, SettingsNavigation



def role(widget, name: str, tone: str | None = None):
    widget.setProperty("role", name)
    if tone:
        widget.setProperty("tone", tone)
    return widget


def tone(widget, value: str):
    widget.setProperty("tone", value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class SessionThread(QThread):
    item = Signal(dict)

    def __init__(self, config: dict, *, isolated=False, game_profile=None, active_cache_tag=None):
        super().__init__()
        self.config = json.loads(json.dumps(config))
        self.stop_flag = SessionStop()
        self.isolated = isolated
        self.game_profile = game_profile
        self.active_cache_tag = active_cache_tag

    def run(self):
        try:
            options = {'game_profile': self.game_profile} if self.game_profile else {}
            if self.active_cache_tag is not None:
                options['active_cache_tag'] = self.active_cache_tag
            if self.isolated:
                with tempfile.TemporaryDirectory(prefix='rokovox-video-') as directory:
                    run_session(self.config, self.stop_flag, self.item.emit,config_path=Path(directory)/'config.json', **options)
            else:
                run_session(self.config, self.stop_flag, self.item.emit, **options)
        except Exception as exc:
            stage = thread_failure(exc)
            if isinstance(exc, CaptureSignalError):
                reason = exc.reason
            elif isinstance(exc, OCRFrameFailureLimit):
                reason = 'ocr'
            elif isinstance(exc, CreditLimitError):
                reason = str(exc) if str(exc) in CREDIT_MESSAGES else 'credit'
            else:
                reason = stage
            self.item.emit(dict(kind='session_failed', reason=reason))

    def stop(self, reason='user_stop', source='stop_button'):
        self.stop_flag.set(reason, source)


class ProbeThread(QThread):
    result = Signal(dict)

    def __init__(self, config: dict):
        super().__init__()
        self.config = config

    def run(self):
        try:
            self.result.emit(device_status(self.config))
        except Exception as exc:
            diagnostic = StartupDiagnostics()
            diagnostic.stage = 'devices/check'
            diagnostic.failure(exc)
            self.result.emit({'error': 'device_probe_failed'})


class BalanceThread(QThread):
    result = Signal(dict)

    def __init__(self, config, *, connection_only=False):
        super().__init__()
        self.config = dict(config)
        self.connection_only = connection_only

    def run(self):
        if self.connection_only:
            try:
                result = check_connection(self.config)
            except Exception:
                result = 'unavailable'
            self.result.emit(dict(connection_status=result))
            return
        try:
            result = check_balance(self.config)
        except Exception:
            result = dict(balance_status='unavailable')
        self.result.emit(result)


class AudioTestThread(QThread):
    def __init__(self, selected):
        super().__init__()
        self.selected = dict(selected)
        self.cancel = threading.Event()
        self.failed = False
        self.message = 'Тестовый сигнал завершён. Если звука нет, выберите другой выход.'

    def run(self):
        try:
            audio_output.play_test(self.selected, self.cancel)
        except Exception as exc:
            self.failed = True
            self.message = str(exc) if isinstance(exc, audio_output.OutputSelectionError) else 'Не удалось проверить аудиовыход. Выберите другой выход.'


class VoicePreviewThread(QThread):
    status = Signal(str)
    generation_requested = Signal()

    def __init__(self, config, registry, character, voice_id, playback, *, cache_entry=None, synthesis=None):
        super().__init__()
        self.config, self.registry = config, registry
        self.character, self.voice_id, self.playback = character, voice_id, playback
        self.cancel = threading.Event()
        self.cache_entry = cache_entry
        self.synthesis = synthesis
        self.failed = False
        self.message = 'Пример воспроизведён.'
        self.require_confirmation = False
        self._generation_answered = threading.Event()
        self._generation_allowed = False

    def answer_generation(self, allowed):
        self._generation_allowed = allowed
        if not allowed:
            self.cancel.set()
        self._generation_answered.set()

    def _confirm_generation(self):
        self.generation_requested.emit()
        while not self.cancel.is_set():
            if self._generation_answered.wait(.05):
                return self._generation_allowed and not self.cancel.is_set()
        return False

    def run(self):
        try:
            if self.cache_entry is None:
                options = {'confirm_generate': self._confirm_generation} if self.require_confirmation else {}
                voice_preview.play(self.config, self.registry, self.character, self.voice_id,
                                   *self.playback, self.cancel, self.status.emit, root=USER_ROOT, data=self.registry.context.root,
                                   synthesis=self.synthesis, **options)
            else:
                try:
                    verify_audio(self.cache_entry, self.cancel.is_set)
                except (OSError, ValueError, wave.Error, EOFError):
                    raise voice_preview.PreviewError('WAV недоступен или повреждён.') from None
                if not self.cancel.is_set():
                    device = audio_output.resolve(**audio_output.selection(self.config))
                    voice_preview.play_cached(self.registry.context.root, self.cache_entry.path, device,
                                              0, 0, self.cancel, self.status.emit)
                    self.message = 'Запись воспроизведена.'
        except (voice_preview.PreviewError, audio_output.OutputSelectionError) as exc:
            self.failed = True
            self.message = str(exc)
        except Exception:
            self.failed = True
            self.message = 'Не удалось подготовить или воспроизвести аудиопример.'
        if self.cancel.is_set():
            self.failed = False
            self.message = 'Предпрослушивание остановлено.'


class ReadinessThread(QThread):
    progress = Signal(int)
    result = Signal(dict)

    def __init__(self, config, registry=None):
        super().__init__()
        self.config = dict(config)
        self.registry = registry
        self.stop_flag = threading.Event()

    def run(self):
        data = self.registry.context.root if self.registry else DATA
        self.result.emit(tts_readiness.check(self.config, self.stop_flag, self.progress.emit,
                                             data=data,
                                             registry=self.registry))


def read_config_for_gui(parent=None, game_profile=None):
    try:
        return read_config(game_profile)
    except ConfigReadError as exc:
        if exc.reason in ('invalid','missing') and exc.backup_status=='valid':
            answer=QMessageBox.question(parent,'Восстановление настроек',
                str(exc)+'\n\nВосстановить предыдущие настройки из резервной копии? '
                'Повреждённый файл будет сохранён отдельно. Озвучка автоматически не запустится.',
                QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer==QMessageBox.StandardButton.Yes:
                return recover_config(game_profile)
        raise


class MainWindow(GameArchiveActions, VoiceProfileActions, QMainWindow):
    def __init__(self, game_profile=None):
        super().__init__()
        self.game_profile = game_profile or active_game_profile()
        self.setWindowIcon(apply_app_icon(QApplication.instance()))
        self.appearance=theme_settings()
        self.theme_name=load_theme(self.appearance)
        apply_theme(QApplication.instance(),self.theme_name)
        self.config = read_config_for_gui(self, self.game_profile)
        self.build_info = read_build_info()
        if self.build_info.get('mode') == 'PERSONAL':
            self.config['lexicon_mode'] = 'original'
        self.audio_test_thread = None
        self.preview_thread = None
        self.preview_picker = None
        self._closing = False
        self._profile_exchange = False
        self.registry = default_registry(self.game_profile)
        self.playback_preferences = PlaybackPreferences.open(self.game_profile.root / PLAYBACK_FILENAME)
        self.hidden_cards_path = self.game_profile.root / character_visibility.FILENAME
        try:
            self.hidden_cards = character_visibility.read(self.hidden_cards_path)
        except (OSError, ValueError, RecursionError):
            self.hidden_cards = set()
        self.session: SessionThread | None = None
        self._session_parameters = None
        self._awaiting_elevenlabs = False
        self.probe: ProbeThread | None = None
        self.balance_worker = None
        self._provider_epoch = 0
        self._balance_epoch = None
        self._provider_offline = None
        self._provider_balance = {'balance_status': 'not_checked'}
        self._provider_model = None
        self.readiness: ReadinessThread | None = None
        self.tts_notices = ActiveNotices()
        self.capture_connected = None
        self._probed_capture = None
        self._audio_available = None
        self.diagnostics = DiagnosticsView()
        self.diagnostics_folder = None
        self.incomplete_export_folder = None
        self.setWindowTitle("ROKOVOX")
        self.setMinimumSize(680, 600)
        self.resize(1160, 790)
        self._build()
        self._saved_settings = self._settings_fields()
        self._sync_offline_status()
        self._initial_probe = QTimer(self, singleShot=True, interval=100)
        self._initial_probe.timeout.connect(self.refresh_devices)
        if self.game_profile.game_id != UNCONFIGURED:
            self._initial_probe.start()

    def _build(self):
        root = QWidget()
        root.setObjectName("appRoot")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(30, 20, 30, 4)
        layout.setSpacing(0)
        header = QHBoxLayout()
        header.setSpacing(10)
        header.addWidget(role(QLabel("ROKOVOX"), "title"), alignment=Qt.AlignmentFlag.AlignVCenter)
        self.active_game_chip = QToolButton()
        self.active_game_chip.setObjectName('activeGameChip')
        self.active_game_chip.clicked.connect(self._open_game_settings)
        self._refresh_active_game_chip()
        header.addWidget(self.active_game_chip, alignment=Qt.AlignmentFlag.AlignVCenter)
        header.addStretch()
        self.stop_outside_live = role(QPushButton('Остановить'), 'danger')
        self.stop_outside_live.setObjectName('headerStop')
        self.stop_outside_live.clicked.connect(lambda: self.start_button.click())
        self.stop_outside_live.hide()
        header.addWidget(self.stop_outside_live, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.header_status = role(ElidedLabel(), 'sessionStatus')
        self.header_status.setFixedHeight(50)
        self.header_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.header_status, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(header)
        layout.addSpacing(10)
        self.notifications = NotificationBar()
        self.tabs = QTabWidget()
        self.tabs.setAccessibleName('Страницы ROKOVOX')
        self.tabs.addTab(self._live_tab(), "Прямой эфир")
        self.character_page = self._characters_tab()
        self.tabs.addTab(self.character_page, "Персонажи")
        self.tabs.currentChanged.connect(self._refresh_stop_access)
        self.settings_page = self._settings_tab()
        self.tabs.addTab(self.settings_page, "Настройки")
        self.tabs.currentChanged.connect(
            lambda index: self._update_game_summary() if self.tabs.widget(index) is self.settings_page else None)
        self.diagnostics_page = self._debug_tab()
        self.tabs.addTab(self.diagnostics_page, "Диагностика")
        self.tabs.currentChanged.connect(self._diagnostics_tab_changed)
        self.cache_page = CachePage(self.game_profile.root, lambda key: card_name(self.registry, key, key),
                                    self, game_id=self.game_profile.game_id,
                                    game_name=self._active_game_name,
                                    voice_labels=lambda: voice_names.catalogue_labels(self.registry),
                                    cleanup_rules=lambda: cache_cleanup.CleanupRules(
                                        self.game_profile.root, self.registry, self.config),
                                    runs=WORK / 'runs', notify=self._notify_action)
        self.cache_page.game_label.hide()
        self.game_formats_menu.addMenu(self.cache_page.exchange_menu)
        self.cache_page.tags_changed.connect(self._set_active_cache_tags)
        self.cache_page.tags_changed.connect(lambda _: self._update_game_summary())
        try:
            self._set_active_cache_tags(cache_metadata.load(self.game_profile.root)['tags'])
        except (OSError, ValueError, RecursionError):
            self._set_active_cache_tags(())
        self.tabs.addTab(self.cache_page, 'Кеш')
        self.tabs.currentChanged.connect(self._cache_tab_changed)
        self.cache_page.play_requested.connect(self._toggle_cached_audio)
        self.cache_page.mutation_changed.connect(self._sync_voice_previews)
        self.cache_page.work_finished.connect(self._resume_close)
        self.cache_page.stop_requested.connect(lambda: self._cancel_picker_preview(self.cache_page))
        if self.game_profile.game_id == UNCONFIGURED:
            for page in (self.character_page, self.cache_page):
                index = self.tabs.indexOf(page)
                self.tabs.setTabEnabled(index, False)
                self.tabs.setTabToolTip(index, 'Сначала добавьте игровой профиль.')
            self.start_button.setEnabled(False)
        self._sync_game_controls()
        self._refresh_header()
        layout.addWidget(self.tabs)
        layout.addWidget(self.notifications)
        self.setCentralWidget(root)

    def _live_tab(self):
        widget = QWidget()
        widget.setObjectName('scrollPage')
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(10)
        status_grid = QGridLayout()
        status_grid.setHorizontalSpacing(12)
        status_grid.setVerticalSpacing(12)

        def status_card(column, title, value, detail, action):
            card = role(QFrame(), "card")
            card.setObjectName('liveStatusCard')
            inner = QVBoxLayout(card)
            inner.setContentsMargins(12, 5, 12, 4)
            inner.setSpacing(1)
            for label in (value, detail):
                label.setWordWrap(not isinstance(label, ElidedLabel))
                label.setMinimumWidth(0)
                policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
                policy.setHeightForWidth(label.wordWrap())
                label.setSizePolicy(policy)
                label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            heading = role(QLabel(title.upper()), "eyebrow")
            row = QHBoxLayout()
            row.setSpacing(4)
            row.addWidget(heading)
            row.addStretch()
            row.addWidget(action)
            inner.addLayout(row)
            inner.addWidget(value)
            inner.addWidget(detail)
            inner.addStretch()
            status_grid.addWidget(card, 0, column)
            status_grid.setColumnStretch(column, 1)

        def settings_link(description, callback):
            button = role(QToolButton(), 'settingsLink')
            button.setText('⚙')
            button.setToolTip(description)
            button.setAccessibleName(description)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setFixedSize(22, 22)
            button.clicked.connect(callback)
            return button

        self.capture_status = role(ElidedLabel(), "value")
        self.capture_status.setFullText(self.config["capture_device"])
        self.capture_detail = role(QLabel("● Проверка"), "status", "muted")
        self.choose_source_button = settings_link('Изменить источник изображения', self.choose_capture_source)
        status_card(0, "Захват", self.capture_status, self.capture_detail, self.choose_source_button)
        self.ocr_status = role(QLabel("Ожидание кадров"), "value")
        self.ocr_detail = role(QLabel(f'{self.config["ocr_fps"]} кадр/с'), "status", "muted")
        status_card(1, "Субтитры", self.ocr_status, self.ocr_detail,
                    settings_link('Настройки распознавания субтитров', lambda: self._focus_setting(self.region_input)))
        self.api_status = role(QLabel("Тариф не определён"), "value")
        self.quota_label = role(QLabel("● Баланс не проверен"), "status", "muted")
        status_card(2, "ElevenLabs", self.api_status, self.quota_label,
                    settings_link('Настройки ElevenLabs', lambda: self._focus_setting(self.model_input)))
        self.audio_status = role(ElidedLabel(), "value")
        self.audio_status.setFullText("Проверка…")
        self.audio_detail = role(QLabel("● Проверка"), "status", "muted")
        status_card(3, "Звук", self.audio_status, self.audio_detail,
                    settings_link('Настройки звука', lambda: self._focus_setting(self.audio_input)))
        self.start_button = role(QPushButton("ЗАПУСТИТЬ ТЕСТ" if self.config["dry_run"]
                                        else "ЗАПУСТИТЬ ОЗВУЧКУ"), "primary")
        self.start_button.setFixedWidth(210)
        self.start_button.clicked.connect(self.toggle_session)
        self._sync_start_icons()
        controls = QHBoxLayout()
        controls.setSpacing(12)
        controls.addWidget(self.start_button)
        controls.addStretch()

        self.current_card = LastCueCard()
        self.current_card.hide()
        self.speaker_label = self.current_card.speaker
        self.text_label = self.current_card.text
        layout.addWidget(self.current_card)
        layout.addStretch()
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setObjectName('scrollViewport')
        scroll.setWidget(widget);self.live_page=scroll
        page=QWidget();outer=QVBoxLayout(page)
        outer.setContentsMargins(3,12,3,0);outer.setSpacing(10)
        outer.addWidget(LiveStatusGrid(status_grid))
        self.session_chips = SessionChips()
        self.session_values = self.session_chips.labels
        outer.addWidget(self.session_chips)
        outer.addLayout(controls)  # Keep Stop reachable while long cues scroll.
        self.offline_stats = role(QLabel(), 'status', 'muted')
        outer.addWidget(self.offline_stats)
        outer.addWidget(scroll, 1)
        return self._first_game_page(page) if self.game_profile.game_id == UNCONFIGURED else page

    def _first_game_page(self, live_page):
        page = QWidget()
        settings_surface(page)
        # Keep the existing live controls for shared status/settings handlers.
        live_page.setParent(page)
        live_page.hide()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(12)
        layout.addStretch()
        self.first_game_icon = QLabel()
        self.first_game_icon.setPixmap(gamepad_icon(44, color='accent').pixmap(QSize(44, 44)))
        layout.addWidget(self.first_game_icon, alignment=Qt.AlignmentFlag.AlignHCenter)
        title = role(QLabel('Добавьте свою первую игру'), 'title')
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        description = role(QLabel('Настройте субтитры и голоса для своей игры. Готовый профиль можно перенести из ZIP.'), 'secondary')
        description.setWordWrap(True)
        description.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(description)
        create = settings_primary(QPushButton('Создать игровой профиль'))
        create.clicked.connect(lambda: self._edit_game(create=True))
        load = QPushButton('Импортировать профиль')
        load.clicked.connect(self._import_game_archive)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(create)
        actions.addWidget(load)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()
        return page

    def _live_parameter_values(self, config, tag):
        mode = 'Тестовый' if config['dry_run'] else 'Офлайн' if offline_enabled(config) else 'ElevenLabs'
        scope = configured_mode(config.get('character_scope_mode'))
        return dict(mode=mode, scope=VOICE_SCOPE_LABELS[scope], game=self._active_game_name, tag=tag)

    def _refresh_session_parameters(self):
        values = self._session_parameters or self._live_parameter_values(self.config, self.active_cache_tag.currentData())
        tone(self.session_values['mode'], 'error' if values['mode'] == 'Тестовый' else 'muted')
        self.session_chips.set_values(values['mode'], values['scope'], values['tag'])

    def _sync_start_icons(self):
        stopping = self._session_parameters is not None
        self.start_button.setIcon(preview_icon(stopping, color='error_text' if stopping else 'accent_text'))
        self.stop_outside_live.setIcon(preview_icon(True, color='error_text'))

    def _characters_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(3, 8, 3, 4)
        layout.setSpacing(8)
        self.character_tabs = QTabBar()
        self.character_tabs.setObjectName('characterTabs')
        self.character_tabs.setProperty('innerTabs', True)
        self.character_tabs.setAccessibleName('Виды персонажей')
        self.character_tabs.setExpanding(False)
        self.character_tabs.setDrawBase(False)
        self.character_tabs.setElideMode(Qt.TextElideMode.ElideNone)
        for title in ('Основные', 'Дополнительные', 'Безымянные NPC'):
            self.character_tabs.addTab(title)
        layout.addWidget(self.character_tabs, alignment=Qt.AlignmentFlag.AlignLeft)

        self.cast_actions = QWidget()
        actions = QHBoxLayout(self.cast_actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self.cast_search = QLineEdit()
        self.cast_search.setPlaceholderText('Поиск персонажа')
        self.cast_search.setAccessibleName('Поиск персонажа')
        self.cast_search.setClearButtonEnabled(True)
        self.cast_search.setMaximumWidth(360)
        actions.addWidget(self.cast_search, 1)
        actions.addStretch()
        self.add_character_button = QPushButton('+ Добавить персонажа')
        self.add_character_button.clicked.connect(lambda: self.open_voice_editor())
        actions.addWidget(self.add_character_button)
        self.speaker_review_button=QPushButton('Новые персонажи')
        self.speaker_review_button.clicked.connect(self._open_speaker_review)
        actions.addWidget(self.speaker_review_button)
        self.cast_more = QToolButton()
        self.cast_more.setObjectName('characterMore')
        self.cast_more.setText('…')
        self.cast_more.setAccessibleName('Действия с персонажами')
        self.cast_more.setToolTip('Действия с персонажами')
        self.cast_more.setFixedSize(36, 36)
        self.cast_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.cast_more)
        self.restore_cards_action = menu.addAction('Восстановить скрытые карточки', self._restore_character_card)
        self.cast_more.setMenu(menu)
        actions.addWidget(self.cast_more)
        layout.addWidget(self.cast_actions)

        self.cast_stack = QStackedWidget()
        layout.addWidget(self.cast_stack, 1)
        self.cast_sections = {}
        for title in ('Основные', 'Дополнительные'):
            widget = QWidget()
            widget.setObjectName('scrollPage')
            column = QVBoxLayout(widget)
            column.setContentsMargins(0, 0, 3, 4)
            column.setSpacing(8)
            grid = CharacterGrid()
            empty = role(QLabel(), 'secondary')
            empty.setWordWrap(True)
            column.addWidget(grid)
            column.addWidget(empty)
            column.addStretch()
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.viewport().setObjectName('scrollViewport')
            scroll.setWidget(widget)
            self.cast_stack.addWidget(scroll)
            self.cast_sections[title] = (scroll, grid, empty)
        self.characters_page = self.cast_sections['Основные'][0]
        self.cast_stack.addWidget(self._npc_tab())
        self.cast_field_store = QWidget(page)
        self.cast_field_store.hide()
        self.cast_cards = {}
        self._populate_cast_cards()
        self.character_tabs.currentChanged.connect(self._select_character_tab)
        self.cast_search.textChanged.connect(self._sync_cast_sections)
        return page

    def _populate_cast_cards(self):
        for _, grid, _ in self.cast_sections.values():
            grid.setCards([])
        for card in self.cast_cards.values():
            card.deleteLater()
        for field in self.cast_field_store.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            field.deleteLater()
        self.voice_fields = {};self.backup_voice_fields = {};self.cast_initial = {}
        self.cast_cards = {};self.cast_titles = {};self.cast_voice_labels = {};self.cast_edit_buttons = {}
        for row in editor_rows(self.registry):
            key=row['id']
            if not character_card_visible(self.registry, key):continue
            title=card_name(self.registry,key,row['display_name'])
            group = dict((value, caption) for caption, value in GROUPS)[card_group(self.registry,key)]
            card=CharacterCard(key,title,lambda checked=False,k=key:self.open_voice_editor(k),
                               parent=self.cast_sections[group][1],
                               preview_callback=lambda checked=False,k=key:self.toggle_voice_preview(k),
                               archive_callback=lambda checked=False,k=key:self._archive_character_card(k),
                               protagonist=is_protagonist(self.registry, key),
                               portrait=character_portrait(self.registry, key),
                               description=self.registry.character_details(key).get('description', ''))
            card.hide()
            name=QLineEdit(row['voice_name'],self.cast_field_store)
            primary=QLineEdit(row['voice_id'],self.cast_field_store)
            backup=QLineEdit(row['backup_voice_id'],self.cast_field_store)
            status=CastStatusCombo(self.cast_field_store)
            status.addItems(['primary','temporary','backup','generic','uncast','unassigned'])
            status.setCurrentText(row['voice_status'])
            self.voice_fields[key]=(name,primary,status);self.backup_voice_fields[key]=backup
            self.cast_initial[key]=(name.text().strip(),primary.text().strip(),backup.text().strip(),status.currentText())
            self.cast_cards[key]=card;self.cast_titles[key]=card.title;self.cast_voice_labels[key]=card.caption
            self.cast_edit_buttons[key]=card.edit
            name.textChanged.connect(lambda _,k=key:self._refresh_character_summary(k))
            primary.textChanged.connect(lambda _,k=key:self._refresh_character_summary(k))
            self._refresh_character_summary(key)
        self._sync_cast_sections()
        self._refresh_speaker_review_count()

    def _select_character_tab(self, index):
        self.cast_stack.setCurrentIndex(index)
        self.cast_actions.setVisible(index < 2)
        if index == 2:
            self.npc_alias_settings.refresh()
        self._sync_cast_sections()

    def _sync_cast_sections(self):
        query = self.cast_search.text().strip().casefold()
        for index, (title, (_, grid, empty)) in enumerate(self.cast_sections.items()):
            cards = [card for key, card in self.cast_cards.items()
                     if card_group(self.registry, key) == GROUPS[index][1] and key not in self.hidden_cards]
            if index == 0:
                leads = {key: rank for rank, key in enumerate(protagonist_ids(self.registry))}
                cards.sort(key=lambda card: leads.get(card.avatar_key, len(leads)))
            self.character_tabs.setTabText(index, f'{title} ({len(cards)})')
            matches = [card for card in cards if query in card.title.full_text.casefold()] if (
                query and index == self.character_tabs.currentIndex()) else cards
            if grid.cards != matches:
                grid.setCards(matches)
            grid.setVisible(bool(matches))
            empty.setText('Персонажи не найдены' if cards else 'В этой группе пока нет персонажей')
            empty.setVisible(not matches)
        count = len(self.hidden_cards.intersection(self.cast_cards))
        self.restore_cards_action.setEnabled(bool(count))
        self.restore_cards_action.setText(f'Восстановить скрытые карточки ({count})' if count else
                                          'Восстановить скрытые карточки')

    def _set_hidden_cards(self, hidden):
        try:
            if character_visibility.read(self.hidden_cards_path) != self.hidden_cards:
                raise ValueError('Visibility changed')
            character_visibility.save(self.hidden_cards_path, hidden)
        except (OSError, ValueError, RecursionError):
            self._notify_action('cards', 'Не удалось сохранить видимость карточек. Проверьте файл или перезапустите приложение.', error=True)
            return
        self.hidden_cards = hidden
        self._sync_cast_sections()
        self._notify_action('cards', 'Видимость карточек сохранена.')

    def _archive_character_card(self, key):
        if self._profile_running():
            self.notifications.show_message('Сначала остановите озвучку или предпрослушивание.')
            return
        name = self.cast_titles[key].full_text
        answer = QMessageBox.question(
            self, 'Скрыть карточку', f'Скрыть карточку «{name}»? Она останется доступна для восстановления.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._set_hidden_cards(self.hidden_cards | {key})

    def _restore_character_card(self):
        titles = {key: card.title.full_text for key, card in self.cast_cards.items() if key in self.hidden_cards}
        duplicates = Counter(titles.values())
        choices = {name if duplicates[name] == 1 else f'{name} ({key})': key for key, name in titles.items()}
        if not choices:
            return
        selected, accepted = QInputDialog.getItem(
            self, 'Восстановить карточку', 'Персонаж', list(choices), 0, False)
        if accepted and selected in choices:
            self._set_hidden_cards(self.hidden_cards - {choices[selected]})

    def _npc_tab(self):
        widget = QWidget()
        widget.setObjectName('scrollPage')
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(3, 4, 3, 8)
        self.npc_pool_settings = NpcPoolSettings(self.game_profile.root / 'npc-voice-pools.json',
                                                 notify=self._notify_action)
        self.npc_pool_settings.preview_requested.connect(self._toggle_npc_preview)
        layout.addWidget(self.npc_pool_settings)
        self.npc_alias_settings = NpcAliasSettings(self.game_profile.aliases, lambda: self.registry,
                                                   self._npc_designations_saved)
        layout.addWidget(self.npc_alias_settings)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setObjectName('scrollViewport')
        scroll.setWidget(widget)
        return scroll

    def _npc_designations_saved(self):
        from live_e2e.registry import _load_default

        _load_default.cache_clear()
        self.registry = default_registry(self.game_profile)
        self._refresh_speaker_review_count()
        self._update_game_summary()

    def _set_npc_editors_enabled(self, enabled):
        self.npc_pool_settings.setEnabled(enabled)
        self.npc_alias_settings.setEnabled(enabled)

    def _open_speaker_review(self):
        if self._profile_running():
            self.notifications.show_message('Сначала остановите озвучку.')
            return
        try:
            dialog = SpeakerReviewDialog(self.registry,self)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            self._notify_action('characters', 'Не удалось прочитать локальные решения.', error=True)
            return
        dialog.exec()
        if dialog.changed:
            self.registry=load_cast(self.registry.path, context=self.game_profile)
            self._refresh_profile_cards()
            self._scope_note_text()
        else:
            self._refresh_speaker_review_count()
        dialog.deleteLater()

    def _refresh_speaker_review_count(self):
        try:
            rows = load_speaker_review(self.registry.path.with_name(SPEAKER_REVIEW_FILENAME),
                                       language=self.registry.language)
            count = sum(awaiting_review(self.registry, row) for row in rows.values())
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            count = 0
        self.speaker_review_button.setText(f'Новые персонажи ({count})' if count else 'Новые персонажи')

    def _refresh_character_summary(self,key):
        voice_id=self._preview_voice(key)
        card = self.cast_cards[key]
        card.updateVoice(voice_id)
        card.updatePlayback(*self.playback_preferences.get(key))
        self._sync_preview_card(key)

    def _preview_voice(self,key):
        profile=getattr(self.registry,'_profile',None)
        return (profile.data['assignments'].get(key,{}).get('primary_voice_id') or '') if profile else ''

    def _preview_conflict(self):
        return (self._closing or self._profile_exchange or self.readiness is not None or (self.session and self.session.isRunning())
                or (self.audio_test_thread and self.audio_test_thread.isRunning())
                or (hasattr(self, 'cache_page') and (
                    self.cache_page.mutator is not None or self.cache_page.transfer_pending)))

    def _sync_preview_card(self,key):
        worker = self.preview_thread
        active = worker is not None and worker.character == key and not getattr(worker, 'picker_owned', False)
        card = self.cast_cards[key]
        card.set_preview_state(
            active or (worker is None and bool(self._preview_voice(key)) and not self._preview_conflict()),
            active, active and worker.cancel.is_set(), local_only=voice_preview.local_only(self.config))

    def _sync_voice_previews(self):
        for key in self.cast_cards:
            self._sync_preview_card(key)
        worker = self.preview_thread
        active_npc = worker is not None and worker.character is None and not getattr(worker, 'picker_owned', False)
        self.npc_pool_settings.set_preview_state(
            worker is None and not self._preview_conflict(), worker.voice_id if active_npc else None,
            active_npc and worker.cancel.is_set(), local_only=voice_preview.local_only(self.config))
        if hasattr(self, 'cache_page'):
            self.cache_page.set_available(worker is None and not self._preview_conflict())
        self._sync_game_controls()

    def _cache_tab_changed(self):
        if not self._closing and self.tabs.currentWidget() is self.cache_page:
            self.cache_page.set_available(self.preview_thread is None and not self._preview_conflict())
            if self.cache_page.stores is None or self.cache_page.dirty:
                self.cache_page.scan()
            else:
                self.cache_page.refresh_rules()

    def _set_active_cache_tags(self, tags):
        CachePage._fill(self.active_cache_tag, 'Без тега', sorted(tags, key=str.casefold), str)
        self._refresh_session_parameters()

    def _refresh_cache_catalogue(self):
        self.cache_page.dirty = True
        self._cache_tab_changed()

    def _toggle_cached_audio(self, entry):
        if self.preview_thread is not None or self._preview_conflict():
            self.cache_page.set_status('Остановите текущую озвучку или предпрослушивание.')
            return
        output = self.audio_input.currentData()
        if not output or output.get('available') is False:
            self._notify_action('cached_audio', 'Выберите доступный аудиовыход в настройках.', error=True)
            return
        self.notifications.set_issue('cached_audio', '')
        config = dict(audio_output_device=output['name'], audio_output_hostapi=output.get('hostapi'))
        worker = VoicePreviewThread(config, self.registry, None, entry.voice_id, (0, 0), cache_entry=entry)
        self._start_preview(worker, self.cache_page, 'Проверяем WAV…')

    def toggle_voice_preview(self, key):
        self._toggle_preview(key, self._preview_voice(key))

    def _toggle_npc_preview(self, voice_id):
        self._toggle_preview(None, voice_id)

    def _connect_voice_picker(self, dialog, picker, key=None, playback=None, synthesis=None):
        picker.play_requested.connect(lambda: self._toggle_preview(
            key, picker.voice(), picker=picker, playback=playback() if playback else (0, 0),
            synthesis=synthesis() if synthesis else None))
        picker.changed.connect(lambda: self._cancel_picker_preview(picker))
        dialog.finished.connect(lambda _: self._cancel_picker_preview(picker, closing=True))

    def _cancel_picker_preview(self, picker, *, closing=False):
        if self.preview_picker is not picker or self.preview_thread is None:
            return
        self.preview_thread.cancel.set()
        if closing:
            self.preview_picker = None
        else:
            picker.set_status('Останавливаем предпрослушивание…')
            picker.preview_state(True, True)

    def _toggle_preview(self, key, voice_id, *, picker=None, playback=None, synthesis=None):
        npc = key is None
        if self.preview_thread is not None:
            if picker is not None:
                self._cancel_picker_preview(picker)
            elif not getattr(self.preview_thread, 'picker_owned', False) and self.preview_thread.character == key and (
                    not npc or self.preview_thread.voice_id == voice_id):
                self.preview_thread.cancel.set()
                self.notifications.show_message('Останавливаем предпрослушивание…')
                self._sync_voice_previews()
            return
        if self._preview_conflict() or not voice_id:
            return
        show_status = picker.set_status if picker else self._preview_notice
        try:
            phrase = voice_preview.validate_phrase(self.preview_phrase_input.text())
            output = self.audio_input.currentData()
            if not output or output.get('available') is False:
                raise voice_preview.PreviewError('Выберите доступный аудиовыход в настройках.')
        except voice_preview.PreviewError as exc:
            show_status(str(exc), error=True)
            return
        config = dict(self.config, audio_output_device=output['name'],
                      audio_output_hostapi=output.get('hostapi'), **{voice_preview.PHRASE_KEY:phrase})
        if playback is None:
            playback = (0, 0) if npc else self.playback_preferences.get(key)
        worker = VoicePreviewThread(config, self.registry, key, voice_id, playback, synthesis=synthesis)
        self._start_preview(worker, picker, 'Загрузка примера…')

    def _start_preview(self, worker, picker, message):
        self.preview_thread = worker
        worker.picker_owned = picker is not None
        self.preview_picker = picker
        worker.status.connect(self._preview_progress)
        worker.finished.connect(self._finish_voice_preview)
        if getattr(picker, 'inline_preview', False):
            worker.require_confirmation = True
            worker.generation_requested.connect(self._confirm_preview_generation)
        if picker:
            picker.set_status(message)
            picker.preview_state(True)
        else:
            self._preview_notice(message)
        self._sync_voice_previews()
        worker.start()

    def _confirm_preview_generation(self):
        worker = self.sender()
        if worker is None:
            return
        picker = self.preview_picker
        if worker is not self.preview_thread or picker is None or worker.cancel.is_set() or self._closing:
            worker.answer_generation(False)
            return
        yes = QMessageBox.StandardButton.Yes
        allowed = QMessageBox.question(picker.window(), 'Создать аудиопример?',
            'Для этого голоса нет сохранённого примера. Запрос к ElevenLabs может расходовать кредиты. Продолжить?',
            yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == yes
        worker.answer_generation(allowed and self.preview_picker is picker and not worker.cancel.is_set())

    def _preview_progress(self, message):
        if self.preview_thread and not self.preview_thread.cancel.is_set():
            if getattr(self.preview_thread, 'picker_owned', False):
                if self.preview_picker:
                    self.preview_picker.set_status(message)
                return
            self._preview_notice(message)

    def _preview_notice(self, message, *, error=False):
        self._notify_action('preview', message, error=error)

    def _finish_voice_preview(self):
        worker = self.preview_thread
        self.preview_thread = None
        if self._closing:
            worker.deleteLater()
            self._resume_close()
            return
        if getattr(worker, 'picker_owned', False):
            if self.preview_picker:
                self.preview_picker.preview_state(False)
                self.preview_picker.set_status(worker.message, error=worker.failed)
        else:
            self._preview_notice(worker.message, error=worker.failed)
        self.preview_picker = None
        worker.deleteLater()
        self._sync_voice_previews()
        self._refresh_cache_catalogue()

    def _profile_running(self):
        return self._profile_exchange or self.preview_thread is not None or super()._profile_running()

    def open_voice_editor(self,key=None):
        if self._profile_running():
            self.notifications.show_message('Сначала остановите текущую сессию.')
            return
        row=next((r for r in editor_rows(self.registry) if r['id']==key), {'voice_id': ''})
        identity=editor_details(self.registry,key)
        previous_tab=self.character_tabs.currentIndex()
        scroll=list(self.cast_sections.values())[min(previous_tab,1)][0].verticalScrollBar()
        position=scroll.value()
        edit=CharacterEdit(self.registry,key)
        selected_group=identity[2]
        selected_name=identity[0]
        original_protagonist=is_protagonist(self.registry,key)
        selected_protagonist=original_protagonist
        def editor_values(dialog):
            return (dialog.identity_values(), dialog.primary.text().strip(), dialog.protagonist.isChecked(),
                    dialog.playback_values() if dialog.playback is not None else None,
                    dialog.synthesis_values(), dialog.description.toPlainText())

        def save(dialog):
            nonlocal selected_group, selected_name, selected_protagonist
            if self._profile_running():
                dialog.fail('Сначала остановите текущую сессию.');return False
            try:
                values = editor_values(dialog)
                (selected_name, labels, selected_group), voice, hero, playback_values, synthesis, description = values
                voice_name_change = dialog.voice_picker.pending_voice_name()
                if key is not None and values == initial_values and (
                        dialog.portrait_change is not None or voice_name_change is not None):
                    edit.save_card_details(dialog.portrait_change, voice, voice_name_change)
                    return True
                selected_protagonist=selected_group == 'main' and hero
                if original_protagonist and selected_group != 'main' and QMessageBox.question(
                        dialog, 'Перенести персонажа?',
                        'При переносе в «Дополнительные» статус главного героя будет снят.',
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return False
                edit.save(selected_name, labels, voice, selected_group, playback_values,
                          protagonist=selected_protagonist, synthesis=synthesis,
                          description=description, portrait=dialog.portrait_change, voice_name_change=voice_name_change)
            except FileExistsError:
                dialog.fail('Данные изменились. Откройте редактор заново.');return False
            except OSError:
                dialog.fail('Не удалось сохранить настройки персонажа. Проверьте доступ к файлам.');return False
            except (ValueError,TypeError,KeyError) as exc:
                text=str(exc)
                dialog.fail(text if text and 'А' <= text[0] <= 'Я' else
                            'Проверьте игровую метку и Voice ID. Допустимы латинские буквы, цифры, дефис и подчёркивание.');return False
            return True
        playback=self.playback_preferences.get(key) if key is None or playback_eligible(self.registry,key) else None
        dialog=VoiceEditorDialog(identity[0],row,save,self,playback=playback,identity=identity,
                                 registry=self.registry,protagonist=original_protagonist,
                                 synthesis=self.registry.synthesis_policy(key),
                                 description=self.registry.character_details(key).get('description', ''),
                                 portrait=character_portrait(self.registry, key))
        initial_values = editor_values(dialog)
        self._connect_voice_picker(dialog, dialog.voice_picker, key,
                                   dialog.playback_values if playback is not None else None, dialog.synthesis_values)
        if dialog.exec():
            if dialog.voice_picker.pending_voice_name() is not None:
                self._refresh_cache_catalogue()
            self.registry=load_cast(self.registry.path, context=self.game_profile)
            self.playback_preferences.reload()
            if key is None or (selected_name, selected_group, selected_protagonist) != (
                    identity[0], identity[2], original_protagonist):
                self._refresh_profile_cards()
                self.character_tabs.setCurrentIndex(0 if selected_group == 'main' else 1)
            else:
                updated=next(r for r in editor_rows(self.registry) if r['id']==key)
                name,primary,status=self.voice_fields[key]
                name.setText(updated['voice_name']);primary.setText(updated['voice_id'])
                self.backup_voice_fields[key].setText(updated['backup_voice_id']);status.setCurrentText(updated['voice_status'])
                self.cast_initial[key]=(name.text().strip(),primary.text().strip(),self.backup_voice_fields[key].text().strip(),status.currentText())
                self._refresh_character_summary(key)
                self.cast_cards[key].set_description(self.registry.character_details(key).get('description', ''))
                self._refresh_speaker_review_count()
                if dialog.portrait_change is not None:
                    card = self.cast_cards[key]
                    card.set_portrait(character_portrait(self.registry, key))
            if self.character_tabs.currentIndex() == previous_tab:
                scroll.setValue(position)
            self._scope_note_text()
        dialog.deleteLater()

    def _settings_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        settings_surface(page)
        settings_layout(layout, (3, 10, 3, 0), spacing=8)

        self.theme_input = ScrollSafeComboBox()
        self.theme_input.addItem('Светлая', 'light')
        self.theme_input.addItem('Тёмная', 'dark')
        self.theme_input.setCurrentIndex(self.theme_input.findData(self.theme_name))
        self.theme_input.currentIndexChanged.connect(self._theme_changed)

        self.capture_input = ScrollSafeComboBox()
        self.capture_input.setAccessibleName('Устройство захвата')
        self.capture_input.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.capture_input.setMinimumContentsLength(12)
        saved_capture = self.config['capture_device']
        self.capture_input.addItem(saved_capture or 'Источник не выбран', saved_capture)
        capture_row, self.capture_refresh = self._device_row(
            self.capture_input, 'Обновить список устройств захвата', self.refresh_devices)
        self.capture_note = role(QLabel('Ожидание проверки устройств.'), 'secondary')
        self.capture_note.setWordWrap(True)
        self.audio_input = ScrollSafeComboBox()
        self.audio_input.setAccessibleName('Устройство воспроизведения')
        self.audio_input.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.audio_input.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.audio_input.setMinimumContentsLength(12)
        audio_row, self.audio_refresh = self._device_row(
            self.audio_input, 'Обновить список устройств воспроизведения', self.reload_audio_outputs)
        self.audio_test = QPushButton('Проверить звук')
        self.audio_test.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume))
        self.audio_test.setToolTip('Воспроизвести короткий сигнал через выбранный аудиовыход')
        self.audio_test.clicked.connect(self.test_audio_output)
        self.audio_note = QLabel('Смена аудиовыхода применяется при следующем запуске сессии.')
        self.audio_note.setWordWrap(True)
        self.refresh_audio_outputs()
        self.region_input = QLineEdit(", ".join(map(str, self.config["ocr_region"])))
        self.model_input = ScrollSafeComboBox()
        self.model_input.setAccessibleName('Модель синтеза')
        for label, model in MODEL_OPTIONS:
            self.model_input.addItem(label, model)
        self.model_input.setCurrentIndex(self.model_input.findData(selected_model(self.config)))
        self.model_input.currentIndexChanged.connect(self._model_changed)
        self.connection_input = ScrollSafeComboBox()
        self.connection_input.addItem('Разовое подключение', 'legacy')
        self.connection_input.addItem('Постоянное подключение', 'persistent')
        self.connection_input.setCurrentIndex(self.connection_input.findData(turbo_mode(self.config)))
        self.connection_input.setToolTip('Только для Turbo. Применяется при следующем запуске озвучки.')
        self.cache_check = ToggleSwitch()
        self.cache_check.setAccessibleName('Использовать кэш озвучки')
        self.cache_check.setToolTip('Применяется при следующем запуске сессии. Сохранённые записи остаются в кеше.')
        self.cache_check.setChecked(use_tts_cache(self.config))
        self.offline_check = ToggleSwitch()
        self.offline_check.setAccessibleName('Офлайн-режим (только кеш)')
        self.offline_check.setToolTip('Озвучивает сохранённые реплики. ElevenLabs и проверка баланса отключены.')
        self.offline_check.setChecked(bool(self.config.get('cache_only')))
        self.offline_check.toggled.connect(self._offline_changed)
        self.cache_warning = role(QLabel(), 'status', 'warning')
        self.cache_warning.setWordWrap(True)
        self.cache_check.toggled.connect(self._cache_changed)
        self.cache_scope_input = ScrollSafeComboBox()
        self.cache_scope_input.setMinimumContentsLength(8)
        self.cache_scope_input.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cache_scope_input.setAccessibleName('Охват кэширования')
        self.cache_scope_input.setToolTip('Применяется при следующем запуске. В режиме «Только кэш» исключённые реплики пропускаются.')
        for label, value in SCOPE_OPTIONS:
            self.cache_scope_input.addItem(label, value)
        self.cache_scope_input.setCurrentIndex(self.cache_scope_input.findData(configured_cache_scope(self.config).value))
        self.cache_scope_input.currentIndexChanged.connect(self._cache_scope_changed)
        self.active_cache_tag = ScrollSafeComboBox()
        self.active_cache_tag.setAccessibleName('Активный тег кеша')
        self.active_cache_tag.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.active_cache_tag.setMinimumContentsLength(8)
        self.active_cache_tag.setToolTip('Применяется к записям кеша в следующей сессии.')
        self.active_cache_tag.currentIndexChanged.connect(self._refresh_session_parameters)
        self.proxy_input = QLineEdit(self.config.get(PROXY_KEY,''))
        self.proxy_input.setPlaceholderText('socks5h://<локальный IP>:<порт>')
        self.proxy_input.setToolTip('Адрес SOCKS5-прокси для ElevenLabs. Если отдельный прокси не нужен, оставьте поле пустым.')
        self.credit_limit_input=QLineEdit(str(credit_limit(self.config)))
        self.credit_limit_input.setAccessibleName('Лимит расхода кредитов на сессию')
        self.credit_limit_input.setToolTip('0 — без дополнительного лимита. Положительное число ограничивает расход за один запуск озвучки.')
        self.lexicon_input = None
        lexicon_rows = []
        if self.build_info.get('mode') != 'PERSONAL':
            self.lexicon_input = ScrollSafeComboBox()
            self.lexicon_input.setAccessibleName("Режим лексики")
            for label, mode in (("Оригинал", "original"), ("Жёсткий", "hard"), ("Мягкий", "soft")):
                self.lexicon_input.addItem(label, mode)
            index = self.lexicon_input.findData(self.config.get("lexicon_mode", "original"))
            self.lexicon_input.setCurrentIndex(max(0, index))
            self.config["lexicon_mode"] = self.lexicon_input.currentData()
            self.lexicon_input.currentIndexChanged.connect(self._lexicon_changed)
            lexicon_rows.append(("Режим лексики:", self.lexicon_input))
        self.scope_input=ScrollSafeComboBox()
        self.scope_input.setAccessibleName('Охват озвучивания')
        for mode, label in VOICE_SCOPE_LABELS.items():
            self.scope_input.addItem(label, mode.value)
        self.scope_input.setPlaceholderText('Выберите охват озвучивания')
        self.config['character_scope_mode']=configured_mode(self.config.get('character_scope_mode')).value
        self.scope_input.setCurrentIndex(self.scope_input.findData(self.config['character_scope_mode']))
        self.scope_note=role(QLabel(),'secondary')
        self.scope_note.setWordWrap(True)
        self._scope_note_text()
        self.scope_input.currentIndexChanged.connect(self._scope_changed)
        self.dry_check = ToggleSwitch()
        self.dry_check.setAccessibleName('Тестовый режим')
        self.dry_check.setChecked(self.config['dry_run'])
        self.dry_check.toggled.connect(self._mode_changed)
        self.mode_caption = role(QLabel(), 'body')
        self.mode_caption.setWordWrap(True)
        self.key_settings = KeySettings(CREDENTIALS, self._check_key_connection, self._key_changed,
                                        self._can_edit_key, notify=self._notify_action)
        self.preview_phrase_input = QLineEdit(voice_preview.configured_phrase(self.config, self.registry.language))
        self.preview_phrase_input.setAccessibleName('Фраза для проверки голоса')
        self.preview_phrase_input.setToolTip(f'Общая фраза для всех персонажей, до {voice_preview.MAX_PHRASE} символов.')
        self.debug_check = ToggleSwitch()
        self.debug_check.setAccessibleName("Подробные события в журнале")
        self.debug_check.setChecked(self.config["debug_mode"])
        self.theme_notice = role(QLabel('Применяем тему…'), 'secondary')
        self.theme_notice.hide()
        mode = self.build_info.get('mode')
        commit = self.build_info.get('source_commit')
        built_at = self.build_info.get('built_at')
        version = self.build_info.get('version') or APP_VERSION
        product = f'ROKOVOX {version}'
        about_title = role(QLabel(product), 'section')
        about_title.setObjectName('aboutBuildTitle')
        edition = f'Редакция {mode}' if mode else 'Редакция сборки недоступна'
        build_date = (f'Дата сборки {datetime.fromisoformat(built_at):%d.%m.%Y} (UTC)'
                      if built_at else 'Дата сборки недоступна')
        display_commit = f'Коммит {commit[:7]}' if commit else 'Коммит сборки недоступен'
        about = role(QLabel('\n'.join((edition, build_date, display_commit))), 'body')
        about.setObjectName('aboutBuild')
        about.setTextFormat(Qt.TextFormat.PlainText)
        about.setWordWrap(True)
        about.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        copied = '\n'.join((product, edition, f'Дата сборки {built_at}' if built_at else build_date,
                            f'Коммит {commit}' if commit else display_commit))
        copy_build = QPushButton('Копировать сведения')
        copy_build.setObjectName('copyBuildInfo')
        copy_build.clicked.connect(lambda: QApplication.clipboard().setText(copied))
        game_rows = [('', self._game_controls())]
        self.cloud_note = role(QLabel('В офлайн-режиме сетевые настройки ElevenLabs и проверки недоступны.'), 'secondary')
        self.cloud_note.setWordWrap(True)
        sections = (
            ('game', 'Игровые профили', game_rows),
            ('elevenlabs', 'ElevenLabs', [
                ('Ключ API', self.key_settings), ('', self.cloud_note),
                ('Модель синтеза', self.model_input), ('Соединение Turbo', self.connection_input),
                ('Прокси ElevenLabs', self.proxy_input), ('Лимит расхода кредитов на сессию', self.credit_limit_input),
                ('', self._connection_checks()),
            ]),
            ('speech', 'Озвучивание', [
                ('Охват озвучивания', self.scope_input), ('', self.scope_note), *lexicon_rows,
                ('Тестовый режим', self.dry_check), ('Офлайн-режим (только кеш)', self.offline_check),
                ('', self.mode_caption),
                ('Фраза для проверки голоса', self.preview_phrase_input),
            ]),
            ('capture', 'Захват и OCR', [
                ('Устройство захвата', capture_row), ('', self.capture_note),
                ('Область распознавания (X, Y, ширина, высота)', self.region_input),
            ]),
            ('sound', 'Звук', [
                ('Устройство вывода', audio_row),
                ('', self.audio_test), ('', self.audio_note),
            ]),
            ('appearance', 'Оформление', [('Тема оформления', self.theme_input), ('', self.theme_notice)]),
            ('about', 'О программе', [('', about_title), ('', about), ('', copy_build),
                ('', role(QLabel('Диагностика'), 'section')), ('Подробный журнал', self.debug_check)]),
        )
        self.settings_nav = SettingsNavigation()
        self.settings_nav.setObjectName('settingsNavigation')
        self.settings_nav.setFrameShape(QFrame.Shape.NoFrame)
        self.settings_nav.setAccessibleName('Разделы настроек')
        self.settings_nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.settings_stack = QStackedWidget()
        self.settings_sections = {}
        for key, title, rows in sections:
            section = self._settings_section(title, rows)
            self.settings_sections[key] = section
            self.settings_nav.addItem(title)
            self.settings_stack.addWidget(section)
        self.settings_nav.setFixedWidth(self.settings_nav.sizeHintForColumn(0) + 24)
        self.settings_nav.currentRowChanged.connect(self.settings_stack.setCurrentIndex)
        self.settings_nav.currentRowChanged.connect(lambda index: self._update_game_summary() if index == 0 else None)
        self.settings_nav.setCurrentRow(0)
        content = QHBoxLayout()
        content.setSpacing(12)
        content.addWidget(self.settings_nav)
        content.addWidget(self.settings_stack, 1)
        layout.addLayout(content, 1)

        self.save_settings_button = settings_primary(QPushButton('Сохранить настройки'))
        self.save_settings_button.setEnabled(False)
        self.save_settings_button.clicked.connect(self._save_pending_settings)
        layout.addWidget(self.save_settings_button, alignment=Qt.AlignmentFlag.AlignRight)
        for combo in (self.capture_input, self.audio_input, self.connection_input):
            combo.currentIndexChanged.connect(self._sync_settings_save)
        for field in (self.region_input, self.proxy_input, self.credit_limit_input, self.preview_phrase_input):
            field.textChanged.connect(self._sync_settings_save)
        for control in (self.dry_check, self.debug_check):
            control.toggled.connect(self._sync_settings_save)
        self.key_settings.field.textChanged.connect(self._sync_settings_save)
        self.capture_input.currentIndexChanged.connect(self._show_capture_choice)
        return page

    def _device_row(self, control, label, refresh):
        row = QWidget()
        row.setFocusProxy(control)
        layout = settings_layout(QHBoxLayout(row), (0, 0, 0, 0), spacing=6)
        layout.addWidget(control, 1)
        button = QToolButton()
        button.setProperty('role', 'voiceEdit')
        button.setFixedSize(30, 30)
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.clicked.connect(refresh)
        layout.addWidget(button)
        return row, button

    def _settings_section(self, title, rows):
        widget = QWidget()
        widget.setObjectName('scrollPage')
        layout = QVBoxLayout(widget)
        settings_layout(layout, (10, 4, 10, 6), spacing=8)
        layout.addWidget(role(QLabel(title), 'section'))
        form = settings_layout(QFormLayout(), (0, 0, 0, 0), spacing=6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for label, control in rows:
            if label:
                add_labeled_row(form, label, control, wrap=True)
                if isinstance(control, (QLineEdit, QComboBox)):
                    control.setMinimumWidth(128)
                if control is self.key_settings:
                    form.labelForField(control).setBuddy(control.field)
                elif control.focusProxy() is not None:
                    form.labelForField(control).setBuddy(control.focusProxy())
            elif isinstance(control, QPushButton):
                button_row = QHBoxLayout()
                button_row.addWidget(control)
                button_row.addStretch()
                form.addRow(button_row)
            else:
                form.addRow(control)
        layout.addLayout(form)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setObjectName('scrollViewport')
        scroll.setWidget(widget)
        return scroll

    def _game_controls(self):
        panel = QWidget()
        groups = settings_layout(QVBoxLayout(panel), (0, 0, 0, 0), spacing=8)
        game_title = role(QLabel('Активная игра'), 'eyebrow')
        groups.addWidget(game_title)
        self.game_input = ScrollSafeComboBox()
        self.game_input.setMinimumContentsLength(21)
        self.game_input.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.game_input.setMinimumWidth(146)
        self.game_input.setMaximumWidth(240)
        self.game_input.setAccessibleName(game_title.text())
        game_title.setBuddy(self.game_input)
        self._reload_game_choices()
        self.game_input.currentIndexChanged.connect(self._select_game)
        self.add_game = QPushButton('Создать')
        self.add_game.setAccessibleName('Создать игру')
        self.add_game.setToolTip('Создать игру')
        self.add_game.clicked.connect(lambda: self._edit_game(create=True))
        self.change_game = QPushButton('Название и языки')
        self.change_game.clicked.connect(self._edit_game)
        groups.addWidget(CompactActionRow(self.game_input, self.add_game, self.change_game, flexible=self.game_input))
        self.game_summary = role(QLabel(), 'secondary')
        self.game_summary.setWordWrap(True)
        groups.addWidget(self.game_summary)
        groups.addSpacing(2)
        groups.addWidget(role(QLabel('Перенос игрового профиля'), 'eyebrow'))
        self.import_game_archive = QPushButton('Импорт ZIP')
        self.export_game_archive = QPushButton('Экспорт ZIP')
        self.import_game_archive.clicked.connect(lambda: self._import_game_archive())
        self.export_game_archive.clicked.connect(lambda: self._export_game_archive())
        self.game_formats = QPushButton('Другие форматы')
        self.game_formats_menu = QMenu(self.game_formats)
        self.game_formats.setMenu(self.game_formats_menu)
        self.import_profile_action = self.game_formats_menu.addAction(
            'Импорт голосовых назначений', self.import_voice_profile)
        self.export_profile_action = self.game_formats_menu.addAction(
            'Экспорт голосовых назначений', self.export_voice_profile)
        groups.addWidget(CompactActionRow(self.import_game_archive, self.export_game_archive, self.game_formats))
        groups.addSpacing(2)
        groups.addWidget(role(QLabel('Кеширование'), 'eyebrow'))
        cache = settings_layout(QFormLayout(), (0, 0, 0, 0), spacing=6)
        cache.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        cache.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.FieldsStayAtSizeHint)
        self.cache_scope_input.setMinimumWidth(245)
        self.active_cache_tag.setMinimumWidth(245)
        for label, control in (('Использовать кеш', self.cache_check),
                               ('Охват кэширования', self.cache_scope_input),
                               ('Активный тег кеша', self.active_cache_tag)):
            add_labeled_row(cache, label, control, wrap=True)
        groups.addLayout(cache)
        groups.addWidget(self.cache_warning)
        self._update_game_summary()
        return panel

    def _reload_game_choices(self):
        previous = self.game_input.blockSignals(True)
        self.game_input.clear()
        if self.game_profile.shared_config is not None:
            for game_id, name in game_storage.list_games(self.game_profile.root.parent):
                self.game_input.addItem(name, game_id)
        self.game_input.setPlaceholderText('Выберите игру')
        self.game_input.setCurrentIndex(self.game_input.findData(self.game_profile.game_id))
        self.game_input.blockSignals(previous)

    def _update_game_summary(self):
        if not hasattr(self, 'game_summary'):
            return
        if self.game_input.count() == 0:
            self.game_summary.setText('Игровых профилей пока нет. Создайте игру или импортируйте ZIP.')
            return
        from .game_archive_ui import audio_count
        labels = getattr(self.npc_alias_settings, 'designation_count', 'нет сведений')
        self.game_summary.setText(f'Персонажи: {len(self.registry.characters)} · Метки NPC: {labels} · '
                                  f'Аудиозаписи: {audio_count(self.game_profile.root)}')

    def _game_busy(self):
        return (self.preview_thread is not None or self._preview_conflict()
                or self.balance_worker is not None)

    def _sync_game_controls(self):
        if hasattr(self, 'game_input'):
            enabled = not self._game_busy()
            for widget in (self.game_input, self.add_game, self.import_game_archive):
                widget.setEnabled(enabled)
            for widget in (self.change_game, self.export_game_archive):
                widget.setEnabled(enabled and self.game_profile.game_id != UNCONFIGURED)
            self.game_formats.setEnabled(enabled and self.game_profile.game_id != UNCONFIGURED)

    def _select_game(self):
        game_id = self.game_input.currentData()
        if game_id is None or game_id == self.game_profile.game_id:
            return
        self.game_input.blockSignals(True)
        self.game_input.setCurrentIndex(self.game_input.findData(self.game_profile.game_id))
        self.game_input.blockSignals(False)
        self._change_game_profile(lambda: existing_game_profile(self.game_profile.root.parent, game_id))

    def _edit_game(self, create=False):
        if self._game_busy():
            return
        language = self.registry.language
        current = {} if create else dict(name=game_storage.title(self.game_profile),
                                          ocr_tag=language.ocr_tag, tts_code=language.tts_code)
        dialog = GameDetailsDialog(self, **current)
        try:
            while dialog.exec():
                details = dialog.details()
                def change():
                    if create:
                        return create_game_profile(*details)
                    game_storage.edit_game(self.game_profile, *details)
                    return self.game_profile
                changed = self._change_game_profile(change)
                if changed is None or changed:
                    return
                if self._game_busy():
                    return
        finally:
            dialog.deleteLater()

    def _change_game_profile(self, change, *, message='Игровой профиль открыт.', settings_confirmed=False):
        if self._game_busy() or self.cache_page.worker is not None:
            self.notifications.show_message('Дождитесь завершения текущей операции.')
            return False
        if self.probe is not None:
            self.notifications.show_message('Дождитесь завершения проверки устройств.')
            return False
        if not settings_confirmed and not self._confirm_settings_before_game_change():
            return None
        replacement = None
        try:
            with cache_trash.maintenance(self.game_profile.root), cache_metadata.idle_writer():
                profile = change()
                cache_trash.ensure_idle(profile.root)
                replacement = MainWindow(profile)
                if profile.game_id != self.game_profile.game_id:
                    game_storage.select_game(profile)
        except (OSError, ValueError, TypeError, RecursionError, CacheOperationError) as exc:
            if replacement is not None:
                replacement.deleteLater()
            self._notify_action('game', str(exc) if isinstance(exc, (ValueError, CacheOperationError))
                                else 'Не удалось открыть или сохранить профиль игры.', error=True)
            return False
        replacement.setGeometry(self.geometry())
        replacement.tabs.setCurrentWidget(replacement.settings_page)
        replacement._open_settings_section('game')
        QApplication.instance()._rokovox_window = replacement
        replacement.show()
        replacement.notifications.show_message(message)
        self._initial_probe.stop()
        self.close()
        self.deleteLater()
        return True

    def _connection_checks(self):
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(role(QLabel('Проверки ElevenLabs'), 'section'))
        buttons = QGridLayout()
        buttons.setSpacing(6)
        self.balance_button = QPushButton('Проверить баланс')
        self.balance_button.clicked.connect(self.refresh_balance)
        buttons.addWidget(self.key_settings.check, 0, 0)
        buttons.addWidget(self.balance_button, 0, 1)
        layout.addLayout(buttons)
        self.connection_balance = role(QLabel(self.quota_label.text()), 'status', 'muted')
        self.connection_balance.setWordWrap(True)
        layout.addWidget(self.connection_balance)
        return panel

    def reload_audio_outputs(self):
        if self.audio_test_thread and self.audio_test_thread.isRunning():
            self.notifications.show_message('Дождитесь завершения тестового сигнала.')
            return
        if self.session and self.session.isRunning():
            self.notifications.show_message('Для обновления аудиовыходов остановите сессию. Затем выберите выход и запустите сессию.')
            return
        if self.probe and self.probe.isRunning():
            self.notifications.show_message('Дождитесь окончания проверки устройств и нажмите «Обновить список».')
            return
        try:outputs=audio_output.refresh_catalog()
        except Exception:
            self._notify_action('audio', 'Не удалось обновить аудиовыходы. Проверьте подключение и повторите обновление.', error=True)
            return
        self.refresh_audio_outputs(outputs)

    def test_audio_output(self):
        if self.cache_page.mutator is not None:
            return
        if self.preview_thread is not None:
            self.notifications.show_message('Сначала остановите предпрослушивание голоса.')
            return
        if self.audio_test_thread and self.audio_test_thread.isRunning():
            return
        if self.session and self.session.isRunning():
            self.notifications.show_message('Для проверки звука сначала остановите сессию.')
            return
        if self.probe and self.probe.isRunning():
            self.notifications.show_message('Дождитесь окончания проверки устройств.')
            return
        selected = self.audio_input.currentData()
        if not selected or not selected.get('available', True):
            self._notify_action('audio', 'Выбранный выход недоступен. Подключите его или выберите другой.', error=True)
            return
        self.audio_test_thread = AudioTestThread(selected)
        self.audio_test_thread.finished.connect(self._audio_test_finished)
        self.audio_test.setEnabled(False)
        self.notifications.show_message('Воспроизводится короткий тестовый сигнал через выбранный выход…')
        self.audio_test_thread.start()
        self._sync_voice_previews()

    def _audio_test_finished(self):
        if self._closing:
            self._resume_close()
            return
        self._notify_action('audio', self.audio_test_thread.message, error=self.audio_test_thread.failed)
        self.audio_test.setEnabled(True)
        self._sync_voice_previews()

    def refresh_audio_outputs(self, outputs=None):
        selected=self.audio_input.currentData() or audio_output.selection(self.config)
        self.audio_input.blockSignals(True)
        try:
            self.audio_input.clear()
            self.audio_input.addItem(audio_output.SYSTEM_LABEL,dict(name=audio_output.SYSTEM_DEFAULT,hostapi=None))
            try:
                outputs=audio_output.choices() if outputs is None else outputs
                self.audio_note.setText('Смена аудиовыхода применяется при следующем запуске сессии.')
            except Exception:
                outputs=[]
                self.audio_note.setText('Не удалось получить список аудиовыходов. Подключите устройство и нажмите «Обновить список».')
            chosen=0 if selected['name']==audio_output.SYSTEM_DEFAULT else None
            for item in outputs:
                data=dict(name=item['name'],hostapi=item['hostapi'],available=item['available'])
                index=self.audio_input.count()
                self.audio_input.addItem(item['label'],data)
                if not item['available']:self.audio_input.model().item(index).setEnabled(False)
                if any(selected['name']==binding['name'] and
                       (not selected['hostapi'] or selected['hostapi']==binding['hostapi'])
                       for binding in item['bindings']):
                    # Name-only legacy configs keep their original resolver
                    # behavior until the user chooses another output.
                    self.audio_input.setItemData(index,dict(selected,available=item['available']))
                    chosen=index
            if chosen is None:
                chosen=self.audio_input.count()
                self.audio_input.addItem(selected['name']+' — недоступно',dict(selected,available=False))
                self.audio_note.setText('Выбранный выход недоступен. Подключите его и обновите список или выберите другой выход.')
            self.audio_input.setCurrentIndex(chosen)
        finally:self.audio_input.blockSignals(False)
        self._sync_settings_save()

    def _debug_tab(self):
        widget = QWidget()
        widget.setObjectName('scrollPage')
        layout = QVBoxLayout(widget)
        settings_layout(layout, (3, 8, 3, 8))

        summary = QWidget()
        content = settings_layout(QVBoxLayout(summary), (0, 0, 0, 0), spacing=6)
        layout.addWidget(summary)
        title = role(QLabel('Результаты озвучивания последней сессии'), 'section')
        title.setWordWrap(True)
        content.addWidget(title)
        self.diagnostics_context = role(QLabel(), 'body')
        self.diagnostics_context.setTextFormat(Qt.TextFormat.PlainText)
        self.diagnostics_context.setWordWrap(True)
        content.addWidget(self.diagnostics_context)
        self.diagnostics_empty = role(QLabel(), 'body')
        self.diagnostics_empty.setWordWrap(True)
        content.addWidget(self.diagnostics_empty)
        self.diagnostics_metrics = QWidget()
        self.diagnostics_metrics.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        metrics = settings_layout(QGridLayout(self.diagnostics_metrics), (0, 0, 0, 0), spacing=6)
        self.diagnostics_values = {}
        for i, (key, label) in enumerate((
                ('duration', 'Длительность'), ('accepted', 'Принято'), ('played', 'Воспроизведено'),
                ('skipped', 'Пропущено'), ('partial', 'Прозвучало частично'), ('errors', 'Ошибки озвучки'))):
            row, col = divmod(i, 3)
            card = role(QFrame(), 'card')
            card.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            card.setFixedHeight(56)
            card_layout = settings_layout(QVBoxLayout(card), (10, 5, 10, 5), spacing=1)
            value = self.diagnostics_values[key] = role(QLabel(), 'diagnosticMetric')
            value.setAccessibleName(label)
            caption = role(QLabel(label), 'body')
            caption.setWordWrap(True)
            card_layout.addWidget(caption)
            card_layout.addWidget(value)
            card_layout.addStretch()
            metrics.addWidget(card, row, col)
            metrics.setColumnStretch(col, 1)
        content.addWidget(self.diagnostics_metrics)
        self.diagnostics_warning = role(QLabel(), 'status', 'warning')
        self.diagnostics_warning.setWordWrap(True)
        content.addWidget(self.diagnostics_warning)
        self.export_diagnostics_button = settings_primary(QPushButton('Экспорт диагностики…'))
        self.export_diagnostics_button.clicked.connect(self.choose_diagnostics_export)
        content.addWidget(self.export_diagnostics_button, alignment=Qt.AlignmentFlag.AlignLeft)

        advanced = role(QFrame(), 'card')
        settings_surface(advanced)
        advanced_layout = settings_layout(QVBoxLayout(advanced), (8, 4, 8, 4))
        self.diagnostic_tools = details = QToolButton()
        details.setObjectName('diagnosticTools')
        details.setText('Расширенная диагностика')
        details.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        details.setArrowType(Qt.ArrowType.RightArrow)
        details.setCheckable(True)
        advanced_layout.addWidget(details, alignment=Qt.AlignmentFlag.AlignLeft)
        tools = QWidget()
        tools_layout = settings_layout(QVBoxLayout(tools), (0, 0, 0, 4), spacing=6)
        self.clear_visible_log = QPushButton('Очистить видимый журнал')
        self.clear_visible_log.setToolTip('Сохранённые файлы журнала остаются на диске.')
        self.clear_visible_log.clicked.connect(self.debug_log_clear)
        copy = QPushButton('Копировать журнал')
        copy.clicked.connect(self.debug_log_copy)
        folder = QPushButton('Папка журнала')
        folder.clicked.connect(self.open_log_folder)
        tools_layout.addWidget(CompactActionRow(copy, folder, self.clear_visible_log))
        self.debug_log = QPlainTextEdit()
        self.debug_log.setAccessibleName('Журнал диагностики')
        self.debug_log.setReadOnly(True)
        self.debug_log.setTabChangesFocus(True)
        self.debug_log.setMaximumBlockCount(1000)
        self.debug_log.setFixedHeight(160)
        tools_layout.addWidget(self.debug_log)
        self.open_video_button = QPushButton('Проверить видео из файла…')
        self.open_video_button.clicked.connect(self.open_video)
        tools_layout.addWidget(self.open_video_button, alignment=Qt.AlignmentFlag.AlignLeft)
        video_note = role(QLabel('Озвучивает реплики из сохранённого кеша без запросов к ElevenLabs.'), 'secondary')
        video_note.setWordWrap(True)
        tools_layout.addWidget(video_note)
        tools.hide()
        advanced_layout.addWidget(tools)
        layout.addWidget(advanced)
        details.toggled.connect(tools.setVisible)
        details.toggled.connect(lambda expanded: details.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow))
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setObjectName('diagnosticsScroll')
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        scrollbar = scroll.verticalScrollBar()
        scrollbar.rangeChanged.connect(lambda low, high: scrollbar.setEnabled(low < high))
        scrollbar.setEnabled(False)
        scroll.viewport().setObjectName('scrollViewport')
        scroll.setWidget(widget)
        self._show_diagnostics()
        return scroll

    def _diagnostics_tab_changed(self, index):
        if self.tabs.widget(index) is self.diagnostics_page:
            self._load_saved_diagnostics()

    def _load_saved_diagnostics(self):
        if not (self.session and self.session.isRunning()):
            try:
                self.diagnostics_folder = latest_session(WORK / 'runs')
            except OSError:
                self.diagnostics_folder = None
            folder = self.diagnostics_folder
            if not self.diagnostics.live or (folder is not None and folder.name != self.diagnostics.session_id):
                self.diagnostics = DiagnosticsView()
                if folder is not None:
                    summary = saved_summary(folder, 'session-summary.json')
                    scheduler = saved_summary(folder, 'scheduler.json')
                    self.diagnostics.session_id = folder.name
                    self.diagnostics.date = session_date(folder.name)
                    if summary.get('session_id') == folder.name:
                        self.diagnostics.game_name = saved_game_name(summary, self._diagnostic_game_profiles())
                    counts = summary.get('counts')
                    self.diagnostics.incomplete = not summary or bool(
                        isinstance(counts, dict) and counts.get('scheduler_summary') and not scheduler)
                    self.diagnostics.apply_diagnostic_summary(summary)
                    self.diagnostics.apply_scheduler_summary(scheduler)
        self._show_diagnostics()

    def _diagnostic_game_profiles(self):
        if self.game_profile.game_id != UNCONFIGURED:
            yield self.game_profile, self._active_game_name
        for index in range(self.game_input.count()):
            game_id = self.game_input.itemData(index)
            if game_id != self.game_profile.game_id:
                catalog = self.game_profile.root.parent / game_id / 'characters.json'
                yield GameProfile(game_id, catalog), self.game_input.itemText(index)

    def _show_diagnostics(self):
        view = self.diagnostics
        running = bool(self.session and self.session.isRunning())
        has_saved = self.diagnostics_folder is not None
        self.export_diagnostics_button.setEnabled(has_saved and not running)
        has_session = running or has_saved or view.live
        context = []
        if has_session:
            context.append(f'Игра: {view.game_name}' if view.game_name else 'Игра не определена')
            context.append(view.date or 'Дата неизвестна')
            if running:
                context.append('Сессия активна')
        self.diagnostics_context.setText(' · '.join(context))
        self.diagnostics_context.setVisible(has_session)

        duration = view.duration_s
        times = None if duration is None else f'{duration // 3600:02d}:{duration // 60 % 60:02d}:{duration % 60:02d}'
        values = dict(duration=times, accepted=view.accepted, played=view.played,
                      skipped=view.skipped, partial=view.partial, errors=view.errors)
        has_results = any(value is not None for value in values.values())
        self.diagnostics_empty.setText('Ожидаем результаты озвучивания' if running else
                                       'Нет данных о результатах озвучивания' if has_session else
                                       'Сессий ещё не было')
        self.diagnostics_empty.setVisible(not has_results)
        self.diagnostics_metrics.setVisible(has_results)
        for key, value in values.items():
            self.diagnostics_values[key].setText('—' if value is None else str(value))

        notes = []
        if view.has_errors:
            notes.append(view.last_issue or 'В журнале зафиксированы ошибки сессии.')
        if has_saved and self.incomplete_export_folder == self.diagnostics_folder:
            notes.append('Экспортированный ZIP содержит неполную историю.')
        elif view.incomplete:
            notes.append('История сессии неполная. В журнале могут отсутствовать события.')
        if view.unknown_split:
            notes.append('В сохранённой сводке пропуски и частичное воспроизведение не разделены.')
        self.diagnostics_warning.setText('\n'.join(notes))
        self.diagnostics_warning.setVisible(bool(notes))

    def debug_log_clear(self):
        self.debug_log.clear()

    def _theme_changed(self,index):
        if self.theme_input.currentData() == self.theme_name or not self.theme_notice.isHidden():
            return
        self.theme_notice.show()
        self.theme_notice.repaint()
        QTimer.singleShot(0, self, self._apply_selected_theme)

    def _apply_selected_theme(self):
        try:
            self._apply_theme_preference()
        finally:
            self.theme_notice.hide()

    def _apply_theme_preference(self):
        name=self.theme_input.currentData()
        if self._closing or name == self.theme_name:
            return
        try:save_theme(self.appearance,name)
        except OSError:
            self.theme_input.blockSignals(True)
            self.theme_input.setCurrentIndex(self.theme_input.findData(self.theme_name))
            self.theme_input.blockSignals(False)
            self._notify_action('theme', 'Не удалось сохранить тему оформления.', error=True)
            return
        self.theme_name=name
        apply_theme(QApplication.instance(),name)
        self._refresh_active_game_chip()
        if hasattr(self, 'first_game_icon'):
            self.first_game_icon.setPixmap(gamepad_icon(44, color='accent').pixmap(QSize(44, 44)))
        self._sync_start_icons()
        for card in self.findChildren(CharacterCard):card.refresh_theme()
        self.npc_pool_settings.refresh_theme()

    def choose_diagnostics_export(self):
        dialog = DiagnosticExportDialog(self)
        if dialog.exec():
            if dialog.private.isChecked():
                self.export_private_diagnostics()
            else:
                self.export_diagnostics()
        dialog.deleteLater()

    def export_diagnostics(self):
        if self.session and self.session.isRunning():
            self.notifications.show_message('Сначала остановите текущую сессию.');return
        from .diagnostic_export import export_session
        try:
            root=WORK/'runs'
            latest=latest_session(root)
            if latest is None:
                self.notifications.show_message('Нет сохранённых сессий.')
                return
            target,_=QFileDialog.getSaveFileName(self,'Экспортировать диагностику','ROKOVOX_diagnostics.zip','ZIP (*.zip)',options=QFileDialog.Option.DontConfirmOverwrite)
            if not target:return
            from pathlib import Path
            overwrite=False
            if Path(target).exists():
                overwrite=QMessageBox.question(self,'Диагностика','Заменить существующий ZIP?')==QMessageBox.StandardButton.Yes
                if not overwrite:return
            manifest=export_session(root,latest,target,overwrite=overwrite)
            self.incomplete_export_folder = None if manifest['complete_evidence'] else latest
            self._show_diagnostics()
            self._notify_action('export', 'ZIP сохранён. '+('Есть неполные данные, см. manifest.json.' if not manifest['complete_evidence'] else 'Сводка экспортирована.'))
        except Exception:
            self._notify_action('export', 'Не удалось сохранить ZIP. Проверьте файл назначения, доступ и свободное место.', error=True)

    def export_private_diagnostics(self):
        title = 'Полная локальная диагностика'
        if self.readiness is not None or (self.session and self.session.isRunning()):
            self.notifications.show_message('Сначала остановите текущую сессию.')
            return
        from .private_diagnostic_export import available_sessions, export_private_session
        from .elevenlabs_credentials import KEY, effective_key, load_env

        try:
            root = WORK / 'runs'
            sessions = {folder.name: folder for folder in available_sessions(root)}
            if not sessions:
                self.notifications.show_message('Нет сохранённых сессий с журналом.')
                return
            name, accepted = QInputDialog.getItem(self, title, 'Игровая сессия', list(sessions), 0, False)
            if not accepted:
                return
            if QMessageBox.question(
                    self, title, 'ZIP содержит приватные данные, включая распознанный текст и назначения '
                    'голосов. Храните его локально. Для передачи используйте безопасный экспорт. '
                    'Сохранить полный ZIP?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            target, _ = QFileDialog.getSaveFileName(
                self, title, f'ROKOVOX_local_diagnostics_{name}.zip', 'ZIP (*.zip)',
                options=QFileDialog.Option.DontConfirmOverwrite)
            if not target:
                return
            overwrite = Path(target).exists()
            if overwrite and QMessageBox.question(
                    self, title, 'Заменить существующий ZIP?',
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            secrets = (effective_key(CREDENTIALS), load_env(CREDENTIALS).get(KEY))
            manifest = export_private_session(root, sessions[name], target, secrets=secrets, overwrite=overwrite)
            message = 'Локальный ZIP сохранён.'
            if not manifest['complete_evidence']:
                message += ' В исходных журналах есть неполные данные. Подробности в manifest.json.'
            self._notify_action('export', message)
        except (OSError, ValueError, zipfile.BadZipFile):
            self._notify_action('export', 'Не удалось сохранить ZIP. Проверьте журнал, доступ и свободное место.', error=True)

    def debug_log_copy(self):
        QApplication.clipboard().setText(self.debug_log.toPlainText())

    def open_log_folder(self):
        folder = WORK / "runs"
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _set_empty_subtitle(self, empty: bool):
        if empty:
            if self._awaiting_elevenlabs:
                self.current_card.clear_cue('Подготовка озвучивания…')
            else:
                self.current_card.clear_cue()

    def _refresh_stop_access(self):
        running = bool(self.session and self.session.isRunning())
        policy = self.stop_outside_live.sizePolicy()
        if policy.retainSizeWhenHidden() != running:
            policy.setRetainSizeWhenHidden(running)
            self.stop_outside_live.setSizePolicy(policy)
        self.stop_outside_live.setVisible(running and self.tabs.currentIndex() != 0)
        self.stop_outside_live.setEnabled(self.start_button.isEnabled())

    def _refresh_active_game_chip(self):
        has_game = self.game_profile.game_id != UNCONFIGURED
        name = game_storage.title(self.game_profile) if has_game else 'Нет активной игры'
        self._active_game_name = name
        chip = self.active_game_chip
        chip.ensurePolished()
        metrics = chip.fontMetrics()
        caption = name if has_game else 'Выбрать игру'
        chip.setText(metrics.elidedText(caption, Qt.TextElideMode.ElideRight, 142))
        chip.setIcon(gamepad_icon(18))
        chip.setIconSize(QSize(18, 18))
        chip.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        chip.setAccessibleName(f'{caption}. Игровые профили')
        chip.setToolTip(f'{name}\nОткрыть игровые профили')

    def _open_game_settings(self):
        self.tabs.setCurrentWidget(self.settings_page)
        self._open_settings_section('game')

    def _refresh_header(self):
        running = bool(self.session and self.session.isRunning())
        missing = None if running else self._missing_devices()
        if self._closing:
            label, color = 'Завершение работы', 'muted'
        elif self.game_profile.game_id == UNCONFIGURED:
            label, color = 'Нет активной игры', 'muted'
        elif running and self.session.stop_flag.is_set():
            label, color = 'Остановка сессии', 'muted'
        elif self.tts_notices.blocking:
            label, color = 'Требуется действие', 'error'
        elif self.tts_notices.message:
            label, color = 'Временный сбой синтеза', 'warning'
        elif running and self._awaiting_elevenlabs:
            label, color = 'Подготовка ElevenLabs', 'warning'
        elif running:
            label, color = 'Сессия активна', 'success'
        elif missing:
            label, color = missing[0], 'error'
        elif self.capture_connected is None and self.probe is not None:
            label, color = 'Проверка устройств', 'warning'
        else:
            label, color = 'Ожидание запуска', 'muted'
        if running:
            if self.session.config['dry_run']:
                label += ' · Тестовый режим'
            elif offline_enabled(self.session.config):
                label += ' · Офлайн'
        label = '● ' + label
        tone(self.header_status, color)
        width = self.header_status.fontMetrics().horizontalAdvance(label) + 22
        self.header_status.setFixedWidth(min(180, max(122, width)))
        self.header_status.setFullText(label)
        self.header_status.setToolTip(self.tts_notices.message or (missing[1] if missing else label))
        self._refresh_stop_access()

    def _mode_changed(self, checked: bool):
        self.config["dry_run"] = checked
        if not (self.session and self.session.isRunning()):
            self.start_button.setText("ЗАПУСТИТЬ ТЕСТ" if checked else "ЗАПУСТИТЬ ОЗВУЧКУ")
        self._sync_offline_status()

    def _offline_active(self):
        return offline_enabled(self.config) or bool(
            self.session and self.session.isRunning() and offline_enabled(self.session.config))

    def _sync_offline_status(self):
        offline = self._offline_active()
        self._refresh_header()
        self.offline_stats.setVisible(bool(self.offline_stats.text()))
        dry = self.config['dry_run']
        running = bool(self.session and self.session.isRunning())
        if not running and self.capture_connected is not None:
            missing = self._missing_devices()
            self.notifications.set_issue('devices', missing[1] if missing else '')
        self._refresh_session_parameters()
        if self._session_parameters is None and not running and not self.tts_notices.blocking:
            self.ocr_status.setText('Ожидание кадров' if dry or offline else 'До запуска')
        caption = ('Тестовая сессия проходит без платных запросов к ElevenLabs' if dry else
                   'Озвучка только из кеша, без запросов к ElevenLabs' if offline else '')
        self.mode_caption.setText(caption)
        self.mode_caption.setVisible(bool(caption))
        self._sync_cache_warning()
        self.offline_check.setEnabled(not running and self.balance_worker is None and self.readiness is None)
        self.cloud_note.setVisible(offline)
        self.key_settings.setEnabled(not offline)
        if offline:
            self.key_settings.reveal.setChecked(False)
        for control in (self.proxy_input, self.credit_limit_input):
            control.setEnabled(not offline and not running and self.readiness is None)
        self.capture_refresh.setEnabled(not running and self.probe is None)
        self.balance_button.setEnabled(not offline and self.balance_worker is None)
        self.key_settings.check.setEnabled(not offline and self.balance_worker is None)
        if offline != self._provider_offline:
            self._provider_offline = offline
            self._reset_provider_balance()
        self._render_provider_status()
        self._sync_voice_previews()
        self._sync_settings_save()

    def _sync_cache_warning(self):
        offline = self._offline_active()
        self.cache_warning.setText('Кеш отключён. В офлайне реплики будут пропущены.' if offline else
                                   'Кеш отключён. Онлайн-синтез может увеличить расход кредитов.')
        self.cache_warning.setVisible(not self.cache_check.isChecked() and not self.config['dry_run'])

    def _offline_changed(self, checked):
        previous = bool(self.config.get('cache_only'))
        if (self.balance_worker is not None or self.readiness is not None or self.preview_thread is not None
                or self.session and self.session.isRunning()):
            blocked = True
        else:
            blocked = False
            config = dict(self.config, cache_only=checked)
            try:
                self._save_game_setting(config)
            except (OSError, ValueError):
                blocked = True
                self._notify_action('settings', 'Не удалось сохранить офлайн-режим.', error=True)
        if blocked:
            self.offline_check.blockSignals(True)
            self.offline_check.setChecked(previous)
            self.offline_check.blockSignals(False)
            return
        self.config = config
        self.offline_stats.clear()
        self._sync_offline_status()
        if not checked:
            self.refresh_devices()

    def _model_changed(self, index):
        previous = self.config['model']
        active = self.session and self.session.isRunning()
        config = dict(self.config, model=self.model_input.currentData())
        try:
            if active:
                raise ValueError('model_frozen')
            self._save_game_setting(config)
        except Exception:
            self.model_input.blockSignals(True)
            self.model_input.setCurrentIndex(self.model_input.findData(previous))
            self.model_input.blockSignals(False)
            if not active:
                self._notify_action('settings', 'Не удалось сохранить модель TTS.', error=True)
        else:
            self.config = config
            self.notifications.set_issue('connection', '')

    def _cache_changed(self, checked):
        previous = use_tts_cache(self.config)
        active = self.session and self.session.isRunning()
        try:
            if active:
                raise ValueError('cache_setting_frozen')
            config = dict(self.config, **{CACHE_ENABLED_KEY: checked})
            self._save_game_setting(config)
        except Exception:
            self.cache_check.blockSignals(True)
            self.cache_check.setChecked(previous)
            self.cache_check.blockSignals(False)
            if not active:
                self._notify_action('settings', 'Не удалось сохранить настройку кэша озвучки.', error=True)
        else:
            self.config = config
        self._sync_cache_warning()

    def _scope_changed(self,index):
        previous=self.config['character_scope_mode']
        config=dict(self.config)
        config['character_scope_mode']=self.scope_input.currentData()
        try:
            if self.session and self.session.isRunning():
                raise ValueError('scope_frozen')
            self._save_game_setting(config)
        except Exception:
            self.scope_input.blockSignals(True)
            self.scope_input.setCurrentIndex(self.scope_input.findData(previous))
            self.scope_input.blockSignals(False)
            if not (self.session and self.session.isRunning()):
                self._notify_action('settings', 'Не удалось сохранить режим озвучивания.', error=True)
        else:
            self.config=config
        self._scope_note_text()
        self._refresh_session_parameters()

    def _cache_scope_changed(self, index):
        previous = configured_cache_scope(self.config).value
        active = (self.session and self.session.isRunning()) or self.readiness is not None
        config = dict(self.config, **{CACHE_SCOPE_KEY: self.cache_scope_input.itemData(index)})
        if not active:
            try:
                self._save_game_setting(config)
            except (OSError, ValueError):
                self._notify_action('settings', 'Не удалось сохранить охват кэширования.', error=True)
            else:
                self.config = config
                return
        self.cache_scope_input.blockSignals(True)
        self.cache_scope_input.setCurrentIndex(self.cache_scope_input.findData(previous))
        self.cache_scope_input.blockSignals(False)

    def _scope_note_text(self):
        mode=self.scope_input.currentData()
        if mode=='leads_only':
            text=('Персонажи с отметкой «Главный герой».' if protagonist_ids(self.registry)
                  else 'Главные герои не назначены. Отметьте персонажа во вкладке «Основные».')
        elif mode=='named_characters':text='Персонажи из вкладки «Основные».'
        elif mode=='all_named_characters':text='Основные и подтверждённые именованные персонажи с назначенным голосом.'
        else:text='Именованные персонажи и NPC, которым можно назначить голос из пула.'
        self.scope_note.setText(text)
        self.scope_note.setVisible(True)

    def _lexicon_changed(self, index):
        previous = self.config["lexicon_mode"]
        if self.session and self.session.isRunning():
            self.lexicon_input.blockSignals(True)
            self.lexicon_input.setCurrentIndex(self.lexicon_input.findData(previous))
            self.lexicon_input.blockSignals(False)
            return
        config = dict(self.config)
        config["lexicon_mode"] = self.lexicon_input.currentData() or "original"
        try:
            self._save_game_setting(config)
        except Exception as exc:
            self.lexicon_input.blockSignals(True)
            self.lexicon_input.setCurrentIndex(self.lexicon_input.findData(previous))
            self.lexicon_input.blockSignals(False)
            self._notify_action('settings', str(exc), error=True)
            return
        self.config = config

    def _settings_fields(self):
        audio = self.audio_input.currentData() or {}
        return dict(capture=self.capture_input.currentData(), audio=(audio.get('name'), audio.get('hostapi')),
                    region=self.region_input.text(), debug=self.debug_check.isChecked(),
                    dry_run=self.dry_check.isChecked(), connection=self.connection_input.currentData(),
                    proxy=self.proxy_input.text(), limit=self.credit_limit_input.text(),
                    phrase=self.preview_phrase_input.text())

    def _save_game_setting(self, config):
        # Autosaving one control must leave the pending Test Mode edit in the form.
        save_config(dict(config, dry_run=self._saved_settings['dry_run']),
                    self.game_profile, update_shared=False)

    def _sync_settings_save(self):
        if not hasattr(self, '_saved_settings'):
            return
        running = bool(self.session and self.session.isRunning())
        fields_changed = self._settings_fields() != self._saved_settings
        self.save_settings_button.setEnabled(
            not running and self.readiness is None and (fields_changed or self.key_settings.has_pending_edit()))

    def _save_pending_settings(self, *, refresh_devices=True):
        if self._settings_fields() != self._saved_settings and not self.save_settings(refresh_devices=refresh_devices):
            return False
        return not self.key_settings.has_pending_edit() or self.key_settings.save_pending_edit()

    def _confirm_settings_before_game_change(self):
        settings_changed = self._settings_fields() != self._saved_settings
        key_changed = self.key_settings.has_pending_edit()
        if not settings_changed and not key_changed:
            return True
        dialog = QMessageBox(QMessageBox.Icon.Question, 'Несохранённые настройки',
                             'Сохранить изменения перед сменой игры?', parent=self)
        save = dialog.addButton('Сохранить', QMessageBox.ButtonRole.AcceptRole)
        discard = dialog.addButton('Не сохранять', QMessageBox.ButtonRole.DestructiveRole)
        cancel = dialog.addButton('Отмена', QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is discard:
            return True
        if dialog.clickedButton() is not save:
            return False
        return self._save_pending_settings(refresh_devices=False)

    def save_settings(self, *, refresh_devices=True, for_start=False):
        try:
            if self.session and self.session.isRunning():
                raise ValueError("Остановите текущую сессию перед изменением настроек")
            config = json.loads(json.dumps(self.config))
            config[LIMIT_KEY]=parse_limit(self.credit_limit_input.text())
            config[voice_preview.PHRASE_KEY]=voice_preview.validate_phrase(self.preview_phrase_input.text())
            config["capture_device"] = self.capture_input.currentData() or ''
            try:
                region = [int(part.strip()) for part in self.region_input.text().split(',')]
                validate_ocr_region(region)
            except ValueError:
                self._focus_setting(self.region_input)
                self.region_input.selectAll()
                message = ('Укажите четыре целых числа через запятую. Область должна помещаться в кадр 1920 × 1080 '
                           'и быть не меньше 100 × 30 пикселей.')
                self._notify_action('start' if for_start else 'settings',
                                    f'Озвучивание не запущено. {message}' if for_start else message, error=True)
                return False
            config["ocr_region"] = region
            selected=self.audio_input.currentData()
            try:
                if not selected or selected.get('available') is False:
                    raise audio_output.OutputSelectionError('audio_output_missing', selected['name'] if selected else '')
                audio_output.resolve(selected['name'], selected['hostapi'])
            except audio_output.OutputSelectionError:
                if not (for_start and self.dry_check.isChecked()):
                    raise
            else:
                config['audio_output_device'] = selected['name']
                if selected['hostapi']:
                    config['audio_output_hostapi'] = selected['hostapi']
                else:
                    config.pop('audio_output_hostapi', None)
            config["debug_mode"] = self.debug_check.isChecked()
            config["dry_run"] = self.dry_check.isChecked()
            config[CACHE_ENABLED_KEY] = self.cache_check.isChecked()
            config[CACHE_SCOPE_KEY] = self.cache_scope_input.currentData()
            config["lexicon_mode"] = (self.lexicon_input.currentData() or "original"
                                      if self.lexicon_input is not None else "original")
            config['model'] = self.model_input.currentData()
            config[MODE_KEY] = self.connection_input.currentData()
            config[PROXY_KEY] = socks_proxy(self.proxy_input.text()) or ''
            config['character_scope_mode']=self.scope_input.currentData() or self.config['character_scope_mode']
            cast_changed=save_editor(self.registry,self.voice_fields,self.backup_voice_fields,self.cast_initial)
            save_config(config, self.game_profile)
            self.config = config
            self._saved_settings = self._settings_fields()
            self._sync_settings_save()
            if cast_changed:
                tab=self.tabs.currentIndex();self._refresh_profile_cards();self.tabs.setCurrentIndex(tab)
            self._notify_action('settings', '' if for_start else 'Настройки сохранены')
            if refresh_devices:
                self.refresh_devices()
            return True
        except Exception as exc:
            if for_start:
                details = {'kind': 'start_settings_error', 'exception_type': type(exc).__name__}
                if isinstance(exc, audio_output.OutputSelectionError):
                    details['reason'] = exc.reason
                self.debug_log.appendPlainText(json_for_display(details))
                message = (str(exc) if isinstance(exc, audio_output.OutputSelectionError) else
                           'Не удалось сохранить параметры. Проверьте поля и доступ к файлу настроек.')
                self._notify_action('start', f'Озвучивание не запущено. {message}', error=True)
            else:
                self._notify_action('settings', str(exc), error=True)
            return False

    def refresh_devices(self):
        if self._closing or (self.audio_test_thread and self.audio_test_thread.isRunning()):
            return
        if self.probe is not None:
            return
        self.probe = ProbeThread(json.loads(json.dumps(self.config)))
        self.probe.result.connect(self._show_devices)
        self.probe.finished.connect(self._probe_finished)
        self.capture_refresh.setEnabled(False)
        self.capture_note.setText('Проверяем список устройств захвата…')
        self.probe.start()
        self._refresh_header()

    def _probe_finished(self):
        self.probe.deleteLater()
        self.probe = None
        self.capture_refresh.setEnabled(not (self.session and self.session.isRunning()))
        self._refresh_header()
        self._resume_close()

    def open_video(self):
        if self.session and self.session.isRunning():
            self.notifications.show_message("Сначала остановите текущую сессию.")
            return
        if self._start_blocked(dict(self.config, cache_only=True)):
            return
        path, _ = QFileDialog.getOpenFileName(self, "Видео с русскими субтитрами", str(ROOT), "Видео (*.mp4 *.mkv *.mov)")
        if path:
            snapshot=json.loads(json.dumps(self.config))
            snapshot.update(video_file=path,cache_only=True,ocr_fps=12,stabilize_s=.09)
            if self._begin_session(snapshot, isolated=True):
                self.capture_status.setFullText('Диагностическое видео')
                self.capture_detail.setText('Только кэш · без API')

    def choose_capture_source(self):
        if self.session and self.session.isRunning():
            self.notifications.show_message('Остановите озвучку перед выбором источника.')
            return
        self._focus_setting(self.capture_input)

    def _open_settings_section(self, key):
        self.settings_nav.setCurrentRow(self.settings_stack.indexOf(self.settings_sections[key]))

    def _focus_setting(self, control):
        self.tabs.setCurrentWidget(self.settings_page)
        for key, section in self.settings_sections.items():
            if section.isAncestorOf(control):
                self._open_settings_section(key)
                section.ensureWidgetVisible(control)
                break
        control.setFocus()

    def _refresh_capture_choices(self, devices):
        selected = self.capture_input.currentData()
        saved = self.config['capture_device']
        with QSignalBlocker(self.capture_input):
            self.capture_input.clear()
            for device in dict.fromkeys(devices):
                self.capture_input.addItem(device, device)
            for device in dict.fromkeys((saved, selected)):
                if device is not None and self.capture_input.findData(device) == -1:
                    self.capture_input.addItem(f'{device} — не найдено' if device else 'Источник не выбран', device)
                    self.capture_input.model().item(self.capture_input.count() - 1).setEnabled(False)
            self.capture_input.setCurrentIndex(self.capture_input.findData(selected if selected is not None else saved))
        self._show_capture_choice()
        self._sync_settings_save()

    def _show_capture_choice(self):
        choice = self.capture_input.model().item(self.capture_input.currentIndex())
        if choice is not None:
            self.capture_note.setText('Выбранный источник найден.' if choice.isEnabled() else
                                      'Выбранный источник не найден. Подключите его и обновите список.')

    def _show_devices(self, result: dict):
        config = self.probe.config if self.probe is not None else self.config
        device_keys = ('capture_device', 'video_file', 'audio_output_device', 'audio_output_hostapi')
        if (any(config.get(key) != self.config.get(key) for key in device_keys)
                or (self.session and self.session.isRunning())):
            return
        if result.get('error'):
            self.debug_log.appendPlainText(json_for_display({'kind': 'device_probe_error', 'reason': 'device_probe_failed'}))
            self.capture_connected = self._audio_available = None
            self.capture_detail.setText('Проверка не удалась')
            self.capture_note.setText('Не удалось проверить источники. Попробуйте обновить список.')
            self.audio_detail.setText('Проверка не удалась')
            tone(self.capture_detail, 'error')
            tone(self.audio_detail, 'error')
            self._notify_action('devices', 'Не удалось проверить устройства. Озвучивание не запущено. Повторите проверку в настройках.', error=True)
            return
        if result.get('capture_devices') is not None:
            self._refresh_capture_choices(result['capture_devices'])
        self._probed_capture = config['capture_device']
        self.capture_connected = bool(result["capture"])
        self._audio_available = bool(result["audio"])
        self.capture_status.setFullText(self.config["capture_device"])
        if self.config.get("video_file"):
            self.capture_status.setFullText("Видеофайл")
            self.capture_detail.setToolTip(self.config["video_file"])
        self.capture_detail.setText("● Подключено" if result["capture"] else "● Источник не найден")
        tone(self.capture_detail, "success" if result["capture"] else "error")
        self.audio_status.setFullText(result["audio"] or self.config["audio_output_device"])
        self.audio_detail.setText("● Готово" if result["audio"] else "● Выход не найден")
        tone(self.audio_detail, "success" if result["audio"] else "error")
        self._mode_changed(self.config["dry_run"])

    def _missing_devices(self):
        capture_missing = self.capture_connected is False
        audio_missing = self._audio_available is False and not self.config['dry_run']
        if capture_missing and audio_missing:
            return ('Нет захвата и звука', 'Озвучивание не запущено. Подключите источник захвата и аудиовыход либо выберите другие устройства. Затем повторите проверку устройств.')
        if capture_missing:
            return ('Нет захвата', 'Кадры не поступают. Подключите источник захвата или выберите другой в настройках, затем повторите проверку устройств.')
        if audio_missing:
            return ('Нет звука', 'Озвучивание недоступно. Подключите аудиовыход или выберите другой в настройках. Тест распознавания доступен без звука.')
        return None

    def retry_tts_connection(self):
        if self._offline_active():
            return
        from .tts_recovery import _GLOBAL
        if QMessageBox.question(self,'Подключение к ElevenLabs','Перепроверить соединение на следующей свежей реплике? Старые реплики не повторяются. При ошибке доступа или бюджета сначала исправьте настройки и запустите сессию заново.')!=QMessageBox.StandardButton.Yes:
            return
        ready=_GLOBAL.request_recheck()
        text = ('Повторное подключение начнётся на следующей реплике' if ready else
                'Требуется ручное действие: исправьте настройки, запустите сессию заново')
        self._notify_action('connection', text, error=not ready)

    def prepare_tts(self):
        if self._offline_active():
            return
        if self.preview_thread is not None:
            self.notifications.show_message('Сначала остановите предпрослушивание голоса.')
            return
        if self.readiness is not None:
            self.cancel_readiness()
            return
        if self.session and self.session.isRunning():
            return
        if self.cache_page.mutator is not None:
            return
        if self.config['model'] != TURBO_MODEL or self.config.get('cache_only'):
            self._notify_action('connection', 'Для проверки синтеза выберите Turbo и выключите офлайн-режим.', error=True)
            return
        if QMessageBox.question(self, 'Проверить синтез Turbo',
                'Проверка отправит до 5 реальных коротких запросов Turbo (до 45 символов суммарно). '
                'Они могут расходовать кредиты даже при включённом тестовом режиме. '
                'Если подключаетесь через Happ, включите его перед проверкой. Продолжить?') != QMessageBox.StandardButton.Yes:
            return
        if not self.save_settings():
            return
        self.readiness = ReadinessThread(self.config, self.registry)
        self.readiness.progress.connect(self.show_readiness_progress)
        self.readiness.result.connect(self.show_readiness_result)
        self.readiness.finished.connect(self.finish_readiness)
        self.notifications.show_message('Проверяем доступ и баланс ElevenLabs…')
        self._set_npc_editors_enabled(False)
        for widget in (self.start_button, self.model_input, self.credit_limit_input, self.open_video_button,
                       self.import_profile_action, self.connection_input, self.proxy_input,
                       self.cache_check, self.cache_scope_input):
            widget.setEnabled(False)
        self.readiness.start()
        self._sync_voice_previews()
        self._sync_offline_status()

    def show_readiness_progress(self, number):
        if self.readiness and not self.readiness.stop_flag.is_set():
            self.notifications.show_message(f'Проверяем Turbo… попытка {number}/{tts_readiness.MAX_ATTEMPTS}')

    def cancel_readiness(self):
        self.readiness.stop_flag.set()
        self.notifications.show_message('Отмена: ожидаем завершения текущего подключения…')

    def show_readiness_result(self, result):
        if result.get('reason') == 'cancelled':
            self.notifications.show_message('Проверка синтеза отменена.')
            return
        if result['ready']:
            status = 'Синтез проверен: получены два полных ответа подряд.'
        else:
            reason = tts_readiness.MESSAGES.get(result['reason'], 'Turbo не подтвердил получение аудио').rstrip('.')
            reason = reason[:1].upper() + reason[1:]
            status = f'Проверка синтеза не пройдена. Озвучивание не запущено. {reason}.'
        if result.get('diagnostic_write_failed'):
            status += ' Не удалось сохранить диагностику.'
        self._notify_action('connection', status, error=not result['ready'] or result.get('diagnostic_write_failed', False))

    def finish_readiness(self):
        self.readiness.deleteLater()
        self.readiness = None
        if self._closing:
            self._resume_close()
            return
        self._sync_voice_previews()
        self._set_npc_editors_enabled(True)
        for widget in (self.start_button, self.model_input, self.credit_limit_input,
                       self.open_video_button, self.import_profile_action,
                       self.connection_input, self.proxy_input, self.cache_check, self.cache_scope_input):
            widget.setEnabled(True)
        self._sync_offline_status()

    def toggle_session(self):
        if self._profile_exchange:
            return
        if self.session and self.session.isRunning():
            self.session.stop()
            self.start_button.setEnabled(False)
            self.ocr_status.setText('Остановка')
            if self.current_card.speaker.isHidden():
                self.current_card.clear_cue('Завершение сессии…')
            tone(self.ocr_detail, 'muted')
            self._refresh_header()
            return
        self.notifications.set_issue('devices', '')
        if self._start_blocked(self.config):
            return
        capture = self.capture_input.currentData() or ''
        if not self.config.get('video_file') and (not capture or
                (capture == self._probed_capture and self.capture_connected is False)):
            self._notify_action('start', 'Озвучивание не запущено. Источник захвата недоступен. Выберите источник в настройках и повторите проверку устройств.', error=True)
            return
        if self.scope_input.currentData() is None:
            self._notify_action('start', 'Озвучивание не запущено. Выберите охват озвучивания в настройках.', error=True)
            return
        if self.scope_input.currentData() == 'leads_only' and not protagonist_ids(self.registry):
            self._notify_action('start', 'Озвучивание не запущено. Главные герои не назначены. Отметьте персонажа во вкладке «Основные» или выберите другой режим.', error=True)
            return
        if not self.save_settings(for_start=True):
            return
        self._begin_session(self.config)

    def _start_blocked(self, config):
        if self._closing:
            return True
        if self.game_profile.game_id == UNCONFIGURED:
            message = 'Добавьте игровой профиль.'
        elif self.cache_page.mutator is not None:
            message = 'Выполняется операция с кешем. Дождитесь её завершения.'
        elif self.cache_page.transfer_pending:
            self._notify_action('start', 'Озвучивание не запущено. Операция с кешем не завершилась. Перезапустите ROKOVOX для восстановления кеша.', error=True)
            return True
        elif self.preview_thread is not None:
            message = 'Идёт предпрослушивание. Остановите его.'
        elif self.audio_test_thread and self.audio_test_thread.isRunning():
            message = 'Идёт проверка звука. Дождитесь окончания сигнала.'
        elif self.readiness is not None:
            message = 'Идёт проверка синтеза. Дождитесь завершения или отмените её.'
        elif offline_enabled(config) and self.balance_worker is not None:
            message = 'Идёт проверка баланса. Дождитесь её завершения.'
        else:
            return False
        self._notify_action('start', f'Озвучивание не запущено. {message}')
        return True

    def refresh_balance(self):
        if self._closing or self._offline_active() or self.balance_worker is not None:
            return
        self._show_balance(dict(balance_status='checking'))
        self.balance_button.setEnabled(False)
        self._balance_epoch = self._provider_epoch
        self.balance_worker = BalanceThread(self.config)
        self.balance_worker.result.connect(self._show_manual_balance)
        self.balance_worker.finished.connect(self._finish_balance_check)
        self.balance_worker.start()
        self._sync_offline_status()

    def _can_edit_key(self):
        return (not self._closing and self.balance_worker is None and self.readiness is None
                and self.preview_thread is None and not (self.session and self.session.isRunning()))

    def _key_changed(self):
        self._sync_settings_save()
        self._reset_provider_balance()
        self._render_provider_status()

    def _reset_provider_balance(self):
        self._provider_epoch += 1
        self._provider_balance = {'balance_status': 'not_checked'}

    def _check_key_connection(self):
        if self._closing or self._offline_active() or self.balance_worker is not None:
            return
        self.key_settings.show_check('checking')
        self._balance_epoch = self._provider_epoch
        self.balance_worker = BalanceThread(self.config, connection_only=True)
        self.balance_worker.result.connect(self._show_key_connection)
        self.balance_worker.finished.connect(self._finish_balance_check)
        self.balance_worker.start()
        self._sync_offline_status()

    def _current_provider_check(self):
        return (not self._closing and not self._offline_active() and self.balance_worker is not None
                and self.sender() is self.balance_worker and self._balance_epoch == self._provider_epoch)

    def _show_key_connection(self, result):
        if not self._current_provider_check():
            return
        status = result['connection_status']
        if status in ('missing', 'rejected', 'unavailable'):
            self._show_balance({'balance_status': 'unavailable'})
        self.key_settings.show_check(status)

    def _show_manual_balance(self, result):
        if not self._current_provider_check() or not self._show_balance(result):
            return
        if result['balance_status'] == 'verified':
            self._notify_action('balance', 'Баланс обновлён.')
        else:
            self._notify_action('balance', 'Не удалось проверить баланс. Проверьте подключение и ключ.', error=True)

    def _finish_balance_check(self):
        if self.balance_worker is None or self.sender() not in (None, self.balance_worker):
            return
        self.balance_worker.deleteLater()
        self.balance_worker = None
        self._balance_epoch = None
        self._sync_offline_status()
        self._resume_close()

    def _show_balance(self, item):
        status = item['balance_status']
        if (self._offline_active() or status == 'offline'
                or (status == 'verified' and not self.key_settings.has_key)):
            return False
        self._provider_balance = dict(item)
        self._render_provider_status()
        return True

    def _render_provider_status(self):
        item = self._provider_balance
        offline = self._offline_active()
        running = bool(self.session and self.session.isRunning())
        has_key = self.key_settings.has_key
        status = 'offline' if offline else item['balance_status']
        if status == 'verified' and not has_key:
            status = 'not_checked'
        plan = None
        if status == 'verified':
            checked_at = datetime.fromisoformat(item['balance_checked_at']).astimezone()
            text = f"Баланс: {item['remaining']}\nПроверен в {checked_at:%H:%M}"
            plan = {'free': 'Бесплатный', 'creator': 'Creator'}.get(item.get('plan'))
        elif status == 'offline':
            text = 'Проверка баланса отключена офлайн'
        elif status == 'not_checked':
            text = '● Баланс не проверен'
        else:
            text = '● Проверяем баланс…' if status == 'checking' else '● Баланс недоступен'
        if offline:
            title = 'Сохранённые WAV'
        elif running and self.session.config['dry_run']:
            title = 'Тестовый режим'
        elif not has_key:
            title = 'Не настроен'
        elif running and self._provider_model:
            title = self._provider_model
        else:
            title = plan or 'Тариф не определён'
        self.api_status.setText(title)
        self.quota_label.setText(text.replace('Проверен в ', 'Проверен '))
        self.quota_label.setToolTip(text)
        self.connection_balance.setText(text)
        for label in (self.quota_label, self.connection_balance):
            tone(label, {'verified': 'success', 'checking': 'warning', 'unavailable': 'error'}.get(status, 'muted'))

    def _begin_session(self, config, *, isolated=False):
        if self._start_blocked(config):
            return False
        self._reset_provider_balance()
        self._provider_model = None
        self._set_npc_editors_enabled(False)
        self.tts_notices = ActiveNotices()
        self.diagnostics = DiagnosticsView(live=True)
        self.incomplete_export_folder = None
        for key in ('session', 'start', 'devices', 'voices', 'unavailable_voice', 'recording'):
            self.notifications.set_issue(key, '')
        self.notifications.show_message('')
        self.offline_stats.clear()
        tag = self.active_cache_tag.currentData()
        self._session_parameters = self._live_parameter_values(config, tag)
        self.diagnostics.game_name = self._session_parameters['game']
        self._awaiting_elevenlabs = self._session_parameters['mode'] == 'ElevenLabs'
        self._set_empty_subtitle(True)
        self.session = SessionThread(config, isolated=isolated, game_profile=self.game_profile,
                                     **({'active_cache_tag': tag} if tag is not None else {}))
        self.session.item.connect(self._on_event)
        self.session.finished.connect(self._on_finished)
        self.start_button.setText("ОСТАНОВИТЬ")
        role(self.start_button, "danger")
        self._sync_start_icons()
        self.start_button.style().unpolish(self.start_button)
        self.start_button.style().polish(self.start_button)
        self.dry_check.setEnabled(False)
        self.active_cache_tag.setEnabled(False)
        if self.lexicon_input is not None:
            self.lexicon_input.setEnabled(False)
        self.model_input.setEnabled(False)
        self.connection_input.setEnabled(False)
        self.cache_check.setEnabled(False)
        self.cache_scope_input.setEnabled(False)
        self.proxy_input.setEnabled(False)
        self.credit_limit_input.setEnabled(False)
        self.scope_input.setEnabled(False)
        self.import_profile_action.setEnabled(False)
        self.ocr_status.setText('Подготовка ElevenLabs' if self._awaiting_elevenlabs else 'Ожидание кадров')
        tone(self.ocr_detail, 'warning')
        self.session.start()
        self.current_card.show()
        self._sync_offline_status()
        self._sync_voice_previews()
        self._refresh_header()
        self._show_diagnostics()
        return True

    def _notify_action(self, key, message, *, error=False):
        self.notifications.set_issue(key, message if error else '')
        if not error:
            self.notifications.show_message(message)

    def _show_active_notices(self, previous):
        self.notifications.set_issue('session', self.tts_notices.blocking)
        message = self.tts_notices.message
        if message != previous and not self.tts_notices.blocking:
            if message:
                self.notifications.show_message(message)
            elif previous:
                self.notifications.clear_message(previous)
        self._refresh_header()

    def _show_session_failure(self, reason):
        if reason == 'capture_first_frame_timeout':
            message = 'Первый кадр не получен. Проверьте, что источник отдаёт видео, и запустите сессию заново.'
        elif reason.startswith('capture_'):
            message = 'Потерян видеосигнал. Проверьте источник захвата и запустите сессию заново.'
        elif reason in {'startup/capture-device-check', 'startup/capture-init'}:
            message = 'Источник захвата недоступен. Подключите устройство, выберите его в настройках и повторите запуск.'
            self.capture_detail.setText('● Нет видеосигнала')
            tone(self.capture_detail, 'error')
        elif reason == 'ocr':
            message = 'Не удалось восстановить распознавание субтитров. Проверьте журнал диагностики и запустите сессию заново.'
        elif reason == 'startup/audio-init':
            message = 'Не удалось открыть аудиовыход. Подключите устройство или выберите другое в настройках и повторите запуск.'
            self.audio_detail.setText('● Выход недоступен')
            tone(self.audio_detail, 'error')
        elif reason == 'startup/env':
            message = 'Доступ к ElevenLabs не настроен. Проверьте ключ и подтверждение тарифа либо выберите офлайн-режим.'
        elif reason in CREDIT_MESSAGES:
            message = CREDIT_MESSAGES[reason] + ' Проверьте баланс и подключение, затем повторите запуск.'
        else:
            message = 'Не удалось выполнить сессию. Проверьте журнал диагностики и повторите запуск.'
        previous = self.tts_notices.message
        state = ('Озвучивание не запущено' if reason.startswith('startup/') or reason in CREDIT_MESSAGES
                 else 'Озвучивание остановлено')
        self.tts_notices.blocking = f'{state}. {message}'
        self._awaiting_elevenlabs = False
        self.ocr_status.setText('Сессия не запущена' if state == 'Озвучивание не запущено' else 'Сессия остановлена')
        if self.current_card.speaker.isHidden():
            self.current_card.clear_cue(self.ocr_status.text())
        tone(self.ocr_detail, 'muted')
        self._show_active_notices(previous)

    def _on_event(self, item: dict):
        kind = item["kind"]
        if self.diagnostics.on_event(item) and self.tabs.currentWidget() is self.diagnostics_page:
            self._show_diagnostics()
        if (self.config["debug_mode"] and kind != 'frame_health') or kind in ("cue", "audio", "error", "capture", "tts", "tts_model", "tts_model_effective", "tts_recovery", "voice_access", "tts_turbo", "npc_turbo", "quota", "cache", "cache_stats", "scheduler", "scheduler_summary", "scope_skip", "scope_summary", "finished", "diagnostic_summary"):
            self.debug_log.appendPlainText(json_for_display(item))
        if kind == "capture":
            stopping = self.session is not None and self.session.stop_flag.is_set()
            if item['status'] == 'running' and not stopping:
                # The existing capture-start event follows provider preflight, voice settings and scheduler startup.
                if self._awaiting_elevenlabs:
                    self.current_card.clear_cue()
                self._awaiting_elevenlabs = False
                self._refresh_header()
            if not stopping and not self._awaiting_elevenlabs and not self.tts_notices.blocking:
                self.ocr_status.setText('Ожидание кадров')
            config = self.session.config if item['status'] == 'running' and self.session is not None else self.config
            self.ocr_detail.setText(f'{config["ocr_fps"]} кадр/с')
            tone(self.ocr_detail, 'warning' if item['status'] == 'running' and not stopping else 'muted')
            if item['status'] == 'signal_lost':
                self.capture_detail.setText('● Нет видеосигнала')
                tone(self.capture_detail, 'error')
        elif kind == 'frame_health':
            if self.ocr_status.text() == 'Ожидание кадров':
                self.ocr_status.setText('Распознавание')
                tone(self.ocr_detail, 'success')
        elif kind == 'ocr_frame_error':
            if self.ocr_status.text() != 'Остановка':
                self.ocr_status.setText('Временный сбой')
                tone(self.ocr_detail, 'warning')
            if item.get('consecutive_ocr_errors') == 1:
                self.notifications.show_message('Не удалось распознать кадр. Сессия продолжается, следующие кадры будут обработаны автоматически. Вмешательство не требуется.')
        elif kind == 'ocr_recovery' and item.get('action') == 'recovered':
            if self.ocr_status.text() != 'Остановка':
                self.ocr_status.setText('Распознавание')
                tone(self.ocr_detail, 'success')
            self.notifications.show_message('Распознавание субтитров восстановлено. Сессия продолжается. Вмешательство не требуется.')
        elif kind == "cue":
            speaker=item['speaker']
            self.current_card.show_cue(card_name(self.registry,speaker,speaker),item['text'])
        elif kind=='voice_access':
            if item.get('profile_status')=='unavailable':
                self._notify_action('voices', 'Личный набор голосов недоступен. Сессия может озвучивать только доступные голоса. Проверьте профиль и назначения на вкладке «Персонажи».', error=True)
            elif item['missing'] or item['blocked']:
                self._notify_action('voices', 'Часть голосов не назначена или недоступна. Остальные реплики могут озвучиваться. Проверьте назначения на вкладке «Персонажи».', error=True)
        elif kind == 'audio_recording' and item.get('warning') == 'recording_export_error':
            self._notify_action('recording', 'Не удалось сохранить диагностическое аудио. Воспроизведение от записи не зависит. Проверьте свободное место и доступ к папке диагностики.', error=True)
        elif kind == 'offline_cache':
            self.offline_stats.setText(f"Из кеша: {item['hits']} · Нет записи: {item['misses']} · "
                                       f"Исключено настройками: {item['excluded']}")
            self.offline_stats.show()
        elif kind in ('tts_model_effective','tts_model') and self._current_provider_session():
            label='Turbo v4' if item['model']=='eleven_v4_turbo' else 'Flash v2.5'
            self._provider_model = label+(' · резерв' if item.get('fallback') is True else '')
            self._render_provider_status()
        elif kind in ('tts_turbo', 'npc_turbo'):
            self.tts_notices.transport_diagnostic(item)
        elif kind == 'tts_recovery':
            if item.get('reason') == 'previous_input_billing_uncertain':
                self.notifications.show_message('Повтор реплики пропущен: результат отправки неизвестен. Сессия продолжается. Вмешательство не требуется.')
            elif item.get('status') == 'voice_unavailable':
                self._notify_action('unavailable_voice', 'ElevenLabs отклонил голос. Остальные голоса могут озвучивать реплики. Проверьте доступ к этому голосу или смените назначение после остановки сессии.', error=True)
            elif item.get('state') == 'OPEN' and not self.tts_notices.message:
                self.notifications.show_message('Запросы синтеза временно приостановлены. Сессия продолжается. Подключение проверяется автоматически. Вмешательство не требуется.')
            previous = self.tts_notices.message
            if message := self.tts_notices.recovery(item):
                self.notifications.show_message(message)
            self._show_active_notices(previous)
        elif kind=='quota' and 'balance_status' in item and self._current_provider_session():
            if self._show_balance(item):
                # The session's current balance takes priority over an outstanding manual check.
                self._provider_epoch += 1
        elif kind == 'credit_admission' and item.get('status') == 'rejected':
            if message := CREDIT_MESSAGES.get(item.get('safe_error_code')):
                if item['safe_error_code'] in {'credit_input_reserved', 'tts_request_too_long'}:
                    self.notifications.show_message(f'{message} Сессия продолжается. Вмешательство не требуется.')
                else:
                    previous = self.tts_notices.message
                    self.tts_notices.blocking = f'{message} Захват продолжается. Проверьте лимиты и баланс, затем перезапустите сессию.'
                    self._show_active_notices(previous)
        elif kind == 'error' and 'number' in item:
            previous = self.tts_notices.message
            if message := self.tts_notices.error(item):
                self.notifications.show_message(message)
            self._show_active_notices(previous)
        elif kind == 'session_failed':
            self._show_session_failure(item['reason'])
        elif kind == 'finished':
            self.notifications.show_message(f"Сессия завершена. Реплик: {item['cues']}")

    def _current_provider_session(self):
        worker = self.sender()
        return (not self._closing and not self._offline_active()
                and (worker is None or worker is self.session and self._session_parameters is not None
                     and not self.session.config['dry_run']))

    def _on_finished(self):
        self.current_card.hide()
        self._session_parameters = None
        self._awaiting_elevenlabs = False
        self._provider_model = None
        if self._provider_balance['balance_status'] == 'checking' and self._balance_epoch != self._provider_epoch:
            self._reset_provider_balance()
        if self._closing:
            self._resume_close()
            return
        self._sync_voice_previews()
        self._refresh_cache_catalogue()
        self._set_npc_editors_enabled(True)
        self.start_button.setEnabled(True)
        self.start_button.setText("ЗАПУСТИТЬ ТЕСТ" if self.config["dry_run"]
                                  else "ЗАПУСТИТЬ ОЗВУЧКУ")
        role(self.start_button, "primary")
        self._sync_start_icons()
        self.start_button.style().unpolish(self.start_button)
        self.start_button.style().polish(self.start_button)
        self.dry_check.setEnabled(True)
        self.active_cache_tag.setEnabled(True)
        if self.lexicon_input is not None:
            self.lexicon_input.setEnabled(True)
        self.model_input.setEnabled(True)
        self.connection_input.setEnabled(True)
        self.cache_check.setEnabled(True)
        self.cache_scope_input.setEnabled(True)
        self.proxy_input.setEnabled(True)
        self.credit_limit_input.setEnabled(True)
        self.scope_input.setEnabled(True)
        self.import_profile_action.setEnabled(True)
        self.tts_notices.temporary.clear()
        self._sync_offline_status()
        self._refresh_speaker_review_count()
        tone(self.ocr_detail, 'muted')
        if self.tabs.currentWidget() is self.diagnostics_page:
            self._load_saved_diagnostics()
        self.refresh_devices()

    def _close_workers_pending(self):
        return (self.cache_page.worker is not None or self.cache_page.mutator is not None
                or self.preview_thread is not None or self.readiness is not None
                or self.probe is not None or self.balance_worker is not None
                or (self.audio_test_thread is not None and self.audio_test_thread.isRunning())
                or (self.session is not None and self.session.isRunning()))

    def _resume_close(self):
        if self._closing and not self._close_workers_pending():
            self.close()

    def closeEvent(self, event):
        if self._profile_exchange:
            event.ignore()
            return
        if not self._closing:
            self._closing = True
            self._initial_probe.stop()
            self.centralWidget().setEnabled(False)
            self.cache_page.finish_for_close()
            if self.preview_thread is not None:
                self.preview_thread.cancel.set()
                self.preview_picker = None
            if self.audio_test_thread is not None and self.audio_test_thread.isRunning():
                self.audio_test_thread.cancel.set()
            if self.readiness is not None:
                self.cancel_readiness()
            if self.session is not None and self.session.isRunning():
                self.session.stop('window_close', 'close_event')
        if self._close_workers_pending():
            self._refresh_header()
            event.ignore()
            return
        super().closeEvent(event)


def _run_gui(*, on_ready=None):
    app = QApplication(sys.argv)
    install_ui_language(app)
    apply_app_icon(app)
    app.setStyle("Fusion")
    try:
        window = MainWindow()
    except (CacheOperationError, ConfigReadError, ConfigWriteError) as exc:
        # Config recovery errors contain fixed messages, never file contents.
        QMessageBox.critical(None,'Настройки недоступны',str(exc))
        return 1
    app._rokovox_window = window
    window.show()
    if on_ready is not None:
        app.processEvents()
        on_ready()
    return app.exec()


def main():
    from .single_instance import launch
    return launch(_run_gui)


if __name__ == "__main__":
    raise SystemExit(main())
