"""Virtualized catalogue of game and preview audio and its trash."""
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from time import time_ns

from PySide6.QtCore import (QAbstractTableModel, QItemSelection, QItemSelectionModel,
                           QModelIndex, QSignalBlocker, QThread, QTimer, Qt, Signal)
from PySide6.QtWidgets import (QFileDialog, QGridLayout, QHeaderView, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
                               QPushButton, QStackedWidget, QTabBar, QTableView, QVBoxLayout, QWidget)

from .notification_bar import NotificationBar
from . import cache_catalog, cache_cleanup, cache_metadata, cache_transfer, cache_trash, voice_names
from .scroll_safe_combo import ScrollSafeComboBox
from .style import settings_layout, settings_surface

UNKNOWN = 'Без привязки к персонажу'
NO_INFO = 'Нет сведений'
SPEAKER_LABELS = {'named': 'Именованный', 'anonymous_npc': 'Безымянный NPC', 'unknown': 'Неизвестный говорящий'}
ORIGIN_LABELS = {'turbo_one_shot': 'Turbo · разовое', 'turbo_persistent': 'Turbo · постоянное',
                 'flash': 'Flash', 'import': 'Импорт'}
COMPATIBILITY = {'compatible': 'Совместимые', 'different': 'Отличаются', None: NO_INFO}
LINKS = {'confirmed': 'Подтверждённая привязка', 'unlinked': UNKNOWN,
         'suggested': 'Предположение по голосу', 'ambiguous': 'Неоднозначный голос',
         'missing': 'Без предположения'}
UNLINKED_HELP = 'Запись без привязки воспроизводится при совпадении ключа кеша.'
LINK_HELP = UNLINKED_HELP + ' Подсказки по голосу основаны на текущих назначениях игры.'
COMPATIBILITY_HELP = ('Сравнение параметров для голоса и модели записи. '
                      'Для старых записей или при неполных настройках результат может быть неизвестен.')


def size_text(size):
    for unit in ('Б', 'КиБ', 'МиБ', 'ГиБ'):
        if size < 1024 or unit == 'ГиБ':
            return f'{size:.0f} {unit}' if unit == 'Б' else f'{size:.1f} {unit}'
        size /= 1024


class ScanThread(QThread):
    result = Signal(object)

    def __init__(self, root, parent, *, game_id, runs=None):
        super().__init__(parent)
        self.root = root
        self.game_id, self.runs = game_id, runs

    def run(self):
        stores = []
        trash = self.root / cache_trash.TRASH
        for parent in (self.root, trash):
            if parent.is_symlink() or parent.is_junction():
                stores.extend(cache_catalog.Store((), 0, None, None, True) for _ in cache_catalog.CACHE_DIRS)
                continue
            for name in cache_catalog.CACHE_DIRS:
                store = cache_catalog.scan_store(parent / name, self.isInterruptionRequested)
                if store is None or self.isInterruptionRequested():
                    return
                stores.append(store)
        try:
            metadata = cache_metadata.load(self.root)
            purged = cache_metadata.purged_keys(cache_trash.ledger(self.root)['entries'])
            for key in purged:
                metadata['entries'].pop(key, None)
        except (OSError, ValueError, TypeError, KeyError, cache_trash.CacheOperationError, RecursionError):
            metadata = None
        history = cache_cleanup.npc_history(self.root, self.game_id, self.runs, self.isInterruptionRequested)
        if not self.isInterruptionRequested():
            self.result.emit((tuple(stores), metadata, history))


class Mutation(QThread):
    result = Signal(str, bool)

    def __init__(self, root, action, paths, parent, *, transfer=None):
        super().__init__(parent)
        self.root, self.action, self.paths = root, action, paths
        self.transfer = transfer

    def run(self):
        try:
            if self.transfer is not None:
                self.result.emit(self.transfer(), False)
                return
            if callable(self.action):
                cache_metadata.edit(self.root, self.action)
                self.result.emit('Изменения сохранены.', False)
                return
            count = cache_trash.operate(self.root, self.action, self.paths)
            if self.action in cache_trash.PURGE_ACTIONS:
                cache_metadata.prune(self.root)
        except cache_trash.CacheOperationError as exc:
            self.result.emit(str(exc), True)
        except ValueError as exc:
            self.result.emit(str(exc), True)
        except cache_transfer.ERRORS:
            self.result.emit('Не удалось обработать файлы кеша.', True)
        else:
            self.result.emit(f'Обработано записей: {count}', False)


class Table(QAbstractTableModel):
    def __init__(self, headers, parent):
        super().__init__(parent)
        self.headers = headers
        self.rows = []
        self._display_row = self.rows.__getitem__

    def reset(self, rows, render=None):
        self.beginResetModel()
        self.rows = rows
        self._display_row = rows.__getitem__ if render is None else lru_cache(maxsize=256)(
            lambda index: render(rows[index]))
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self._display_row(index.row())[index.column()]


class CharacterStatsTable(Table):
    def __init__(self, parent):
        super().__init__(('Персонаж', 'Игровые записи', 'Размер WAV и JSON'), parent)
        self.sort_column = 1
        self.sort_order = Qt.SortOrder.DescendingOrder
        self.characters = []
        self.unlinked = None

    def set_totals(self, totals, character_name):
        self.characters = [(character_name(key), count, size, key) for key, (count, size) in totals.items() if key]
        self.unlinked = (UNKNOWN, *totals[''], '') if '' in totals else None
        self.sort(self.sort_column, self.sort_order)

    def sort(self, column, order):
        if not 0 <= column < len(self.headers):
            return
        self.sort_column, self.sort_order = column, order
        descending = order == Qt.SortOrder.DescendingOrder
        rows = sorted(self.characters, key=lambda row: (row[0].casefold(), row[3]),
                      reverse=column == 0 and descending)
        if column != 0:
            rows.sort(key=lambda row: row[column], reverse=descending)
        if self.unlinked is not None:
            rows.append(self.unlinked)
        self.reset(rows, lambda row: (row[0], row[1], size_text(row[2])))


class CachePage(QWidget):
    play_requested = Signal(object)
    stop_requested = Signal()
    mutation_changed = Signal()
    tags_changed = Signal(object)
    work_finished = Signal()

    def __init__(self, root, character_name, parent=None, *, game_id, game_name=None, voice_labels=lambda: {},
                 cleanup_rules=lambda: None, runs=None, notify=None):
        super().__init__(parent)
        settings_surface(self)
        self.setObjectName('cachePage')
        self.root = root
        self.game_id = game_id
        self.character_name = character_name
        self.voice_labels = voice_labels
        self.cleanup_rules, self.runs = cleanup_rules, runs
        self.rules = None
        self.compatibility = {}
        self._ordered_rows = lru_cache(maxsize=3)(self._sort_rows)
        self.worker = self.mutator = None
        self.closing = False
        self.scan_message = ''
        self.scan_error = False
        self.dirty = False
        self.transfer_pending = False
        self.trash_entries = ()
        self.stores = None
        self.names = {}
        self.metadata = None
        self.npc_history = {}
        self.entries = []
        self.active = self.cancelling = False
        self.can_play = True
        self.summary = QLabel('Кеш ещё не загружен.')
        self.summary.setWordWrap(True)
        self.summary.setProperty('role', 'secondary')
        self.game_label = QLabel(f'Активная игра · {game_name or game_id}')
        self.game_label.setTextFormat(Qt.TextFormat.PlainText)
        self.game_label.setWordWrap(True)
        self.game_label.setProperty('role', 'section')
        self.refresh = QPushButton('Обновить')
        self.refresh.clicked.connect(self.scan)
        self.exchange_menu = QMenu('Перенос аудиокеша', self)
        self.import_action = self.exchange_menu.addAction('Импортировать кеш из ZIP…', self._import_archive)
        self.export_all = self.exchange_menu.addAction('Экспортировать весь кеш игры…',
                                                       lambda: self._export_archive('all'))
        self.export_selected = self.exchange_menu.addAction('Экспортировать выбранные записи…',
                                                            lambda: self._export_archive('selected'))
        self.export_filtered = self.exchange_menu.addAction('Экспортировать результаты фильтра…',
                                                            lambda: self._export_archive('filtered'))
        self.sections = QTabBar()
        self.sections.setObjectName('cacheTabs')
        self.sections.setProperty('innerTabs', True)
        self.sections.setAccessibleName('Разделы кеша')
        self.sections.setDrawBase(False)
        for title in ('Игровые записи', 'Аудиопримеры', 'По персонажам', 'Корзина'):
            self.sections.addTab(title)
        self.sections.setExpanding(False)
        self.stack = QStackedWidget()
        library = QWidget()
        controls = QVBoxLayout(library)
        controls.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setAccessibleName('Поиск по тексту')
        self.search.setPlaceholderText('Поиск по тексту реплики')
        self.search.setClearButtonEnabled(True)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        self.more_filters = QPushButton('Фильтры')
        self.more_filters.setCheckable(True)
        self.more_filters.setAccessibleName('Дополнительные фильтры кеша')
        self.more_filters.toggled.connect(self._sync_filter_indicator)
        search_row.addWidget(self.more_filters)
        controls.addLayout(search_row)
        selectors = settings_layout(QGridLayout(), (0, 0, 0, 0), spacing=6)
        self.characters, self.voices, self.sort_order = (ScrollSafeComboBox() for _ in range(3))
        for column, (box, title) in enumerate(
                ((self.characters, 'Персонаж'), (self.voices, 'Голос'), (self.sort_order, 'Сортировка'))):
            self._filter_control(box, title)
            selectors.addWidget(box, 0, column)
            selectors.setColumnStretch(column, 1)
        controls.addLayout(selectors)
        for title in ('Сначала новые', 'Сначала старые', 'Сначала большие', 'Сначала маленькие',
                      'Недавно использованные', 'Чаще воспроизводимые', 'Избранное сначала',
                      'Требуют проверки сначала'):
            self.sort_order.addItem(title)
        self.cleanup_filter = ScrollSafeComboBox()
        self._filter_control(self.cleanup_filter, 'Фильтр очистки')
        for title, value, description in (
                ('Все записи', None, ''),
                ('Безымянные NPC', 'npc', 'Только записи с подтверждённой меткой безымянного NPC.'),
                ('Неиспользуемые голоса', 'unused', 'Голос отсутствует в назначениях и активных NPC-пулах игры.'),
                ('Параметры устарели', 'obsolete', 'Устаревшие параметры синтеза. '
                 'Параметры заведомо отличаются от применимых текущих настроек.')):
            self.cleanup_filter.addItem(title, value)
            self.cleanup_filter.setItemData(self.cleanup_filter.count() - 1, description, Qt.ItemDataRole.ToolTipRole)
        extra = QWidget()
        metadata_controls = settings_layout(QGridLayout(extra), (0, 0, 0, 0), spacing=6)
        self.tags, self.flags, self.usage_filter = (ScrollSafeComboBox() for _ in range(3))
        self.speakers, self.links, self.synthesis_filter, self.sources = (ScrollSafeComboBox() for _ in range(4))
        for box, caption, items in (
                (self.speakers, 'Все типы говорящих', SPEAKER_LABELS),
                (self.links, 'Любая привязка', LINKS),
                (self.synthesis_filter, 'Параметры синтеза', COMPATIBILITY),
                (self.sources, 'Все источники', ORIGIN_LABELS)):
            box.addItem(caption, 'all')
            for key, label in items.items():
                box.addItem(label, key)
            if box in (self.speakers, self.sources):
                box.addItem(NO_INFO, None)
        self.links.setToolTip(LINK_HELP)
        self.synthesis_filter.setToolTip(COMPATIBILITY_HELP)
        for title, flag in (('Все отметки', None), ('Избранное', 'favorite'), ('Требует проверки', 'review')):
            self.flags.addItem(title, flag)
        for title, description in (
                ('Вся история', ''), ('За 7 дней', ''), ('Несколько воспроизведений', ''),
                ('История неизвестна', 'Нет сведений о воспроизведении'),
                ('Воспроизведено один раз', '')):
            self.usage_filter.addItem(title)
            self.usage_filter.setItemData(self.usage_filter.count() - 1, description, Qt.ItemDataRole.ToolTipRole)
        for box in (self.cleanup_filter, self.usage_filter):
            box.currentIndexChanged.connect(
                lambda index, control=box: control.setToolTip(control.itemData(index, Qt.ItemDataRole.ToolTipRole) or ''))
        self.annotations = QPushButton('Теги и отметки')
        self.annotation_menu = QMenu(self.annotations)
        self.annotations.setMenu(self.annotation_menu)
        self.new_tag = self.annotation_menu.addAction('Создать тег…', self._create_tag)
        self.annotation_menu.addSeparator()
        self.annotation_actions = [
            self.annotation_menu.addAction('Назначить тег…', lambda: self._select_tag(False)),
            self.annotation_menu.addAction('Снять тег…', lambda: self._select_tag(True)),
        ]
        for title, flag, value in (('В избранное', 'favorite', True), ('Убрать из избранного', 'favorite', False),
                                   ('Требует проверки', 'review', True), ('Снять отметку проверки', 'review', False)):
            action = self.annotation_menu.addAction(
                title, lambda _=False, f=flag, v=value: self._annotate(flag=(f, v)))
            self.annotation_actions.append(action)
        filters = ((self.speakers, 'Тип говорящего'), (self.links, 'Достоверность привязки'),
                   (self.sources, 'Источник создания'), (self.synthesis_filter, 'Параметры синтеза'),
                   (self.cleanup_filter, None), (self.usage_filter, 'Фильтр по использованию'),
                   (self.tags, 'Фильтр по тегу'), (self.flags, 'Фильтр по отметке'))
        self.extra_filters = tuple(box for box, _ in filters)
        for index, (box, title) in enumerate(filters):
            if title:
                self._filter_control(box, title)
            metadata_controls.addWidget(box, *divmod(index, 3))
        for column in range(3):
            metadata_controls.setColumnStretch(column, 1)
        link_note = QLabel(LINK_HELP)
        link_note.setProperty('role', 'secondary')
        link_note.setWordWrap(True)
        metadata_controls.addWidget(link_note, 3, 0, 1, 3)
        extra.hide()
        self.more_filters.toggled.connect(extra.setVisible)
        controls.addWidget(extra)
        self.model = Table(('Текст', 'Персонаж', 'Голос', 'Привязка', 'Тип говорящего',
                            'Источник создания', 'Параметры синтеза', 'Сессия', 'Модель', 'Длительность',
                            'Создано', 'Размер WAV', 'Состояние', 'Теги', 'Отметки',
                            'Использовано', 'Воспроизведения'), self)
        self.list_view = self._table(self.model, 'Записи кеша')
        self.list_view.selectionModel().selectionChanged.connect(self._selection_changed)
        self.count = QLabel()
        self.count.setProperty('role', 'secondary')
        self.count.setToolTip(LINK_HELP)
        toolbar = QHBoxLayout()
        toolbar.addWidget(self.count, 1)
        toolbar.addWidget(self.annotations)
        controls.addLayout(toolbar)
        controls.addWidget(self.list_view, 1)
        self.stats_model = CharacterStatsTable(self)
        self.stack.addWidget(library)
        stats = QWidget()
        stats_layout = settings_layout(QVBoxLayout(stats), (0, 0, 0, 0))
        note = QLabel('В статистике учитываются подтверждённые привязки. '
                      'Один WAV может учитываться у нескольких персонажей. ' + UNLINKED_HELP)
        note.setWordWrap(True)
        note.setProperty('role', 'secondary')
        stats_layout.addWidget(note)
        self.stats_view = self._table(self.stats_model, 'Статистика по персонажам')
        self.stats_view.horizontalHeader().setSortIndicator(self.stats_model.sort_column, self.stats_model.sort_order)
        self.stats_view.setSortingEnabled(True)
        stats_layout.addWidget(self.stats_view)
        self.stack.addWidget(stats)

        self.notify = notify
        self.notifications = NotificationBar() if notify is None else None
        self.play = QPushButton('Воспроизвести')
        self.play.clicked.connect(self._play)
        self.play.setMinimumWidth(self.play.sizeHint().width())
        bottom = QHBoxLayout()
        self.selected_count = QLabel()
        self.selected_count.setProperty('role', 'secondary')
        bottom.addWidget(self.selected_count, 1)
        bottom.addWidget(self.play)
        self.delete = QPushButton('В корзину')
        self.restore = QPushButton('Восстановить')
        self.purge = QPushButton('Удалить окончательно')
        self.empty = QPushButton('Очистить корзину')
        self.delete.clicked.connect(lambda: self._mutate('trash', self._selection()))
        self.restore.clicked.connect(lambda: self._mutate('restore', self._selection()))
        self.purge.clicked.connect(lambda: self._confirm_purge(self._selection()))
        self.empty.clicked.connect(lambda: self._confirm_purge(self.trash_entries, empty=True))
        for button in (self.delete, self.restore, self.purge, self.empty):
            bottom.addWidget(button)
        layout = QVBoxLayout(self)
        settings_layout(layout, (3, 8, 3, 0))
        layout.addWidget(self.game_label)
        heading = QHBoxLayout()
        heading.addWidget(self.sections)
        heading.addStretch()
        heading.addWidget(self.refresh)
        layout.addLayout(heading)
        layout.addWidget(self.summary)
        layout.addWidget(self.stack, 1)
        layout.addLayout(bottom)
        if self.notifications is not None:
            layout.addWidget(self.notifications)
        self.delay = QTimer(self, singleShot=True, interval=150)
        self.delay.timeout.connect(self.update_rows)
        self.search.textChanged.connect(lambda: self.delay.start())
        self.sections.currentChanged.connect(self._select_store)
        self.preview_state(False)

    def _filter_control(self, box, title):
        box.setAccessibleName(title)
        box.setMinimumContentsLength(7)
        box.setSizeAdjustPolicy(box.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        box.currentIndexChanged.connect(self.update_rows)

    def _sync_filter_indicator(self):
        count = sum(box.currentIndex() > 0 for box in self.extra_filters)
        hidden = bool(count and not self.more_filters.isChecked())
        self.more_filters.setText(f'Фильтры · скрыто {count}' if hidden else 'Фильтры')
        self.more_filters.setToolTip(
            'Свёрнутые фильтры продолжают действовать.' if hidden else 'Показать или скрыть дополнительные фильтры.')

    def _table(self, model, name):
        view = QTableView()
        view.setModel(model)
        view.setAccessibleName(name)
        view.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        view.setSelectionMode(QTableView.SelectionMode.ExtendedSelection if model is self.model
                              else QTableView.SelectionMode.SingleSelection)
        view.setAlternatingRowColors(True)
        view.setShowGrid(False)
        view.setHorizontalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        view.setVerticalScrollMode(QTableView.ScrollMode.ScrollPerPixel)
        view.setWordWrap(False)
        header = view.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setDefaultSectionSize(136)
        header.resizeSection(0, 270 if model is self.model else 290)
        if model is self.model:
            for column, width in ((1, 200), (2, 150), (3, 245), (4, 162), (6, 160), (7, 250)):
                header.resizeSection(column, width)
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        view.verticalHeader().hide()
        view.verticalHeader().setDefaultSectionSize(29)
        return view

    def scan(self):
        if self.closing or self.worker is not None or self.mutator is not None:
            return
        self.dirty = False
        self.refresh.setEnabled(False)
        self.worker = ScanThread(self.root, self, game_id=self.game_id, runs=self.runs)
        self.worker.result.connect(self._load)
        self.worker.finished.connect(self._scan_finished)
        self.worker.start()
        self._buttons()

    def finish_for_close(self):
        self.closing = True
        self.delay.stop()
        if self.worker is not None:
            self.worker.requestInterruption()

    def _scan_finished(self):
        self.worker.deleteLater()
        self.worker = None
        if self.closing:
            self.work_finished.emit()
            return
        self.refresh.setEnabled(True)
        self._buttons()
        if self.dirty:
            self.scan()

    def _load(self, result):
        if self.closing:
            return
        stores, self.metadata, self.npc_history = result
        self._ordered_rows.cache_clear()
        self.stores = stores[:2]
        self.trash_entries = tuple(entry for store in stores[2:] for entry in store.entries)
        names = dict(self.voice_labels())
        try:
            names.update(voice_names.load(self.root / voice_names.FILENAME))
        except (OSError, ValueError):
            pass
        voices = sorted({entry.voice_id for store in stores for entry in store.entries if entry.voice_id})
        self.names = {}
        name_counts = defaultdict(int)
        for ordinal, voice in enumerate(voices, 1):
            label = names.get(voice)
            label = label if label and label != voice else f'Голос без названия №{ordinal}'
            name_counts[label] += 1
            self.names[voice] = label if name_counts[label] == 1 else f'{label} ({name_counts[label]})'
        tags = sorted((self.metadata or {}).get('tags', ()), key=str.casefold)
        self._fill(self.tags, 'Все теги', tags, str)
        self.tags_changed.emit(tags)
        game, preview = self.stores
        summary = f'Игровые записи: {len(game.entries)} · Аудиопримеры: {len(preview.entries)} · Размер: {size_text(game.disk_bytes + preview.disk_bytes)}'
        for label, store in (('Игра', game), ('Примеры', preview)):
            if store.hits is not None:
                summary += f' · {label}: попадания {store.hits}, промахи {store.misses}'
        self.summary.setText(summary + f' · В корзине: {len(self.trash_entries)}')
        if not self.active:
            problem = ('Один из каталогов недоступен.' if any(s.unavailable for s in stores) else
                       'Метаданные кеша недоступны.' if self.metadata is None else '')
            self.set_status(self.scan_message or problem, error=self.scan_error or bool(problem))
        self.scan_message = ''
        self.scan_error = False
        totals = defaultdict(lambda: [0, 0])
        for entry in game.entries:
            for character in self._characters(entry) or ('',):
                counts = totals[character]
                counts[0] += 1
                counts[1] += entry.wav_bytes + entry.metadata_bytes
        self.stats_model.set_totals(totals, self._name)
        self.refresh_rules()

    def refresh_rules(self):
        self.rules = self.cleanup_rules()
        self.compatibility.clear()
        self._select_store()

    def _name(self, key):
        return self.character_name(key) if key else UNKNOWN

    def _voice(self, key):
        return self.names.get(key, NO_INFO)

    def _details(self, entry):
        return (self.metadata or {}).get('entries', {}).get(entry.metadata_key, {})

    def _characters(self, entry):
        previous = (entry.character_id,) if entry.character_id else ()
        return tuple(dict.fromkeys((*previous, *self._details(entry).get('characters', ()))))

    def _speaker_types(self, entry, characters):
        types = self._details(entry).get('speaker_types', ())
        if types:
            return types
        if characters:
            return ('named',)
        return ('anonymous_npc',) if cache_cleanup.anonymous(entry, characters, self.npc_history) else ()

    def _binding(self, entry, characters):
        if characters:
            return 'confirmed', characters
        if (self.rules is None or entry.path.parent.name != cache_trash.STORES[0]
                or set(self._speaker_types(entry, characters)) & {'anonymous_npc', 'unknown'}):
            return 'missing', ()
        keys = self.rules.current_characters.get(entry.voice_id, ())
        if keys:
            unique = len(keys) == 1 and self.rules.pool_known and entry.voice_id not in self.rules.other_uses
            status = 'suggested' if unique else 'ambiguous'
            return status, keys
        return 'missing', ()

    def _compatibility(self, entry, characters):
        if self.rules is None:
            return None
        if entry.path not in self.compatibility:
            npc = 'anonymous_npc' in self._speaker_types(entry, characters) and not characters
            self.compatibility[entry.path] = self.rules.compatibility(entry, characters, npc)
        return self.compatibility[entry.path]

    @staticmethod
    def _fill(box, title, keys, formatter):
        selected = box.currentData()
        box.blockSignals(True)
        box.clear()
        box.addItem(title, None)
        for key in keys:
            box.addItem(formatter(key), key)
        box.setCurrentIndex(max(0, box.findData(selected)))
        box.blockSignals(False)

    def _select_store(self):
        index = self.sections.currentIndex()
        self.stack.setCurrentIndex(int(index == 2))
        if index == 2 or self.stores is None:
            if self.active:
                self.stop_requested.emit()
            self._buttons()
            return
        rows = self.trash_entries if index == 3 else self.stores[index].entries
        keys = set()
        for entry in rows:
            characters = self._characters(entry)
            keys.update(characters or ('',))
            if not characters:
                keys.update(self._binding(entry, characters)[1])
        for box, title, keys, formatter in (
                (self.characters, 'Все персонажи', keys, self._name),
                (self.voices, 'Все голоса', {e.voice_id for e in rows}, self._voice)):
            self._fill(box, title, sorted(keys, key=lambda key: (not key, formatter(key).casefold())), formatter)
        self.update_rows()

    def update_rows(self):
        index = self.sections.currentIndex()
        if self.stores is None or index == 2:
            return
        selected = {self._selection_key(entry) for entry in self._selection()}
        current = self.list_view.currentIndex().row()
        focused = self._selection_key(self.entries[current]) if 0 <= current < len(self.entries) else None
        query = self.search.text().strip().casefold()
        character, voice = self.characters.currentData(), self.voices.currentData()
        speaker, link = self.speakers.currentData(), self.links.currentData()
        synthesis, source = self.synthesis_filter.currentData(), self.sources.currentData()
        tag, flag = self.tags.currentData(), self.flags.currentData()
        self._sync_filter_indicator()
        usage = self.usage_filter.currentIndex()
        week_ago = time_ns() - 7 * 86400 * 10**9
        matches_usage = (
            lambda _: True,
            lambda details: details.get('last_used_ns', 0) >= week_ago,
            lambda details: details.get('plays', 0) >= 2,
            lambda details: not details.get('last_used_ns'),
            lambda details: details.get('plays') == 1,
        )[usage]
        cleanup = self.cleanup_filter.currentData()
        needs_characters = (character is not None or link != 'all' or speaker != 'all'
                            or synthesis != 'all' or cleanup in ('npc', 'obsolete'))
        rows = self._ordered_rows(index, self.sort_order.currentIndex())
        def matches(entry):
            if ((voice is not None and voice != entry.voice_id)
                    or (query and query not in entry.text.casefold())):
                return False
            characters = self._characters(entry) if needs_characters else ()
            if character is not None or link != 'all':
                status, candidates = self._binding(entry, characters)
                if character is not None and (character not in candidates if character else bool(characters)):
                    return False
                if link != 'all' and (bool(characters) if link == 'unlinked' else status != link):
                    return False
            if speaker != 'all' or cleanup == 'npc':
                types = self._speaker_types(entry, characters)
                if ((speaker != 'all' and speaker not in (types or (None,)))
                        or (cleanup == 'npc' and 'anonymous_npc' not in types)):
                    return False
            if source != 'all' and source != self._details(entry).get('origin', {}).get('source'):
                return False
            if synthesis != 'all' or cleanup == 'obsolete':
                value = self._compatibility(entry, characters)
                if (synthesis != 'all' and value != synthesis) or (cleanup == 'obsolete' and value != 'different'):
                    return False
            if tag is not None or flag is not None or usage:
                details = self._details(entry)
                if ((tag is not None and details.get('tags', {}).get(tag, 0) <= 0)
                        or (flag is not None and not details.get(flag)) or not matches_usage(details)):
                    return False
            return cleanup != 'unused' or self.rules is not None and self.rules.unused_voice(entry)

        self.entries = [entry for entry in rows if matches(entry)]
        self._reset_rows(index == 3, selected, focused)
        self.count.setText(f'Показано {len(self.entries)} из {len(rows)}')

    def _sort_rows(self, index, order):
        rows = self.trash_entries if index == 3 else self.stores[index].entries
        if order < 2:
            return sorted(rows, key=lambda e: (e.created is None,
                              (e.created.timestamp() if order else -e.created.timestamp()) if e.created else 0,
                              e.path.name))
        if order < 4:
            return sorted(rows, key=lambda e: (e.wav_bytes if order == 3 else -e.wav_bytes, e.path.name))
        field = ('last_used_ns', 'plays', 'favorite', 'review')[order - 4]
        return sorted(rows, key=lambda e: (-self._details(e).get(field, 0), e.path.name))

    @staticmethod
    def _selection_key(entry):
        return entry.path, entry.metadata_key, entry.digest, entry.wav_bytes

    def _reset_rows(self, in_trash, selected, focused):
        selection_model = self.list_view.selectionModel()
        with QSignalBlocker(selection_model):
            self.model.reset(self.entries, lambda entry: self._row(entry, in_trash))
            if selected or focused is not None:
                selection = QItemSelection()
                for row, entry in enumerate(self.entries):
                    key = self._selection_key(entry)
                    if key in selected:
                        cell = self.model.index(row, 0)
                        selection.select(cell, cell)
                    if key == focused:
                        selection_model.setCurrentIndex(self.model.index(row, 0),
                                                        QItemSelectionModel.SelectionFlag.NoUpdate)
                flags = QItemSelectionModel.SelectionFlag
                selection_model.select(selection, flags.Select | flags.Rows)
        if self.active and {self._selection_key(entry) for entry in self._selection()} != selected:
            self.stop_requested.emit()
        self._buttons()

    def _row(self, entry, in_trash):
        details = self._details(entry)
        origin = details.get('origin', {})
        characters = self._characters(entry)
        status, candidates = self._binding(entry, characters)
        binding = LINKS[status] if status != 'missing' else NO_INFO
        if status in ('suggested', 'ambiguous'):
            binding += ' · ' + ', '.join(map(self._name, candidates))
        speakers = ', '.join(SPEAKER_LABELS[key] for key in self._speaker_types(entry, characters))
        flags = [label for key, label in (('favorite', 'Избранное'), ('review', 'Требует проверки'))
                 if details.get(key)]
        return (entry.text or NO_INFO, ', '.join(map(self._name, characters)) or UNKNOWN,
                self._voice(entry.voice_id), binding, speakers or NO_INFO,
                ORIGIN_LABELS.get(origin.get('source'), NO_INFO), COMPATIBILITY[self._compatibility(entry, characters)],
                origin.get('session_id', NO_INFO), entry.model or NO_INFO,
                f'{entry.duration:.2f} с' if entry.duration is not None else NO_INFO,
                entry.created.strftime('%d.%m.%Y %H:%M') if entry.created else NO_INFO, size_text(entry.wav_bytes),
                self._entry_status(entry, in_trash=in_trash), ', '.join(cache_metadata.assigned_tags(details)) or '—',
                ', '.join(flags) or '—', cache_metadata.display_time(details['last_used_ns'])
                if details.get('last_used_ns') else NO_INFO, str(details['plays']) if details.get('last_used_ns') else NO_INFO)

    def _entry_status(self, entry, *, in_trash):
        if not entry.audio_valid:
            status = 'WAV недоступен или повреждён'
        else:
            status = 'Готово' if entry.digest else 'Метаданные недоступны'
        if in_trash:
            source = 'Игровой кеш' if entry.path.parent.name == cache_trash.STORES[0] else 'Аудиопример'
            return f'{source} · {status}'
        return status

    def _selection(self):
        return tuple(self.entries[index.row()] for index in self.list_view.selectionModel().selectedRows()
                     if 0 <= index.row() < len(self.entries))

    def _selected(self):
        entries = self._selection()
        return entries[0] if len(entries) == 1 else None

    def _can_mutate(self):
        return (not self.closing and self.can_play and not self.active and self.worker is None and self.mutator is None
                and not self.transfer_pending)

    def _confirm_purge(self, entries, *, empty=False):
        if self.sections.currentIndex() != 3 or not entries or not self._can_mutate():
            return
        question = 'Очистить корзину?' if empty else 'Удалить выбранные записи навсегда?'
        answer = QMessageBox.question(self, question, f'{question} Записей: {len(entries)}. Восстановление будет невозможно.',
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._mutate('purge', entries)

    def _mutate(self, action, entries):
        if not entries or not self._can_mutate():
            return
        self._start_mutation(action, tuple(entry.path for entry in entries))

    def _create_tag(self):
        name, accepted = QInputDialog.getText(self, 'Создать тег', 'Название')
        if accepted and self._can_mutate():
            self._start_mutation(lambda data: cache_metadata.create_tag(data, name))

    def _select_tag(self, remove):
        tags = sorted((self.metadata or {}).get('tags', ()), key=str.casefold)
        if tags:
            tag, accepted = QInputDialog.getItem(self, 'Теги кеша', 'Тег', tags, editable=False)
            if accepted:
                self._annotate(tag=tag, remove_tag=remove)

    def _annotate(self, **fields):
        keys = {entry.metadata_key for entry in self._selection()}
        if keys and None not in keys and self._can_mutate():
            def change(data):
                updated = [cache_metadata.annotate(data, key, **fields) for key in keys]
                return any(updated)
            self._start_mutation(change)

    def _import_archive(self):
        if not self._can_mutate():
            return
        filename, _ = QFileDialog.getOpenFileName(self, 'Импорт кеша', filter='Архивы ZIP (*.zip)')
        if not filename or not self._can_mutate():
            return
        def transfer():
            counts = cache_transfer.import_archive(self.root, self.game_id, Path(filename), trust_character_links=False)
            return (f"Добавлено: {counts['added']} · Совпало: {counts['identical']} · "
                    f"Конфликты: {counts['conflicts']} · Пропущено по журналу удалений: {counts['deleted']}. "
                    'Связи с персонажами переносятся через игровой профиль.')
        self._start_mutation('import', transfer=transfer)

    def _export_archive(self, scope):
        if not self._can_mutate():
            return
        if scope == 'filtered' and self.delay.isActive():
            self.delay.stop()
            self.update_rows()
        rows = self._selection() if scope == 'selected' else self.entries
        if scope != 'all' and (self.sections.currentIndex() >= 2 or not rows):
            return
        paths = None if scope == 'all' else tuple(entry.path for entry in rows)
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, 'Экспорт кеша', 'Включить теги, отметки и историю использования? '
                                      'Связи с персонажами переносятся через игровой профиль.',
                                      buttons.Yes | buttons.No | buttons.Cancel, buttons.Yes)
        if answer == buttons.Cancel:
            return
        filename, _ = QFileDialog.getSaveFileName(self, 'Экспорт кеша', f'{self.game_id}-cache.zip',
                                                  'Архивы ZIP (*.zip)')
        if not filename or not self._can_mutate():
            return
        archive = Path(filename)
        if archive.suffix.lower() != '.zip':
            archive = archive.with_name(archive.name + '.zip')
        def transfer():
            count, skipped = cache_transfer.export_archive(self.root, self.game_id, archive, paths=paths,
                                                           include_metadata=answer == buttons.Yes,
                                                           include_character_links=False)
            return f'Экспортировано: {count} · Пропущено непроверяемых записей: {skipped}'
        self._start_mutation('export', transfer=transfer)

    def _start_mutation(self, action, paths=(), *, transfer=None):
        self.mutator = Mutation(self.root, action, paths, self, transfer=transfer)
        self.mutator.result.connect(self._mutation_result)
        self.mutator.finished.connect(self._mutation_finished)
        self.refresh.setEnabled(False)
        self.set_status('Выполняем операцию с кешем…')
        self.mutation_changed.emit()
        self._buttons()
        self.mutator.start()

    def _mutation_result(self, message, error):
        self.scan_message = message
        self.scan_error = error
        try:
            self.transfer_pending = (self.root / cache_trash.JOURNAL).exists()
        except OSError:
            self.transfer_pending = True
        if self.transfer_pending:
            self.scan_error = True
            self.scan_message += ' Запустите приложение заново, чтобы восстановить кеш.'

    def _mutation_finished(self):
        exported = self.mutator.action == 'export'
        self.mutator.deleteLater()
        self.mutator = None
        self.mutation_changed.emit()
        if self.closing:
            self.work_finished.emit()
            return
        if exported:
            self.refresh.setEnabled(True)
            self.set_status(self.scan_message, error=self.scan_error)
            self.scan_message = ''
            self.scan_error = False
            self._buttons()
        else:
            self.scan()

    def _selection_changed(self, *_):
        if self.active:
            self.stop_requested.emit()
        self._buttons()

    def _play(self):
        if self.active:
            self.stop_requested.emit()
        elif (entry := self._selected()) and entry.audio_valid:
            self.play_requested.emit(entry)

    def set_status(self, message, *, error=False):
        if self.notify is not None:
            if message:
                self.notify('cache', message, error=error)
        else:
            self.notifications.set_issue('cache', message if error else '')
            if not error:
                self.notifications.show_message(message)

    def preview_state(self, active, cancelling=False):
        self.active, self.cancelling = active, cancelling
        self.play.setText('Остановить' if active else 'Воспроизвести')
        self._buttons()

    def set_available(self, can_play):
        self.can_play = can_play
        self._buttons()

    def _buttons(self):
        selection = self._selection()
        entry = selection[0] if len(selection) == 1 else None
        index = self.sections.currentIndex()
        self.selected_count.setVisible(index != 2)
        self.selected_count.setText(f'Выбрано: {len(selection)}')
        self.play.setVisible(index < 2)
        self.play.setEnabled(not self.cancelling and (self.active or bool(
            self.can_play and self.mutator is None and not self.transfer_pending and index < 2 and entry and entry.audio_valid)))
        allowed = self._can_mutate()
        selected = bool(selection)
        self.exchange_menu.setEnabled(allowed)
        self.import_action.setEnabled(allowed)
        self.export_all.setEnabled(allowed)
        self.export_selected.setEnabled(allowed and index < 2 and selected)
        self.export_filtered.setEnabled(allowed and index < 2 and bool(self.entries))
        for button in (self.restore, self.purge, self.empty):
            button.setVisible(index == 3)
            button.setEnabled(allowed and (bool(self.trash_entries) if button is self.empty else selected))
        self.delete.setVisible(index < 2)
        self.delete.setEnabled(allowed and selected)
        can_annotate = allowed and self.metadata is not None
        self.annotations.setEnabled(can_annotate)
        self.new_tag.setEnabled(can_annotate)
        can_annotate_selection = can_annotate and selected and all(entry.metadata_key for entry in selection)
        for action in self.annotation_actions:
            action.setEnabled(can_annotate_selection)
