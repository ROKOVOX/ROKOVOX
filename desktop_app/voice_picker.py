"""Shared local voice choice and controls for the existing preview controller."""
from PySide6.QtCore import QSignalBlocker, Signal, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog, QLineEdit,
                               QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from live_e2e.npc_voice_pool import NpcVoicePool
from .character_cards import preview_icon, voice_list_icon
from .character_management import card_name
from .notification_bar import NotificationBar
from .scroll_safe_combo import ScrollSafeComboBox
from .style import settings_layout, settings_surface
from .ui_language import add_labeled_row
from . import voice_names
from .voice_preview import PLAYING_STATUS


class VoicePicker(QWidget):
    changed = Signal()
    play_requested = Signal()

    def __init__(self, registry, voice_id='', parent=None, *, compact=False, inline_preview=False):
        super().__init__(parent)
        self.inline_preview = inline_preview
        self.path = registry.path.with_name(voice_names.FILENAME)
        self.pool = NpcVoicePool.load(registry.path.with_name('npc-voice-pools.json'))
        try:
            self.names = voice_names.load(self.path)
        except (OSError, ValueError):
            self.names = {}
        self.voices = {}
        for group, title in (('masculine', 'Мужской NPC'), ('feminine', 'Женский NPC')):
            for item in self.pool.approved(group):
                self.voices.setdefault(item['voice_id'], []).extend((item['voice_name'], title))
        for key, item in registry.characters.items():
            if item.get('voice_id'):
                self.voices.setdefault(item['voice_id'], []).extend(
                    filter(None, (card_name(registry, key), item.get('voice_name'))))
        for key in self.names:
            self.voices.setdefault(key, [])

        self.search = QLineEdit()
        self.search.setPlaceholderText('Поиск по имени, названию или Voice ID')
        self.search.setAccessibleName('Поиск голоса')
        self.choices = ScrollSafeComboBox()
        self.choices.setAccessibleName('Список голосов')
        self.choices.setMaxVisibleItems(12)
        self.choices.setMinimumContentsLength(12)
        self.primary = QLineEdit(voice_id)
        self.primary.setPlaceholderText('Собственный Voice ID')
        self.primary.setAccessibleName('Голос ElevenLabs (Voice ID)')
        self.play = QPushButton()
        self.play.setAutoDefault(False)
        self.play.setFixedSize(34, 34)
        self.play.setProperty('role', 'settingsIcon')
        self.play.setIcon(preview_icon(False))
        self.play.setAccessibleName('Прослушать голос')
        self.play.setToolTip('Прослушать голос')
        self.name_input = self.catalogue = None
        self.notifications = None if inline_preview else NotificationBar()
        if inline_preview:
            self.loading = QProgressBar(self.play)
            self.loading.setObjectName('voicePreviewLoading')
            self.loading.setRange(0, 0)
            self.loading.setTextVisible(False)
            self.loading.setFixedSize(18, 8)
            self.loading.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            indicator = QVBoxLayout(self.play)
            indicator.setContentsMargins(0, 0, 0, 0)
            indicator.addWidget(self.loading, alignment=Qt.AlignmentFlag.AlignCenter)
            self.loading.hide()
        self.preview_active = self.cancelling = False

        layout = settings_layout(QVBoxLayout(self), (0, 0, 0, 0), spacing=6)
        row = QHBoxLayout()
        row.addWidget(self.primary, 1)
        row.addWidget(self.play)
        if compact:
            self.browse = QPushButton()
            self.browse.setAutoDefault(False)
            self.browse.setFixedSize(34, 34)
            self.browse.setProperty('role', 'settingsIcon')
            self.browse.setIcon(voice_list_icon())
            self.browse.setAccessibleName('Выбрать известный голос')
            self.browse.setToolTip('Открыть список известных голосов')
            row.addWidget(self.browse)
            self._make_catalogue()
            self.browse.clicked.connect(self._choose_voice)
        else:
            self.rename = QPushButton('Название…')
            row.addWidget(self.rename)
            layout.addWidget(self.search)
            layout.addWidget(self.choices)
            self.choices.activated.connect(lambda _: self.set_voice(self.choices.currentData()))
            self.rename.clicked.connect(self._rename)
        layout.addLayout(row)
        if compact:
            form = settings_layout(QFormLayout(), (0, 0, 0, 0))
            self._draft_names = {}
            self.name_input = QLineEdit(self.names.get(self.voice(), ''))
            self.name_input.setMaxLength(80)
            self.name_input.setPlaceholderText('Необязательно')
            self.name_input.setToolTip('Название применяется к этому Voice ID во всех карточках текущей игры.')
            self.name_input.textChanged.connect(self._remember_name)
            add_labeled_row(form, 'Название голоса', self.name_input)
            layout.addLayout(form)
        if self.notifications is not None:
            layout.addWidget(self.notifications)
        self.search.textChanged.connect(self._filter)
        self.primary.textChanged.connect(self._selected)
        self.play.clicked.connect(self.play_requested)
        self._filter()
        self._buttons()
        if inline_preview:
            self._inline_button('idle')

    def voice(self):
        return self.primary.text().strip()

    def set_voice(self, voice_id):
        if voice_id is not None:
            self.primary.setText(voice_id)

    def reset_choice(self, voice_id):
        self._draft_names.clear()
        with QSignalBlocker(self.primary):
            self.set_voice(voice_id)
        self._selected()

    def _selected(self):
        if self.name_input is not None:
            voice_id = self.voice()
            with QSignalBlocker(self.name_input):
                self.name_input.setText(self._draft_names.get(voice_id, self.names.get(voice_id, '')))
        self._filter()
        self._buttons()
        self.changed.emit()

    def _filter(self):
        terms = self.search.text().casefold().split()
        self.choices.clear()
        self.choices.addItem('Выберите голос из списка', None)
        for voice_id, labels in self.voices.items():
            name = self.names.get(voice_id)
            sources = ' / '.join(dict.fromkeys(labels))
            if all(term in f'{name or ""} {sources} {voice_id}'.casefold() for term in terms):
                self.choices.addItem(f'{name or sources or voice_id} · {voice_id}', voice_id)
        self.choices.setCurrentIndex(max(0, self.choices.findData(self.voice())))

    def _buttons(self):
        valid = bool(voice_names.VOICE_ID.fullmatch(self.voice()))
        self.play.setEnabled(not self.cancelling and (valid or self.preview_active))
        if self.name_input is None:
            self.rename.setEnabled(valid)
        else:
            self.name_input.setEnabled(valid)

    def _make_catalogue(self):
        self.catalogue = QDialog(self)
        self.catalogue.setWindowTitle('Известные голоса')
        self.catalogue.setMinimumWidth(420)
        layout = QVBoxLayout(self.catalogue)
        settings_surface(self.catalogue, layout)
        self.choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        layout.addWidget(self.search)
        layout.addWidget(self.choices)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        select = buttons.addButton('Выбрать', QDialogButtonBox.ButtonRole.AcceptRole)
        select.setEnabled(False)
        self.choices.currentIndexChanged.connect(lambda: select.setEnabled(bool(self.choices.currentData())))
        buttons.accepted.connect(self.catalogue.accept)
        buttons.rejected.connect(self.catalogue.reject)
        layout.addWidget(buttons)

    def _choose_voice(self):
        self.search.clear()
        self._filter()
        self.search.setFocus()
        if self.catalogue.exec():
            self.set_voice(self.choices.currentData())

    def _remember_name(self, text):
        self._draft_names[self.voice()] = text

    def pending_voice_name(self):
        voice_id = self.voice()
        if self.name_input is not None and voice_names.VOICE_ID.fullmatch(voice_id):
            name = self.name_input.text().strip()
            previous = self.names.get(voice_id, '')
            if name != previous:
                return previous, name
        return None

    def set_status(self, message, *, error=False):
        if self.inline_preview:
            if error:
                self._show_warning(message)
            elif message == PLAYING_STATUS and self.preview_active and not self.cancelling:
                self._inline_button('playing')
            return
        self.notifications.set_issue('preview', message if error else '')
        if not error:
            self.notifications.show_message(message)

    def preview_state(self, active, cancelling=False):
        self.preview_active, self.cancelling = active, cancelling
        if self.inline_preview:
            self._inline_button('stopping' if cancelling else 'preparing' if active else 'idle')
            self._buttons()
            return
        self.play.setIcon(preview_icon(active))
        accessible = 'Остановить прослушивание' if active else 'Прослушать голос'
        self.play.setAccessibleName(accessible)
        self.play.setToolTip(accessible)
        self._buttons()

    def _inline_button(self, state):
        loading = state in {'preparing', 'stopping'}
        playing = state == 'playing'
        self.play.setProperty('previewState', state)
        self.play.style().unpolish(self.play)
        self.play.style().polish(self.play)
        self.loading.setVisible(loading)
        self.play.setIcon(QIcon() if loading else preview_icon(playing, color='success_text' if playing else 'text'))
        accessible = {'idle': 'Прослушать голос', 'preparing': 'Подготовка примера. Нажмите для отмены',
                      'playing': 'Остановить прослушивание', 'stopping': 'Остановка предпрослушивания'}[state]
        self.play.setAccessibleName(accessible)
        self.play.setToolTip(accessible)

    def _show_warning(self, message):
        QMessageBox.warning(self, 'Предпрослушивание голоса', message)

    def _rename(self):
        voice_id = self.voice()
        name, ok = QInputDialog.getText(self, 'Название голоса', 'Название для этого Voice ID',
                                        text=self.names.get(voice_id, ''))
        if not ok:
            return
        try:
            self.names = voice_names.rename(self.path, voice_id, name)
        except (OSError, ValueError):
            message = 'Не удалось сохранить название. Введите до 80 символов.'
            if self.inline_preview:
                self._show_warning(message)
            else:
                self.notifications.set_issue('name', message)
            return
        self.voices.setdefault(voice_id, [])
        self._filter()
