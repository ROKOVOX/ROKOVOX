"""Stopped-session review of private subtitle labels."""
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from live_e2e.speaker_aliases import NPC_TARGETS
from live_e2e.speaker_review import FILENAME, conflicting_name, decide, load
from . import voice_names
from .character_management import CharacterEdit, GROUPS, card_name, load_cast
from .character_display import character_card_visible
from .scroll_safe_combo import ScrollSafeComboBox
from .voice_picker import VoicePicker
from .ui_language import add_labeled_row
from .style import settings_layout, settings_primary, settings_surface


ACTIONS = (
    ('Создать нового персонажа', 'named'),
    ('Связать с существующим персонажем', 'linked'),
    ('Классифицировать как безымянного NPC', 'npc'),
    ('Отметить ошибку OCR', 'ocr_error'),
    ('Отложить решение', 'deferred'),
    ('Отменить классификацию', 'pending'),
)
STATUSES = {'pending': 'На проверке', 'verify': 'Проверить кадр', 'named': 'Именованный',
            'linked': 'Привязана к персонажу', 'unlinked': 'Привязка снята',
            'npc_masculine': 'Мужской NPC', 'npc_feminine': 'Женский NPC',
            'ocr_error': 'Ошибка OCR', 'deferred': 'Отложен'}
STATUS_FILTERS = (
    ('На проверке', 'review'),
    ('Отложенные', 'deferred'),
    ('Именованные', 'named'),
    ('Безымянные NPC', 'npc'),
    ('Ошибки OCR', 'ocr_error'),
    ('Все записи', 'all'),
)
HISTORY_FILTERS = {
    'deferred': {'deferred'},
    'named': {'named', 'linked'},
    'npc': NPC_TARGETS,
    'ocr_error': {'ocr_error'},
}


def _row_order(key, row):
    return row['label'].casefold(), key


def awaiting_review(registry, row):
    status = row['status']
    eligible = status == 'verify' or (status == 'pending' and row['count'] >= 2)
    return (eligible and registry._exact_character(row['label']) is None
            and registry.language.alias_key(row['label']) not in registry.npc_overrides
            and registry.npc_target(row['label']) is None)


class SpeakerReviewDialog(QDialog):
    def __init__(self, registry, parent):
        super().__init__(parent)
        self.registry = registry
        self.path = registry.path.with_name(FILENAME)
        self.rows = load(self.path, language=self.registry.language)
        self.changed = False
        self.selected = None
        self.manual = False
        self.loading = False
        self.initial = None
        self.setWindowTitle('Новые персонажи')
        self.setMinimumSize(720, 440)
        self.resize(820, 515)
        layout = QVBoxLayout(self)
        settings_surface(self, layout)
        self.status_filter = ScrollSafeComboBox()
        for caption, status in STATUS_FILTERS:
            self.status_filter.addItem(caption, status)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Поиск по имени')
        self.search.setAccessibleName('Поиск по имени')
        self.pending_count = QLabel()
        self.pending_count.setProperty('role', 'body')
        self.candidates = QListWidget()
        self.candidates.setAccessibleName('Обнаруженные персонажи')
        self.candidates.setUniformItemSizes(True)
        self.candidates.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setProperty('role', 'body')
        self.manual_button = QPushButton('Ввести игровую метку…')
        self.manual_button.setAutoDefault(False)

        self.label = QLineEdit()
        self.label.setMaxLength(80)
        self.label.setPlaceholderText('Как в игровых субтитрах')
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setProperty('role', 'body')
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.setProperty('role', 'status')
        self.warning.setProperty('tone', 'warning')
        self.warning.setText('Метка совпадает с известным именем или отличается от него лишь немного. '
                             'Проверьте субтитр. Если это тот же персонаж, свяжите метку с его карточкой. '
                             'При ошибке OCR отметьте её, а при сомнении отложите решение.')
        self.action = ScrollSafeComboBox()
        self.action.addItem('Выберите действие', '')
        for caption, status in ACTIONS:
            self.action.addItem(caption, status)
        self.voice = VoicePicker(registry, compact=True)
        parent._connect_voice_picker(self, self.voice)
        self.target = ScrollSafeComboBox()
        self._refresh_targets()
        self.group = ScrollSafeComboBox()
        for caption, value in GROUPS:
            self.group.addItem(caption, value)
        self.protagonist = QCheckBox('Главный герой (протагонист)')
        self.npc_group = ScrollSafeComboBox()
        self.npc_group.addItem('Выберите группу', '')
        self.npc_group.addItem('Мужской пул', 'npc_masculine')
        self.npc_group.addItem('Женский пул', 'npc_feminine')
        self.apply = settings_primary(QPushButton('Сохранить решение'))
        self.apply.setAutoDefault(False)
        self.close_button = QPushButton('Закрыть')
        self.close_button.setAutoDefault(False)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setFixedHeight(40)
        self._layout(layout)
        self.status_filter.currentIndexChanged.connect(self._list)
        self.search.textChanged.connect(self._list)
        self.candidates.currentItemChanged.connect(self._select)
        self.manual_button.clicked.connect(self._manual_entry)
        self.label.textChanged.connect(self._update_form)
        self.action.currentIndexChanged.connect(self._action_changed)
        self.group.currentIndexChanged.connect(self._update_form)
        self.target.currentIndexChanged.connect(self._update_form)
        self.npc_group.currentIndexChanged.connect(self._update_form)
        self.voice.changed.connect(self._update_form)
        self.apply.clicked.connect(self._apply)
        self.close_button.clicked.connect(self.reject)
        self._list()

    def _layout(self, layout):
        body = QHBoxLayout()
        layout.addLayout(body, 1)
        sidebar = QWidget()
        sidebar.setFixedWidth(244)
        left = settings_layout(QVBoxLayout(sidebar), (0, 0, 0, 0))
        heading = QLabel('Обнаруженные метки')
        heading.setProperty('role', 'section')
        left.addWidget(heading)
        left.addWidget(self.pending_count)
        self.status_filter.setAccessibleName('Фильтр по статусу')
        left.addWidget(self.status_filter)
        left.addWidget(self.search)
        left.addWidget(self.candidates, 1)
        left.addWidget(self.empty, 1)
        left.addWidget(self.manual_button)
        body.addWidget(sidebar)

        panel = QFrame()
        panel.setProperty('role', 'card')
        right = settings_layout(QVBoxLayout(panel))
        heading = QLabel('Решение по метке')
        heading.setProperty('role', 'section')
        right.addWidget(heading)
        right.addWidget(self.details)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.viewport().setObjectName('reviewFormViewport')
        scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        fields = QWidget()
        fields.setObjectName('reviewFormFields')
        self.form = settings_layout(QFormLayout(fields), (0, 0, 4, 0))
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        add_labeled_row(self.form, 'Игровая метка', self.label)
        add_labeled_row(self.form, 'Действие', self.action)
        self.form.addRow(self.warning)
        add_labeled_row(self.form, 'Группа карточки', self.group)
        self.form.addRow(self.protagonist)
        voice_caption = QLabel('Голос ElevenLabs (Voice ID)')
        voice_caption.setBuddy(self.voice.primary)
        self.voice_fields = QWidget()
        voice_layout = settings_layout(QVBoxLayout(self.voice_fields), (0, 0, 0, 0), spacing=6)
        voice_layout.addWidget(voice_caption)
        voice_layout.addWidget(self.voice)
        self.form.addRow(self.voice_fields)
        add_labeled_row(self.form, 'Персонаж', self.target)
        add_labeled_row(self.form, 'Группа голосов', self.npc_group)
        scroll.setWidget(fields)
        right.addWidget(scroll, 1)
        body.addWidget(panel, 1)

        footer = QHBoxLayout()
        footer.addWidget(self.message, 1)
        footer.addWidget(self.close_button)
        footer.addWidget(self.apply)
        layout.addLayout(footer)

    def _refresh_targets(self):
        registry = self.registry
        with QSignalBlocker(self.target):
            self.target.clear()
            self.target.addItem('Выберите карточку', '')
            for key in sorted(registry.characters, key=lambda k: card_name(registry, k).casefold()):
                if character_card_visible(registry, key) and key not in self.parent().hidden_cards:
                    self.target.addItem(card_name(registry, key), key)

    def _action_changed(self):
        if self.loading:
            return
        if self.action.currentData() != 'named':
            self.parent()._cancel_picker_preview(self.voice)
        self.message.clear()
        self._update_form()

    def _draft(self):
        return (self.label.text(), self.action.currentData(), self.voice.voice(), self.voice.pending_voice_name(),
                self.group.currentData(), self.protagonist.isChecked(), self.target.currentData(),
                self.npc_group.currentData())

    def _has_draft(self):
        return self.initial is not None and self._draft() != self.initial

    def _confirm_discard(self):
        if not self._has_draft():
            return True
        return QMessageBox.question(
            self, 'Несохранённое решение', 'Отменить несохранённые изменения?',
            QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Discard

    def reject(self):
        if self._confirm_discard():
            super().reject()

    def _list(self, *, after=None):
        mode = self.status_filter.currentData()
        query = self.search.text().strip().casefold()
        ordered = sorted(self.rows.items(), key=lambda item: _row_order(*item))
        pending = {key for key, row in ordered if awaiting_review(self.registry, row)}
        self.pending_count.setText(f'Ожидают проверки: {len(pending)}')
        matches = [(key, row) for key, row in ordered if query in row['label'].casefold()]
        awaiting = [(key, row) for key, row in matches if key in pending]
        selected = self.selected
        if after is not None:
            remaining = [(key, row) for key, row in awaiting if key != after[1]]
            selected = None
            if remaining:
                selected = next((key for key, row in remaining if _row_order(key, row) > after),
                                remaining[0][0])
                if mode not in {'review', 'all'}:
                    mode = 'review'
                    with QSignalBlocker(self.status_filter):
                        self.status_filter.setCurrentIndex(self.status_filter.findData(mode))
        if mode == 'review':
            visible = awaiting
        elif mode == 'all':
            visible = sorted(matches, key=lambda item: item[1]['status'] not in {'pending', 'verify'})
        else:
            visible = [(key, row) for key, row in matches if row['status'] in HISTORY_FILTERS[mode]]
        if after is None and not self.manual and not self._has_draft():
            if selected not in {key for key, _ in visible}:
                selected = visible[0][0] if visible else None
        with QSignalBlocker(self.candidates):
            self.candidates.clear()
            for key, row in visible:
                summary = f"{row['label']}\n{STATUSES[row['status']]} · Встречи: {row['count']}"
                item = QListWidgetItem(summary)
                item.setToolTip(summary)
                item.setData(Qt.ItemDataRole.UserRole, key)
                self.candidates.addItem(item)
            self._highlight(selected)
        self.candidates.setVisible(bool(visible))
        self.empty.setVisible(not visible)
        self.empty.setText('Нет новых персонажей' if mode == 'review' and not pending and not query
                           else 'Ничего не найдено')
        if after is not None or selected != self.selected or self.initial is None:
            self._load_decision(selected, keep_message=after is not None)

    def _highlight(self, key):
        for index in range(self.candidates.count()):
            if self.candidates.item(index).data(Qt.ItemDataRole.UserRole) == key:
                self.candidates.setCurrentRow(index)
                return
        self.candidates.setCurrentRow(-1)

    def _select(self, current, _previous):
        if current is None:
            return
        key = current.data(Qt.ItemDataRole.UserRole)
        if key == self.selected and not self.manual:
            return
        if self._confirm_discard():
            self._load_decision(key)
        else:
            with QSignalBlocker(self.candidates):
                self._highlight(self.selected)

    def _manual_entry(self):
        if self.manual:
            self.label.setFocus()
        elif self._confirm_discard():
            with QSignalBlocker(self.candidates):
                self._highlight(None)
            self._load_decision(None, manual=True)
            self.label.setFocus()

    def _load_decision(self, key, *, manual=False, keep_message=False):
        self.loading = True
        self.selected, self.manual = key, manual
        row = self.rows.get(key, {})
        self.label.setReadOnly(not manual)
        self.label.setText(row.get('label', ''))
        self.action.setCurrentIndex(0)
        self.group.setCurrentIndex(self.group.findData('additional'))
        self.protagonist.setChecked(False)
        self.target.setCurrentIndex(0)
        self.npc_group.setCurrentIndex(0)
        self.voice.reset_choice(row.get('voice_id') or self._suggested_voice(row))
        self.loading = False
        self.initial = self._draft()
        if not keep_message:
            self.message.clear()
        self._update_form()

    def _suggested_voice(self, row):
        feminine = self.voice.pool.approved('feminine')
        approved = self.voice.pool.approved('masculine') + feminine
        observed = row.get('observed_voice')
        if any(voice['voice_id'] == observed for voice in approved):
            return observed
        return feminine[0]['voice_id'] if row and feminine else ''

    def _update_form(self):
        if self.loading:
            return
        label = self.label.text()
        key = self.registry.language.alias_key(label)
        row = self.rows.get(key, {})
        status = row.get('status', 'pending')
        active = self.selected is not None or self.manual
        npc_managed = status in NPC_TARGETS or key in self.registry.npc_overrides or self.registry.npc_target(label) is not None
        decided = status in {'named', 'linked'} or npc_managed
        action = self.action.currentData() if active and not decided else ''
        named = action == 'named'
        linked = action == 'linked'
        npc = action == 'npc'
        valid_label = bool(label.strip() and self.registry.language.valid_review_label(label))
        conflict = named and valid_label and conflicting_name(self.registry, label)
        self.form.setRowVisible(self.label, active)
        self.form.setRowVisible(self.action, active and not decided)
        self.form.setRowVisible(self.warning, conflict)
        self.form.setRowVisible(self.voice_fields, named)
        self.form.setRowVisible(self.group, named)
        self.form.setRowVisible(self.protagonist, named and self.group.currentData() == 'main')
        self.form.setRowVisible(self.target, linked)
        self.form.setRowVisible(self.npc_group, npc)
        self.voice.setEnabled(named)
        self.protagonist.setEnabled(named and self.group.currentData() == 'main')
        if self.group.currentData() != 'main':
            self.protagonist.setChecked(False)
        self.apply.setEnabled(bool(action and valid_label and not conflict
                                   and (not named or voice_names.VOICE_ID.fullmatch(self.voice.voice()))
                                   and (not linked or self.target.currentData())
                                   and (not npc or self.npc_group.currentData())))
        if npc_managed:
            details = 'Обозначения NPC редактируются на вкладке «Безымянные NPC».'
            if row:
                details = f"История: {STATUSES[status]} · Встречи: {row['count']}\n{details}"
        elif row:
            details = f"{STATUSES[status]} · Встречи: {row['count']}"
            if row.get('ocr_suspect'):
                details += '\nПроверьте, как метка написана в игровом кадре.'
            if status in {'named', 'linked', 'unlinked'}:
                details += f"\nПерсонаж: {card_name(self.registry, row['character_id'])}"
        elif self.manual:
            details = 'Введите имя говорящего так, как оно написано в субтитрах.'
        else:
            details = 'Выберите метку из списка или введите её вручную.'
        self.details.setText(details)

    def _apply(self):
        if self.parent()._profile_running():
            self.message.setText('Сначала остановите озвучку.')
            return
        if not self.apply.isEnabled():
            return
        label, status = self.label.text(), self.action.currentData()
        if status == 'npc':
            status = self.npc_group.currentData()
        key = self.registry.language.alias_key(label)
        old = self.registry.base_speaker_aliases.get(key)
        row = self.rows.get(key, {})
        requires_check = (status in {'named', 'linked'} or
                          status in NPC_TARGETS and old in NPC_TARGETS and old != status)
        if requires_check:
            prompt = ('Игровой кадр подтверждает имя персонажа?' if status in {'named', 'linked'}
                      else 'Заменить действующую классификацию этой игровой метки?')
            if QMessageBox.question(self, 'Подтверждение', prompt,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        try:
            registry = load_cast(self.registry.path, context=self.registry.context)
            if status == 'named':
                name = label.strip().removesuffix(':').rstrip()
                change = self.voice.pending_voice_name()
                CharacterEdit(registry).save(name, [name], self.voice.voice(), self.group.currentData(),
                                             protagonist=self.protagonist.isChecked(), voice_name_change=change)
                if change is not None:
                    if change[1]:
                        self.voice.names[self.voice.voice()] = change[1]
                    else:
                        self.voice.names.pop(self.voice.voice(), None)
                    self.parent()._refresh_cache_catalogue()
                self.registry = load_cast(self.registry.path, context=self.registry.context)
                self._refresh_targets()
            elif status == 'linked':
                CharacterEdit(registry, self.target.currentData()).link(label)
                self.registry = load_cast(self.registry.path, context=self.registry.context)
            else:
                decide(self.path, registry, label, status, alias_confirmed=requires_check)
            self.rows = load(self.path, language=self.registry.language)
            self.changed = True
        except (ValueError, OSError, TypeError, KeyError, RecursionError) as exc:
            self.message.setText(str(exc) if type(exc) is ValueError and re_user_message(str(exc))
                                 else 'Не удалось сохранить решение. Проверьте файл данных и доступ к нему.')
            return
        self.message.setText('Сохранено. Решение действует со следующего запуска озвучки.')
        self._list(after=_row_order(key, row or {'label': label}))


def re_user_message(message):
    return message and 'А' <= message[0] <= 'Я'
