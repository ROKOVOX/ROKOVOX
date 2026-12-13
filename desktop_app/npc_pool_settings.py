"""Local editor for the existing, ordered NPC voice-pool file."""

from copy import deepcopy
from pathlib import Path
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QBoxLayout, QCheckBox, QFrame, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSizePolicy, QStyledItemDelegate,
    QToolButton, QVBoxLayout, QWidget,
)

from live_e2e.npc_voice_pool import NpcVoicePool
from live_e2e.prosody import TURBO_MODEL

from . import config_storage
from .character_cards import ElidedLabel, preview_icon
from .style import settings_card_heading, settings_layout, settings_primary, settings_surface


PROFILE_LABELS = {'masculine': 'Мужские голоса', 'feminine': 'Женские голоса'}
STATUS_LABELS = {'candidate': 'кандидат', 'disabled': 'отключён'}


class _PreviewRowDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.text = ''  # The row widget renders the text over the selection.


class NpcPoolSettings(QFrame):
    preview_requested = Signal(str)

    def __init__(self, path, parent=None, *, notify=None):
        super().__init__(parent)
        self.notify = notify
        self.path = Path(path)
        layout = QVBoxLayout(self)
        settings_surface(self)
        settings_card_heading(self, layout, 'Голоса безымянных NPC')

        self.enabled_input = QCheckBox('Озвучивать NPC голосами из пулов')
        layout.addWidget(self.enabled_input)
        hint = QLabel('При отключении реплики, которым нужен голос из пула, пропускаются. '
                      'Назначенные голоса персонажей продолжают работать.')
        hint.setWordWrap(True)
        hint.setProperty('role', 'secondary')
        layout.addWidget(hint)
        pools = QWidget()
        pools.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pool_layout = settings_layout(QVBoxLayout(pools), (0, 0, 0, 0))
        layout.addWidget(pools)
        self.pool_groups = []
        self.lists = {}
        self.preview_buttons = {profile: [] for profile in PROFILE_LABELS}
        self.edit_buttons = {profile: [] for profile in PROFILE_LABELS}
        self.preview_available = True
        self.active_preview = None
        self.preview_cancelling = False
        self.preview_local_only = False
        for profile, title in PROFILE_LABELS.items():
            group = QGroupBox(title)
            column_layout = settings_layout(QVBoxLayout(group), (8, 6, 8, 8), spacing=6)
            voices = QListWidget()
            voices.setItemDelegate(_PreviewRowDelegate(voices))
            voices.setAccessibleName(title)
            voices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            voices.setFixedHeight(152)
            self.lists[profile] = voices
            column_layout.addWidget(voices)
            actions = QHBoxLayout()
            actions.setSpacing(5)
            for caption, handler in (
                ('Добавить', self._add), ('Изменить', self._edit), ('Удалить', self._remove),
            ):
                button = QPushButton(caption)
                button.setAccessibleName(f'{title}. {caption}')
                button.clicked.connect(lambda _, p=profile, h=handler: h(p))
                actions.addWidget(button, 1)
                self.edit_buttons[profile].append(button)
            for caption, icon, step in (('Выше', '↑', -1), ('Ниже', '↓', 1)):
                button = QPushButton(icon)
                button.setAccessibleName(f'{title}. {caption}')
                button.setToolTip(f'Переместить голос {caption.lower()}')
                button.setFixedWidth(34)
                button.clicked.connect(lambda _, p=profile, s=step: self._move(p, s))
                actions.addWidget(button)
                self.edit_buttons[profile].append(button)
            column_layout.addLayout(actions)
            voices.currentRowChanged.connect(lambda _, p=profile: self._sync_edit_buttons(p))
            self._sync_edit_buttons(profile)
            voices.itemDoubleClicked.connect(lambda _, p=profile: self._edit(p))
            self.pool_layout.addWidget(group, 1)
            self.pool_groups.append(group)

        order_help = QLabel('Порядок голосов влияет на то, какой голос получит NPC в следующей сессии.')
        order_help.setWordWrap(True)
        order_help.setProperty('role', 'secondary')
        layout.addWidget(order_help)
        self.save_button = settings_primary(QPushButton('Сохранить пулы NPC'))
        self.save_button.clicked.connect(self._save)
        self.message = QLabel('Сохранённые изменения применяются со следующего запуска озвучивания.')
        self.message.setWordWrap(True)
        self.message.setProperty('role', 'secondary')
        footer = QHBoxLayout()
        footer.addWidget(self.message, 1)
        footer.addWidget(self.save_button)
        layout.addLayout(footer)

        try:
            self.saved = self._read()
        except config_storage.ConfigReadError:
            self.message.setText('Не удалось прочитать файл пулов NPC. Существующий файл сохранён.')
            for group in self.findChildren(QGroupBox):
                group.setEnabled(False)
            self.enabled_input.setEnabled(False)
            self.save_button.setEnabled(False)
            return
        self.draft = deepcopy(self.saved)
        self.enabled_input.setChecked(self.draft['enabled'])
        for profile in PROFILE_LABELS:
            self._refresh(profile)
        self.enabled_input.toggled.connect(self._changed)
        self.save_button.setEnabled(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = 2 * max(group.minimumSizeHint().width() for group in self.pool_groups) + 40
        direction = QBoxLayout.Direction.LeftToRight if self.width() >= width else QBoxLayout.Direction.TopToBottom
        self.pool_layout.setDirection(direction)

    def _read(self):
        try:
            return config_storage.read(self.path, NpcVoicePool)
        except config_storage.ConfigReadError as exc:
            if exc.reason != 'missing' or exc.backup_status != 'missing':
                raise
            return dict(schema_version=1, model=TURBO_MODEL, enabled=False,
                        profiles={profile: [] for profile in PROFILE_LABELS})

    def _rows(self, profile):
        return self.draft['profiles'][profile]

    def _refresh(self, profile, selected=-1):
        voices = self.lists[profile]
        voices.clear()
        self.preview_buttons[profile].clear()
        for entry in self._rows(profile):
            suffix = STATUS_LABELS.get(entry['status'])
            voice_id = entry['voice_id']
            text = voice_id + (f' · {suffix}' if suffix else '')
            item = QListWidgetItem(text, voices)
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(6, 1, 4, 1)
            label = ElidedLabel()
            label.setFullText(text)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label, 1)
            button = QToolButton()
            button.setFixedSize(28, 28)
            button.setProperty('role', 'voiceEdit')
            button.clicked.connect(lambda _, voice=voice_id: self.preview_requested.emit(voice))
            layout.addWidget(button)
            item.setSizeHint(row.sizeHint())
            voices.setItemWidget(item, row)
            self.preview_buttons[profile].append((voice_id, button))
        voices.setCurrentRow(selected)
        self.set_preview_state(self.preview_available, self.active_preview, self.preview_cancelling,
                               local_only=self.preview_local_only)

    def set_preview_state(self, available, active_voice=None, cancelling=False, *, local_only=False):
        self.preview_available, self.active_preview, self.preview_cancelling = available, active_voice, cancelling
        self.preview_local_only = local_only
        for profile, rows in self.preview_buttons.items():
            for index, (voice_id, button) in enumerate(rows, 1):
                active = bool(voice_id and voice_id == active_voice)
                action = 'Остановить прослушивание' if active else 'Прослушать голос NPC'
                button.setAccessibleName(f'{action}: {PROFILE_LABELS[profile]}, {index}')
                button.setToolTip(f'{action}. Доступны только сохранённые примеры.' if local_only and not active else action)
                button.setIcon(preview_icon(active))
                button.setEnabled(bool(voice_id and (available or (active and not cancelling))))
            self._sync_edit_buttons(profile)

    def _sync_edit_buttons(self, profile):
        row = self.lists[profile].currentRow()
        availability = (True, row >= 0, row >= 0, row > 0, 0 <= row < self.lists[profile].count()-1)
        for button, enabled in zip(self.edit_buttons[profile], availability):
            button.setEnabled(enabled and self.active_preview is None)

    def refresh_theme(self):
        for rows in self.preview_buttons.values():
            for voice_id, button in rows:
                button.setIcon(preview_icon(bool(voice_id and voice_id == self.active_preview)))

    def _ask_id(self, initial=''):
        value, accepted = QInputDialog.getText(self, 'Голос NPC', 'Voice ID ElevenLabs', text=initial)
        if not accepted:
            return None
        value = value.strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
            QMessageBox.warning(self, 'Голоса NPC', 'Введите Voice ID из букв, цифр, дефиса или подчёркивания.')
            return None
        if value != initial and any(value == item['voice_id'] for group in self.draft['profiles'].values()
                                    for item in group):
            QMessageBox.warning(self, 'Голоса NPC', 'Этот Voice ID уже есть в одном из пулов NPC.')
            return None
        return value

    def _add(self, profile):
        if self.active_preview is not None:
            return
        voice_id = self._ask_id()
        if voice_id is None:
            return
        first = not any(item['status'] == 'approved' for group in self.draft['profiles'].values()
                        for item in group)
        settings = {} if self.draft['model'] == TURBO_MODEL else dict(
            speed=1.0, stability=.5, similarity_boost=.75, style=0.0, use_speaker_boost=True)
        self._rows(profile).append(dict(voice_id=voice_id, voice_name=voice_id, status='approved', settings=settings))
        if first:
            self.enabled_input.setChecked(True)
        self._refresh(profile, len(self._rows(profile))-1)
        self._changed()

    def _edit(self, profile):
        if self.active_preview is not None:
            return
        row = self.lists[profile].currentRow()
        if row < 0:
            return
        entry = self._rows(profile)[row]
        previous = entry['voice_id']
        voice_id = self._ask_id(previous)
        if voice_id is None or voice_id == previous:
            return
        entry['voice_id'] = voice_id
        if entry['voice_name'] == previous:
            entry['voice_name'] = voice_id
        self._refresh(profile, row)
        self._changed()

    def _remove(self, profile):
        if self.active_preview is not None:
            return
        row = self.lists[profile].currentRow()
        if row < 0:
            return
        rows = self._rows(profile)
        rows.pop(row)
        self._refresh(profile, min(row, len(rows)-1))
        self._changed()

    def _move(self, profile, step):
        if self.active_preview is not None:
            return
        row = self.lists[profile].currentRow()
        rows = self._rows(profile)
        target = row+step
        if row >= 0 and 0 <= target < len(rows):
            rows[row], rows[target] = rows[target], rows[row]
            self._refresh(profile, target)
            self._changed()

    def _changed(self):
        self.draft['enabled'] = self.enabled_input.isChecked()
        dirty = self.draft != self.saved
        self.save_button.setEnabled(dirty)
        self.message.setText('Есть несохранённые изменения.' if dirty else
                             'Сохранённые изменения применяются со следующего запуска озвучивания.')

    def _save(self):
        try:
            if self._read() != self.saved:
                self._save_notice('Пулы изменились на диске. Перезапустите приложение перед редактированием.', error=True)
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            config_storage.save(self.path, self.draft, NpcVoicePool)
        except (OSError, ValueError):
            self._save_notice('Не удалось сохранить пулы NPC. Проверьте файл и доступ к папке.', error=True)
            return
        self.saved = deepcopy(self.draft)
        self._changed()
        self._save_notice('Пулы NPC сохранены.')

    def _save_notice(self, message, *, error=False):
        if self.notify is not None:
            self.notify('npc_pools', message, error=error)
        else:
            self.message.setText(message)
