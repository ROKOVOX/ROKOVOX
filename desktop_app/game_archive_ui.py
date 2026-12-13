"""Settings dialogs and worker for portable game profile exchange."""

from pathlib import Path
from os import scandir
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from PySide6.QtCore import QThread, Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                               QLabel, QTreeWidget, QTreeWidgetItem, QVBoxLayout)
from live_e2e.game_profile import UNCONFIGURED

from . import cache_trash, game_storage, profile_archive, profile_import
from .scroll_safe_combo import ScrollSafeComboBox
from .session import existing_game_profile
from .style import settings_surface


COMPONENTS = {
    'config': 'Игровая конфигурация', 'cards': 'Персонажи и алиасы',
    'voices': 'Голоса, синтез и воспроизведение', 'npc': 'Пулы и обозначения NPC',
    'decisions': 'Подтверждённые решения', 'audio': 'Игровой кеш и аудиопримеры',
    'annotations': 'Теги, отметки и связи с персонажами',
}
PRIVACY = ('Архив может содержать личные голосовые назначения, реплики и аудио. '
           'Храните его как личный файл.')
DEPENDENCIES = ('Назначения, решения и связи требуют соответствующих персонажей в архиве или в игре. '
                'Для тегов и отметок по записи нужен совпадающий WAV в архиве или в игре.')
ERRORS = (OSError, ValueError, RuntimeError, TypeError, KeyError, BadZipFile, cache_trash.CacheOperationError)


def audio_count(root):
    try:
        with scandir(root / 'tts-cache') as entries:
            return sum(entry.name.endswith('.wav') and cache_trash.KEY.fullmatch(entry.name[:-4]) is not None
                       and entry.is_file(follow_symlinks=False) for entry in entries)
    except FileNotFoundError:
        return 0
    except OSError:
        return 'нет сведений'


def _label(text):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def _buttons(layout, dialog, text, *, cancel_text='Отмена'):
    standard = QDialogButtonBox.StandardButton
    buttons = QDialogButtonBox(standard.Ok | standard.Cancel)
    buttons.button(standard.Ok).setText(text)
    buttons.button(standard.Cancel).setText(cancel_text)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return buttons.button(standard.Ok)


class ComponentsDialog(QDialog):
    def __init__(self, parent, available, *, importing=False, game=None):
        super().__init__(parent)
        self.setWindowTitle('Импорт игрового профиля' if importing else 'Экспорт игрового профиля')
        self.resize(490, 380)
        layout = QVBoxLayout(self)
        settings_surface(self, layout)
        if game:
            layout.addWidget(_label(game))
        self.boxes = {}
        for key, text in COMPONENTS.items():
            if key in available:
                box = self.boxes[key] = QCheckBox(text)
                box.setChecked(True)
                layout.addWidget(box)
        layout.addWidget(_label(DEPENDENCIES))
        layout.addWidget(_label(PRIVACY))
        confirm = _buttons(layout, self, 'Проверить' if importing else 'Экспортировать')
        for box in self.boxes.values():
            box.toggled.connect(lambda _: confirm.setEnabled(bool(self.selected())))

    def selected(self):
        return {key for key, box in self.boxes.items() if box.isChecked()}


CONFLICTS = {
    'character_id': 'Идентичность персонажа', 'card': 'Карточка', 'speaker_label': 'Игровая метка',
    'incoming_speaker_label': 'Метка внутри архива', 'assignment': 'Назначение голоса',
    'voice_name': 'Название голоса', 'playback': 'Воспроизведение', 'synthesis': 'Синтез',
    'decision': 'Решение по метке', 'config': 'Настройки игры', 'npc_pools': 'Пулы NPC',
    'label_policy': 'Правила меток', 'game_name': 'Название игры', 'wav': 'Аудиозапись',
    'annotations': 'Отметки аудиозаписи', 'annotation_audio': 'WAV для метаданных', 'tag': 'Тег',
}
OPTIONS = {'keep_local': 'Сохранить локальные данные', 'skip': 'Пропустить',
           'accept_incoming': 'Принять данные из архива', 'separate': 'Создать отдельного персонажа'}


class PlanDialog(QDialog):
    def __init__(self, parent, plan):
        super().__init__(parent)
        self.setWindowTitle('Проверка импорта')
        self.resize(610, 415)
        self.plan = plan
        self.resolutions = {}
        layout = QVBoxLayout(self)
        settings_surface(self, layout)
        action = 'Создать игру' if plan['new_game'] else 'Обновить существующую игру'
        layout.addWidget(_label(f"{action} · {plan['game_id']}"))
        layout.addWidget(_label(', '.join(COMPONENTS[key] for key in plan['components'])))
        added = sum(row['status'] == 'added' for row in plan['audio'].values())
        identical = sum(row['status'] == 'identical' for row in plan['audio'].values())
        layout.addWidget(_label(f"Новых WAV: {added} · Уже есть: {identical} · Конфликты: {len(plan['conflicts'])}"))
        self.tree = QTreeWidget()
        self.tree.setAccessibleName('Конфликты и зависимости импорта')
        self.tree.setHeaderLabels(['Конфликт или зависимость', 'Решение'])
        self.tree.setRootIsDecorated(False)
        self.tree.setColumnWidth(0, 285)
        self.choice = ScrollSafeComboBox()
        self.choice.setAccessibleName('Решение для выбранного конфликта')
        self.choice.currentIndexChanged.connect(self._set_choice)
        self.tree.currentItemChanged.connect(self._select_conflict)
        for conflict in plan['conflicts']:
            kind, *details = conflict
            item = QTreeWidgetItem(self.tree, [CONFLICTS[kind] + (' · ' + str(details[0]) if details else ''),
                                               OPTIONS['keep_local']])
            item.setData(0, Qt.ItemDataRole.UserRole, conflict)
            description = ' · '.join(map(str, details))
            item.setToolTip(0, description)
        for kind, key, *_ in plan['missing_dependencies']:
            label = 'Нужен персонаж' if kind == 'character' else 'Нужна запись кеша'
            QTreeWidgetItem(self.tree, [f'{label} · {key}', 'Добавьте нужный компонент'])
        if self.tree.topLevelItemCount():
            layout.addWidget(self.tree, 1)
            layout.addWidget(self.choice)
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        else:
            self.tree.hide()
            self.choice.hide()
            layout.addStretch()
        if plan['missing_dependencies']:
            layout.addWidget(_label('Вернитесь к выбору компонентов и добавьте недостающие данные.'))
        confirm = _buttons(layout, self, 'Создать и импортировать' if plan['new_game'] else 'Применить импорт',
                           cancel_text='Назад' if plan['missing_dependencies'] else 'Отмена')
        confirm.setEnabled(not plan['missing_dependencies'])

    def _select_conflict(self, current, _previous):
        self.choice.blockSignals(True)
        self.choice.clear()
        conflict = current.data(0, Qt.ItemDataRole.UserRole) if current else None
        if conflict:
            kind = conflict[0]
            choices = ['keep_local', 'skip']
            if kind == 'character_id' and 'cards' in self.plan['components']:
                choices.append('separate')
            elif kind in {'config', 'card', 'speaker_label', 'assignment', 'playback', 'synthesis',
                          'voice_name', 'decision', 'npc_pools', 'label_policy', 'annotations', 'tag'}:
                choices.append('accept_incoming')
            elif kind == 'wav' and conflict[2] == 'conflicts':
                choices.append('accept_incoming')
            for value in choices:
                self.choice.addItem(OPTIONS[value], value)
            self.choice.setCurrentIndex(self.choice.findData(self.resolutions.get(tuple(conflict[:2]), 'keep_local')))
        self.choice.setEnabled(bool(conflict))
        self.choice.blockSignals(False)

    def _set_choice(self, _index):
        item = self.tree.currentItem()
        conflict = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        value = self.choice.currentData()
        if conflict and value:
            key = tuple(conflict[:2])
            if value == 'keep_local':
                self.resolutions.pop(key, None)
            else:
                self.resolutions[key] = value
            item.setText(1, OPTIONS[value])


class _Worker(QThread):
    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.operation()
        except ERRORS as error:
            self.error = error


class OperationDialog(QDialog):
    def __init__(self, parent, title, caption, cancellable):
        super().__init__(parent)
        from PySide6.QtWidgets import QProgressBar, QPushButton
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        settings_surface(self, layout)
        self.caption = _label(caption)
        layout.addWidget(self.caption)
        bar = QProgressBar()
        bar.setAccessibleName('Ход операции')
        bar.setRange(0, 0)
        layout.addWidget(bar)
        self.cancelled = False
        self.cancellable = cancellable
        if cancellable:
            button = QPushButton('Отмена')
            button.clicked.connect(self.reject)
            layout.addWidget(button)

    def reject(self):
        if self.cancellable:
            self.cancelled = True
            self.caption.setText('Отмена запрошена. Завершаем текущую проверку…')

    def closeEvent(self, event):
        self.reject()
        event.ignore()


class GameArchiveActions:
    def _archive_busy(self):
        return self._game_busy() or self.cache_page.worker is not None or self.probe is not None

    def _archive_operation(self, title, caption, operation, *, cancellable=True):
        dialog = OperationDialog(self, title, caption, cancellable)
        worker = _Worker(operation, dialog)
        worker.finished.connect(dialog.accept, Qt.ConnectionType.QueuedConnection)
        self._profile_exchange = True
        self._sync_game_controls()
        try:
            worker.start()
            dialog.exec()
            if dialog.cancelled:
                return None
            if worker.error is not None:
                raise worker.error
            return worker.result
        finally:
            self._profile_exchange = False
            self._sync_game_controls()
            dialog.deleteLater()

    def _archive_error(self, error):
        text = ('Данные изменились после проверки. Откройте архив и проверьте его снова.'
                if isinstance(error, FileExistsError) else
                'Не удалось обработать архив. Проверьте формат ZIP, состав компонентов и доступ к файлам.')
        self._notify_action('game_archive', text, error=True)

    def _export_game_archive(self):
        if self._archive_busy():
            return
        profile = self.game_profile
        available = set(COMPONENTS)
        if not any(next((profile.root / store).glob('*.wav'), None) for store in cache_trash.STORES):
            available.discard('audio')
        dialog = ComponentsDialog(self, available, game=game_storage.title(profile))
        if not dialog.exec():
            return
        selected = dialog.selected()
        filename, _ = QFileDialog.getSaveFileName(self, 'Экспорт игрового профиля',
                                                  profile.game_id + '.zip', 'ZIP (*.zip)')
        if not filename or self._archive_busy():
            return
        destination = Path(filename)
        if destination.suffix.lower() != '.zip':
            destination = destination.with_name(destination.name + '.zip')
        try:
            if destination.resolve().is_relative_to(profile.root.parent.parent.parent.resolve()):
                raise ValueError('Destination is inside the data store')
            with TemporaryDirectory(prefix='.profile-ui-', dir=destination.parent) as temp:
                draft = Path(temp) / 'profile.zip'
                result = self._archive_operation('Экспорт игрового профиля', 'Проверяем данные и формируем ZIP…',
                                                 lambda: profile_archive.create_archive(profile, draft, selected))
                if result is None:
                    return
                cache_trash._move(draft, cache_trash._safe(destination))
            skipped = result['skipped_audio']
            self._notify_action('game_archive', 'Архив сохранён.' + (f' Пропущено записей: {skipped}.' if skipped else ''))
        except ERRORS as error:
            self._archive_error(error)

    def _import_game_archive(self):
        if self._archive_busy():
            return
        filename, _ = QFileDialog.getOpenFileName(self, 'Импорт игрового профиля', filter='ZIP (*.zip)')
        if not filename or self._archive_busy():
            return
        games = self.game_profile.root.parent
        source = Path(filename)
        try:
            def describe():
                with ZipFile(source) as bundle:
                    game, inventory, _, _ = profile_archive._read_manifest(bundle)
                    return game, inventory
            manifest = self._archive_operation('Импорт игрового профиля', 'Читаем состав ZIP…', describe)
            if manifest is None:
                return
            game, inventory = manifest
            replacing_active = game == self.game_profile.game_id
            if replacing_active and not self._confirm_settings_before_game_change():
                return
            selection = set(inventory)
            while True:
                chooser = ComponentsDialog(self, inventory, importing=True, game=game)
                for key, box in chooser.boxes.items():
                    box.setChecked(key in selection)
                if not chooser.exec():
                    return
                selection = chooser.selected()
                plan = self._archive_operation('Импорт игрового профиля', 'Проверяем архив и текущие данные игры…',
                    lambda: profile_archive.plan_import(source, games, target_game_id=game, selected=selection))
                if plan is None:
                    return
                dialog = PlanDialog(self, plan)
                if dialog.exec():
                    break
                if not plan['missing_dependencies']:
                    return
            result = self._archive_operation('Импорт игрового профиля',
                'Применяем согласованный импорт. Дождитесь завершения…',
                lambda: profile_import.apply_import(source, plan, dialog.resolutions, games=games), cancellable=False)
        except ERRORS as error:
            self._archive_error(error)
            return
        self._reload_game_choices()
        message = f"Импорт завершён. Обновлено файлов: {result['changed_files']}."
        game_id = result['game_id']
        if self.game_profile.game_id in (game_id, UNCONFIGURED):
            if not self._change_game_profile(lambda: existing_game_profile(games, game_id), message=message,
                                             settings_confirmed=True):
                self._notify_action('game_archive', message + ' Откройте игровой профиль заново.')
            return
        prompt = QDialog(self)
        prompt.setWindowTitle('Импорт завершён')
        layout = QVBoxLayout(prompt)
        settings_surface(prompt, layout)
        layout.addWidget(_label(message + ' Сделать импортированную игру активной?'))
        _buttons(layout, prompt, 'Сделать активной', cancel_text='Оставить текущую')
        if prompt.exec():
            self._change_game_profile(lambda: existing_game_profile(games, game_id), message=message)
        else:
            self._notify_action('game_archive', message)
