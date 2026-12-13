"""Manage effective NPC designations through the game's speaker dictionary."""

import json

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout)

from live_e2e import speaker_aliases, speaker_review
from live_e2e.registry import CharacterRegistry
from . import config_storage
from .scroll_safe_combo import ScrollSafeComboBox
from .ui_language import add_labeled_row
from .style import settings_card_heading, settings_primary, settings_surface


GROUPS = {'npc_masculine': 'Мужская', 'npc_feminine': 'Женская'}
GROUP_TITLES = {'npc_masculine': 'Мужские обозначения', 'npc_feminine': 'Женские обозначения'}


class NpcAliasSettings(QFrame):
    def __init__(self, path, registry, on_saved):
        super().__init__()
        self.path, self.registry, self.on_saved = path, registry, on_saved
        layout = QVBoxLayout(self)
        settings_surface(self)
        settings_card_heading(self, layout, 'Обозначения NPC')
        self.table = QTreeWidget()
        self.table.setHeaderLabels(['Роль или метка в субтитрах'])
        self.table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.header().setStretchLastSection(False)
        self.table.setUniformRowHeights(True)
        self.table.setAccessibleName('Список обозначений NPC')
        self.table.setFixedHeight(184)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        self.add = QPushButton('Добавить')
        self.edit = QPushButton('Изменить')
        self.remove = QPushButton('Удалить')
        for button, name, action in (
            (self.add, 'Добавить обозначение NPC', lambda: self._edit()),
            (self.edit, 'Изменить обозначение NPC', lambda: self._edit(self._selected())),
            (self.remove, 'Удалить обозначение NPC', self._remove),
        ):
            button.setAccessibleName(name)
            button.clicked.connect(action)
            actions.addWidget(button)
        width = max(button.sizeHint().width() for button in (self.add, self.edit, self.remove))
        for button in (self.add, self.edit, self.remove):
            button.setMinimumWidth(width)
        actions.addStretch()
        layout.addLayout(actions)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setProperty('role', 'secondary')
        layout.addWidget(self.note)
        self.table.itemSelectionChanged.connect(self._sync_buttons)
        self.table.itemDoubleClicked.connect(lambda item, _: self._edit(item))
        self.refresh()

    def _read(self):
        try:
            with self.path.open('rb') as stream:
                return stream.read(65537)
        except FileNotFoundError:
            if config_storage.backup_path(self.path).exists():
                raise ValueError('missing aliases with backup')
            return None

    def _parse(self, raw):
        registry = self.registry()
        return speaker_aliases.parse(raw, registry.characters, registry._exact_character,
                                     retired=registry.context.defaults.get("retired_aliases", {}),
                                     language=registry.language)

    def refresh(self):
        try:
            selected = self._selected()
            label = selected.text(0) if selected else None
            self.raw = self._read()
            if self.raw is None:
                self.document = {'schema_version': 1, 'aliases': {}}
            else:
                self._parse(self.raw)
                self.document = json.loads(self.raw)
            self.note.setText('Изменения применяются при следующем запуске озвучивания.')
            self.table.setEnabled(True)
            self.add.setEnabled(True)
            self._display(label)
        except (OSError, ValueError, RecursionError):
            self.note.setText('Не удалось прочитать словарь. Исходный файл сохранён.')
            self.table.setEnabled(False)
            for button in (self.add, self.edit, self.remove):
                button.setEnabled(False)

    def _display(self, selected=None):
        rows = self._designations(CharacterRegistry(context=self.registry().context))
        with QSignalBlocker(self.table):
            self.table.clear()
            for group, title in GROUP_TITLES.items():
                entries = sorted((label for label, target in rows.values() if target == group), key=str.casefold)
                title_item = QTreeWidgetItem(self.table, [f'{title} ({len(entries)})'])
                title_item.setFlags(title_item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
                for label in entries:
                    item = QTreeWidgetItem(title_item, [label])
                    item.setData(0, Qt.ItemDataRole.UserRole, group)
                    if label == selected:
                        self.table.setCurrentItem(item)
                title_item.setExpanded(True)
        self.designation_count = len(rows)
        rows_shown = min(12, max(5, self.designation_count + len(GROUPS)))
        self.table.setFixedHeight(self.table.header().sizeHint().height()
                                  + self.table.sizeHintForRow(0) * rows_shown + 4)
        self._sync_buttons()

    def _designations(self, registry):
        language = registry.language
        try:
            decisions = speaker_review.load(registry.path.with_name(speaker_review.FILENAME), language=language)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            decisions = {}
        spellings = {language.alias_key(label): label for label in self.document['aliases']}
        rows = {}
        for key, target in registry.speaker_aliases.items():
            if target not in GROUPS:
                continue
            row = decisions.get(key, {})
            reviewed = row.get('status') == target
            label = registry.npc_overrides.get(key, row['label'] if reviewed else spellings.get(key, key))
            if registry.npc_target(label) == target:
                rows[key] = (label, target)
        for descriptor in language.descriptors:
            label = descriptor[:1].upper() + descriptor[1:]
            key = language.alias_key(label)
            if key not in registry.speaker_aliases and (target := registry.npc_target(label)) in GROUPS:
                rows[key] = (label, target)
        return rows

    def _selected(self):
        item = self.table.currentItem() if self.table.selectedItems() else None
        return item if item and item.data(0, Qt.ItemDataRole.UserRole) in GROUPS else None

    def _sync_buttons(self):
        selected = self._selected() is not None
        self.edit.setEnabled(selected)
        self.remove.setEnabled(selected)

    def _edit(self, item=None):
        if item is not None and item.data(0, Qt.ItemDataRole.UserRole) not in GROUPS:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Обозначение NPC')
        layout = QFormLayout(dialog)
        settings_surface(dialog, layout)
        field = QLineEdit(item.text(0) if item else '')
        field.setMaxLength(80)
        field.setAccessibleName('Обозначение NPC')
        group = ScrollSafeComboBox()
        for key, title in GROUPS.items():
            group.addItem(title, key)
        group.setCurrentIndex(group.findData(item.data(0, Qt.ItemDataRole.UserRole)) if item else -1)
        add_labeled_row(layout, 'Обозначение', field)
        add_labeled_row(layout, 'Группа', group)
        error = QLabel()
        error.setWordWrap(True)
        error.setProperty('role', 'status')
        error.setProperty('tone', 'error')
        layout.addRow(error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        settings_primary(buttons.button(QDialogButtonBox.StandardButton.Save)).setText('Сохранить')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        layout.addRow(buttons)
        buttons.rejected.connect(dialog.reject)

        def save():
            label = field.text().strip()
            target = group.currentData()
            try:
                self.change(item.text(0) if item else None, label, target)
            except (OSError, ValueError, RecursionError) as exc:
                error.setText(str(exc) if isinstance(exc, ValueError)
                              else 'Не удалось сохранить словарь. Проверьте доступ к файлу.')
                return
            dialog.accept()

        buttons.accepted.connect(save)
        dialog.exec()
        dialog.deleteLater()

    def _remove(self):
        if not (item := self._selected()):
            return
        if QMessageBox.question(self, 'Удалить обозначение', 'Убрать выбранное обозначение NPC?',
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.change(item.text(0), None, None)
        except (OSError, ValueError, RecursionError):
            QMessageBox.warning(self, 'Обозначения NPC', 'Не удалось сохранить словарь. Откройте приложение заново.')

    def change(self, old, label, target):
        if self._read() != self.raw:
            raise ValueError('Словарь изменился. Откройте приложение заново.')
        registry = CharacterRegistry(context=self.registry().context)
        language = registry.language
        designations = self._designations(registry)
        old_key = language.alias_key(old) if old is not None else None
        if old_key is not None and old_key not in designations:
            raise ValueError('Можно изменять только обозначения NPC.')
        key = language.alias_key(label) if label is not None else None
        if label is not None:
            if not key or target not in GROUPS:
                raise ValueError('Введите обозначение и выберите группу.')
            normalized = language.registry_key(label)
            if normalized in registry.aliases or registry._exact_character(label) is not None:
                raise ValueError('Эта метка закреплена за именованным персонажем.')
            removed = key in registry.npc_overrides and registry.speaker_aliases.get(key) is None
            if key != old_key and not removed and (key in registry.speaker_aliases or registry.npc_target(label) is not None
                                                   or key in registry.protected_labels
                                                   or key in registry.rejected_speaker_labels):
                raise ValueError('Эта метка уже используется или защищена.')
        if old == label and old_key is not None and designations[old_key][1] == target:
            return
        revised = {name: value for name, value in self.document['aliases'].items()
                   if language.alias_key(name) not in (old_key, key)}
        if old_key is not None and old_key != key:
            revised[designations[old_key][0]] = {'npc': None}
        if label is not None:
            revised[label] = {'npc': target}
        document = {'schema_version': 1, 'aliases': revised}
        raw = json.dumps(document, ensure_ascii=False, indent=2).encode('utf-8')
        parsed = self._parse(raw)
        if label is not None and parsed.get(self.registry().language.alias_key(label)) != target:
            raise ValueError('Это обозначение закреплено за именованным персонажем.')
        if self.raw is not None:
            config_storage._atomic_replace(config_storage.backup_path(self.path), self.raw)
        config_storage._atomic_replace(self.path, raw)
        self.raw, self.document = raw, document
        self._display(label)
        self.on_saved()
