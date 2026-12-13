"""Character-page widgets only; no provider, routing or playback operations."""
from pathlib import Path
from html import escape
from math import cos, pi, sin
from PySide6.QtCore import Qt, QSize, QRectF
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QPolygonF, QPainterPath
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import (QWidget, QFrame, QLabel, QToolButton, QHBoxLayout,
    QVBoxLayout, QGridLayout, QSizePolicy, QDialog, QLineEdit,
    QPushButton, QApplication, QSlider, QTabWidget, QFormLayout, QPlainTextEdit, QCheckBox, QFileDialog)
from .character_portraits import import_image, MAX_BYTES
from .character_playback import BOOST_STEPS
from .ui_language import add_labeled_row
from .style import TOKENS, settings_layout, settings_primary, settings_surface
from .paths import APP_ROOT, FROZEN

# Private local artwork is intentionally outside packaged resources and Git.
# Distribution permission is not established; frozen releases retain silhouettes.
_AVATAR_ROOT = APP_ROOT / '_private' / 'character-avatars'
GENERIC_AVATAR = _AVATAR_ROOT / 'generic_placeholder.png' if not FROZEN else None


def pencil_icon():
    ratio=QApplication.primaryScreen().devicePixelRatio()
    pixmap=QPixmap(round(20*ratio),round(20*ratio));pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    p=QPainter(pixmap);p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(10,10);p.rotate(40);p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(TOKENS['text']));p.drawRoundedRect(-2,-8,4,12,1,1)
    p.drawPolygon(QPolygonF([QPointF(-2,5),QPointF(2,5),QPointF(0,9)]));p.end()
    return QIcon(pixmap)


def preview_icon(active, *, color='text'):
    ratio = QApplication.primaryScreen().devicePixelRatio()
    pixmap = QPixmap(round(18*ratio),round(18*ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(TOKENS[color]))
    if active:
        painter.drawRoundedRect(QRectF(4,4,10,10),1,1)
    else:
        painter.drawPolygon(QPolygonF([QPointF(5,3),QPointF(15,9),QPointF(5,15)]))
    painter.end()
    return QIcon(pixmap)


def voice_list_icon():
    ratio = QApplication.primaryScreen().devicePixelRatio()
    pixmap = QPixmap(round(18 * ratio), round(18 * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(TOKENS['text']))
    for y in (5, 9, 13):
        painter.drawPoint(3, y)
        painter.drawLine(6, y, 15, y)
    painter.end()
    return QIcon(pixmap)


def archive_icon():
    ratio = QApplication.primaryScreen().devicePixelRatio()
    pixmap = QPixmap(round(18*ratio), round(18*ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(TOKENS['text']))
    painter.drawLine(3, 5, 15, 5)
    painter.drawLine(7, 3, 11, 3)
    painter.drawRoundedRect(QRectF(5, 5, 8, 10), 1, 1)
    painter.drawLine(8, 7, 8, 13)
    painter.drawLine(10, 7, 10, 13)
    painter.end()
    return QIcon(pixmap)


def avatar(character_id, *, portrait=None):
    return _avatar_pixmap(_portrait_thumbnail(portrait))


def _portrait_thumbnail(portrait):
    pixels = round(52 * QApplication.primaryScreen().devicePixelRatio())
    for path in (portrait, GENERIC_AVATAR):
        if not path:
            continue
        try:
            image = QPixmap()
            if isinstance(path, bytes):
                image.loadFromData(path, 'PNG')
            else:
                path = Path(path)
                if path.is_file() and path.stat().st_size <= MAX_BYTES:
                    image.load(str(path))
            if not image.isNull():
                edge = min(image.width(), image.height())
                return image.copy((image.width()-edge)//2, (image.height()-edge)//2, edge, edge).scaled(
                    pixels, pixels, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        except (OSError, TypeError, ValueError):
            continue
    return None


def _avatar_pixmap(image):
    size=52;ratio=QApplication.primaryScreen().devicePixelRatio()
    pixmap=QPixmap(round(size*ratio),round(size*ratio));pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    p=QPainter(pixmap);p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    clip=QPainterPath();clip.addRoundedRect(QRectF(0,0,size,size),10,10);p.setClipPath(clip)
    p.fillRect(QRectF(0,0,size,size),QColor(TOKENS['elevated']))
    if image is not None:
        p.drawPixmap(QRectF(0,0,size,size), image, QRectF(image.rect()))
    else:
        p.setPen(Qt.PenStyle.NoPen);p.setBrush(QColor(TOKENS['muted']))
        p.drawEllipse(QRectF(19,9,14,14))
        body=QPainterPath();body.moveTo(11,44);body.cubicTo(11,32,16,28,26,28)
        body.cubicTo(36,28,41,32,41,44);body.closeSubpath();p.drawPath(body)
    p.end()
    return pixmap


class ElidedLabel(QLabel):
    def setFullText(self,text):
        self.full_text=text
        self.setToolTip(text);self.setAccessibleName(text)
        self._display_full_text()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if not self.wordWrap():
            self._display_full_text()

    def _display_full_text(self):
        text = getattr(self, 'full_text', '')
        if not self.wordWrap():
            text = self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.contentsRect().width())
        self.setText(text)


class CharacterCard(QFrame):
    def __init__(self,key,title,edit_callback,parent=None,*,preview_callback=None,archive_callback=None,
                 protagonist=False,portrait=None,description=''):
        super().__init__(parent)
        self.setProperty('role','card');self.setFixedHeight(84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.content=QVBoxLayout(self);self.content.setContentsMargins(14,12,14,12);self.content.setSpacing(6)
        layout=QHBoxLayout();layout.setSpacing(12)
        self.content.addLayout(layout)
        self.portrait = portrait
        self._portrait_thumbnail = _portrait_thumbnail(portrait)
        picture=QLabel();picture.setFixedSize(52,52);picture.setPixmap(_avatar_pixmap(self._portrait_thumbnail));picture.setAccessibleName('Аватар персонажа')
        picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(picture)
        text=QVBoxLayout();text.setContentsMargins(0,0,0,0);text.setSpacing(3)
        text.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.title=ElidedLabel();self.title.setProperty('role','section')
        self.caption=ElidedLabel();self.caption.setProperty('role','body')
        self.title.setObjectName('characterCardName')
        self.caption.setObjectName('characterCardDetails')
        for label in (self.title,self.caption):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setMinimumWidth(0);label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            text.addWidget(label)
        self.playback=ElidedLabel()
        self.playback.setProperty('role','secondary')
        self.playback.setObjectName('characterCardDetails')
        self.playback.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.playback.hide()
        text.addWidget(self.playback)
        self.title.setFullText(title);layout.addLayout(text,1)
        if protagonist:
            star = QPixmap(16, 16)
            star.fill(Qt.GlobalColor.transparent)
            painter = QPainter(star)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(TOKENS['accent']))
            painter.drawPolygon(QPolygonF([
                QPointF(8 + radius * sin(i * pi / 5), 8 - radius * cos(i * pi / 5))
                for i, radius in enumerate((7, 3.2) * 5)]))
            painter.end()
            badge = QLabel()
            badge.setPixmap(star)
            badge.setAccessibleName('Главный герой')
            badge.setToolTip('Главный герой')
            layout.addWidget(badge)
        self.avatar_key=key;self.picture=picture
        self.set_description(description)
        self.edit = self._action_button(edit_callback)
        self.edit.setIcon(pencil_icon())
        self.edit.setToolTip('Редактировать персонажа')
        self.edit.setAccessibleName('Редактировать персонажа: '+title)
        self.preview = None
        if preview_callback is not None:
            self.preview = self._action_button(preview_callback)
            self.set_preview_state(False)
            layout.addWidget(self.preview)
        layout.addWidget(self.edit)
        self.archive = None
        if archive_callback is not None:
            self.archive = self._action_button(archive_callback)
            self.archive.setIcon(archive_icon())
            self.archive.setToolTip('Скрыть карточку')
            self.archive.setAccessibleName('Скрыть карточку: '+title)
            layout.addWidget(self.archive)

    def _action_button(self, callback):
        button = QToolButton(self)
        button.setFixedSize(34, 34)
        button.setIconSize(QSize(18, 18))
        button.setProperty('role', 'voiceEdit')
        button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        button.clicked.connect(callback)
        return button

    def set_description(self, description):
        text = description.strip()
        tooltip = '<qt>' + escape(text).replace('\n', '<br>') + '</qt>' if text else ''
        self.title.setToolTip(tooltip or self.title.full_text)
        self.picture.setToolTip(tooltip)

    def set_preview_state(self, enabled, active=False, cancelling=False, *, local_only=False):
        if self.preview is None:
            return
        self._preview_active = active
        action = 'Остановить прослушивание' if active else 'Прослушать голос'
        if cancelling:
            action = 'Остановка примера…'
        self._refresh_preview_icon()
        self.preview.setAccessibleName(f'{action}: {self.title.full_text}')
        self.preview.setToolTip(f'{action}. Доступны только сохранённые примеры.' if local_only and not active else action)
        self.preview.setEnabled(enabled and not cancelling)

    def updatePlayback(self,gain,boost):
        parts=[]
        if gain:parts.append('Громкость '+gain_text(gain))
        if boost:parts.append('Скорость '+boost_text(boost))
        self.playback.setFullText(' · '.join(parts))
        self.playback.setVisible(bool(parts))

    def refresh_theme(self):
        self.edit.setIcon(pencil_icon())
        if self.archive is not None:
            self.archive.setIcon(archive_icon())
        self.picture.setPixmap(_avatar_pixmap(self._portrait_thumbnail))
        if self.preview is not None:
            self._refresh_preview_icon()

    def _refresh_preview_icon(self):
        self.preview.setIcon(preview_icon(self._preview_active))

    def set_portrait(self, portrait):
        self.portrait = portrait
        self._portrait_thumbnail = _portrait_thumbnail(portrait)
        self.picture.setPixmap(_avatar_pixmap(self._portrait_thumbnail))

    def updateVoice(self,voice_id):
        short=voice_id if len(voice_id)<=8 else voice_id[:4]+'…'+voice_id[-4:]
        caption='ElevenLabs · '+short if voice_id else 'Голос не выбран'
        self.caption.setFullText(caption)
        self.caption.setToolTip(voice_id or 'Голос не выбран')
        self.caption.setAccessibleName('Голос ElevenLabs: '+voice_id if voice_id else caption)


class CharacterGrid(QWidget):
    def __init__(self):
        super().__init__();self.cards=[];self.columns=0
        # Let the viewport shrink first so resizeEvent can reduce column count.
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Minimum)
        self.grid=QGridLayout(self);self.grid.setContentsMargins(0,0,0,0)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.grid.setHorizontalSpacing(12);self.grid.setVerticalSpacing(9)

    def setCards(self, cards):
        included = set(cards)
        for card in self.cards:
            if card not in included:
                card.hide()
        self.cards = cards
        for card in cards:
            card.show()
        self.reflow(force=True)

    def reflow(self, *, force=False):
        columns=2 if self.width()>=820 else 1
        if not force and columns==self.columns and self.grid.count()==len(self.cards):return
        while self.grid.count():self.grid.takeAt(0)
        self.columns=columns
        self.grid.setColumnStretch(0,1);self.grid.setColumnStretch(1,1 if columns==2 else 0)
        for index,card in enumerate(self.cards):self.grid.addWidget(card,index//columns,index%columns)
        # A column change must resize the grid before the scroll area repaints.
        self.setMinimumHeight(self.grid.minimumSize().height())
        self.grid.activate()

    def resizeEvent(self,event):
        super().resizeEvent(event);self.reflow()


def gain_text(value):
    return (f'{value:+d}' if value else '0')+' дБ'


def boost_text(value):
    return f'+{value / 100:.2f}'.replace('.',',') if value else '0'


class VoiceEditorDialog(QDialog):
    def __init__(self,title,row,save,parent=None,*,playback=None,identity=None,registry=None,protagonist=False,
                 synthesis=None, description='', portrait=None):
        super().__init__(parent);self.setModal(True)
        self.setWindowTitle(('Настройка персонажа — '+title if title else 'Добавить персонажа')
                            if identity is not None else 'Настройка голоса — '+title)
        self.setMinimumWidth(440);self.save_action=save
        layout=QVBoxLayout(self)
        settings_surface(self, layout)
        voice_layout = layout
        if identity is not None:
            from .character_management import GROUPS
            from .scroll_safe_combo import ScrollSafeComboBox
            name, labels, group = identity
            self.sections = QTabWidget()
            identity_page = QWidget()
            form = settings_layout(QFormLayout(identity_page), (12, 12, 12, 12), spacing=6)
            self.display_name = QLineEdit(name)
            self.display_name.setMaxLength(80)
            self.speaker_label = QLineEdit(labels[0] if labels else '')
            self.speaker_label.setMaxLength(80)
            self.alternate_labels = QPlainTextEdit('\n'.join(labels[1:]))
            self.alternate_labels.setTabChangesFocus(True)
            self.alternate_labels.setPlaceholderText('Одна метка на строку')
            self.alternate_labels.setFixedHeight(60)
            self.group = ScrollSafeComboBox()
            for caption, value in GROUPS:
                self.group.addItem(caption, value)
            self.group.setCurrentIndex(self.group.findData(group))
            self.protagonist = QCheckBox('Главный герой (протагонист)')
            self.protagonist.setChecked(protagonist)
            self.protagonist.setEnabled(group == 'main')
            self.group.currentIndexChanged.connect(
                lambda: self.protagonist.setEnabled(self.group.currentData() == 'main'))
            self.description = QPlainTextEdit()
            self.description.setTabChangesFocus(True)
            self.description.setPlainText(description)
            self.description.setPlaceholderText('Необязательно')
            self.description.setFixedHeight(80)
            for label, field, explanation in (
                    ('Отображаемое имя', self.display_name,
                     'Показывается на карточке. Для поиска говорящего по субтитрам служат метки ниже.'),
                    ('Игровая метка', self.speaker_label,
                     'Основное имя говорящего в игровых субтитрах. Введите его так, как оно написано в игре.'),
                    ('Альтернативные метки', self.alternate_labels,
                     'Другие варианты имени в субтитрах. Любая из этих меток указывает на того же персонажа.')
            ):
                add_labeled_row(form, label, field)
                field.setAccessibleDescription(explanation)
                field.setToolTip(explanation)
                form.labelForField(field).setToolTip(explanation)
            add_labeled_row(form, 'Группа карточки', self.group)
            form.addRow(self.protagonist)
            add_labeled_row(form, 'Описание', self.description)
            self.portrait_change = None
            self.portrait_preview = QLabel()
            self.portrait_preview.setAccessibleName('Предпросмотр портрета')
            self.portrait_preview.setPixmap(avatar(None, portrait=portrait))
            self.portrait_choose = QPushButton('Заменить' if portrait else 'Установить')
            self.portrait_choose.setAccessibleName('Выбрать портрет')
            self.portrait_choose.clicked.connect(self._choose_portrait)
            self.portrait_remove = QPushButton('Удалить')
            self.portrait_remove.setAccessibleName('Удалить портрет')
            self.portrait_remove.setEnabled(bool(portrait))
            self.portrait_remove.clicked.connect(lambda: self._set_portrait(b''))
            portrait_row = QHBoxLayout()
            portrait_row.addWidget(self.portrait_preview)
            portrait_row.addWidget(self.portrait_choose)
            portrait_row.addWidget(self.portrait_remove)
            portrait_row.addStretch()
            form.addRow('Портрет', portrait_row)
            self.sections.addTab(identity_page, 'Персонаж')
            voice_page = QWidget()
            voice_layout = settings_layout(QVBoxLayout(voice_page), (12, 12, 12, 12))
            self.sections.addTab(voice_page, 'Голос и воспроизведение')
            self.sections.setCurrentIndex(1 if title else 0)
            layout.addWidget(self.sections)
        label=QLabel('Голос ElevenLabs (Voice ID)');voice_layout.addWidget(label)
        if registry is None:
            self.primary=QLineEdit(row['voice_id'])
            self.primary.setAccessibleName(label.text())
            voice_layout.addWidget(self.primary)
        else:
            from .voice_picker import VoicePicker
            self.voice_picker=VoicePicker(registry, row['voice_id'], compact=identity is not None, inline_preview=True)
            self.primary=self.voice_picker.primary
            voice_layout.addWidget(self.voice_picker)
        label.setBuddy(self.primary)
        self.playback=playback
        if playback is not None:
            gain,boost=playback
            self.gain=self._slider(voice_layout,'Громкость',-12,6,gain,gain_text)
            self.boost=self._slider(voice_layout,'Дополнительное ускорение',0,len(BOOST_STEPS)-1,
                                    BOOST_STEPS.index(boost),lambda step:boost_text(BOOST_STEPS[step]))
            reset=QPushButton('Сбросить')
            reset.setProperty('role','quiet')
            reset.clicked.connect(self._reset_playback)
            voice_layout.addWidget(reset,alignment=Qt.AlignmentFlag.AlignLeft)
        if identity is not None:
            voice_layout.addStretch()
        if synthesis is not None:
            self._add_synthesis(synthesis)
        self.error=QLabel();self.error.setProperty('role','status');self.error.setProperty('tone','error')
        self.error.setTextFormat(Qt.TextFormat.PlainText);self.error.setWordWrap(True);self.error.hide();layout.addWidget(self.error)
        buttons=QHBoxLayout();buttons.addStretch()
        cancel=QPushButton('Отмена');cancel.clicked.connect(self.reject)
        save_button=settings_primary(QPushButton('Сохранить'));save_button.setDefault(True);save_button.clicked.connect(self.save)
        buttons.addWidget(cancel);buttons.addWidget(save_button);layout.addLayout(buttons)
        self.resize(480,self.sizeHint().height())

    def _choose_portrait(self):
        filename, _ = QFileDialog.getOpenFileName(self, 'Выбрать портрет', '',
                                                 'Изображения (*.png *.jpg *.jpeg *.webp)')
        if filename:
            try:
                self._set_portrait(import_image(Path(filename)))
                self.error.hide()
            except (OSError, ValueError) as exc:
                self.fail(str(exc) if isinstance(exc, ValueError) else 'Не удалось прочитать изображение.')

    def _set_portrait(self, image):
        self.portrait_change = image
        self.portrait_preview.setPixmap(avatar(None, portrait=image))
        self.portrait_choose.setText('Заменить' if image else 'Установить')
        self.portrait_remove.setEnabled(bool(image))

    def _add_synthesis(self, policy):
        from live_e2e.synthesis_policy import BYPASS, ONE_SHOT, PERSISTENT, READ_ONLY, READ_WRITE
        from .scroll_safe_combo import ScrollSafeComboBox

        self.initial_synthesis = policy
        page = QWidget()
        layout = settings_layout(QVBoxLayout(page), (12, 12, 12, 12))
        form = settings_layout(QFormLayout(), (0, 0, 0, 0))
        self.connection = ScrollSafeComboBox()
        self.connection.addItem('Разовое', ONE_SHOT)
        self.connection.addItem('Постоянное (Persistent)', PERSISTENT)
        self.connection.setCurrentIndex(self.connection.findData(policy.connection))
        self.cache_policy = ScrollSafeComboBox()
        self.fallback_cache = ScrollSafeComboBox()
        labels = {READ_WRITE: 'Чтение и запись', READ_ONLY: 'Только чтение', BYPASS: 'Без кеша'}
        for mode, label in labels.items():
            self.fallback_cache.addItem(label, mode)
        self.fallback_cache.setCurrentIndex(self.fallback_cache.findData(policy.cache_for(False)))
        add_labeled_row(form, 'Подключение Turbo', self.connection)
        add_labeled_row(form, 'Кеш', self.cache_policy)
        add_labeled_row(form, 'Кеш Flash и разового маршрута', self.fallback_cache)
        layout.addLayout(form)

        def update_cache():
            previous = self.cache_policy.currentData() or policy.cache
            persistent = self.connection.currentData() == PERSISTENT
            self.cache_policy.clear()
            for mode, label in labels.items():
                self.cache_policy.addItem(label, mode)
            self.cache_policy.setCurrentIndex(max(0, self.cache_policy.findData(previous)))
            form.setRowVisible(self.fallback_cache, persistent)

        self.connection.currentIndexChanged.connect(update_cache)
        update_cache()
        self.default_stability, self.stability = self._voice_setting(layout, 'Stability', policy.stability)
        self.default_similarity, self.similarity = self._voice_setting(
            layout, 'Сходство голоса (Similarity)', policy.similarity_boost, initial=.75,
            default_caption='Similarity по умолчанию')
        note = QLabel('Предпрослушивание использует выбранные параметры голоса. Настройки игровой озвучки применяются при следующем запуске.')
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        self.sections.addTab(page, 'Синтез')

    def synthesis_values(self):
        from live_e2e.synthesis_policy import PERSISTENT, VOICE_SETTING_STEPS, SynthesisPolicy

        def value(default, slider):
            return None if default.isChecked() else VOICE_SETTING_STEPS[slider.value()]

        connection = self.connection.currentData()
        persistent = connection == PERSISTENT
        initial = self.initial_synthesis
        return SynthesisPolicy(
            connection=connection, cache=self.cache_policy.currentData(),
            stability=value(self.default_stability, self.stability),
            similarity_boost=value(self.default_similarity, self.similarity),
            idle_after_turn=persistent and (connection != initial.connection or initial.idle_after_turn),
            one_shot_cache=self.fallback_cache.currentData() if persistent else None,
        )

    def _voice_setting(self, layout, caption, value, *, initial=0, default_caption=None):
        from live_e2e.synthesis_policy import VOICE_SETTING_STEPS

        default = QCheckBox(default_caption or f'{caption} по умолчанию')
        default.setChecked(value is None)
        layout.addWidget(default)
        slider = self._slider(layout, caption, 0, len(VOICE_SETTING_STEPS) - 1,
                              VOICE_SETTING_STEPS.index(initial if value is None else value),
                              lambda step: '—' if default.isChecked()
                              else f'{VOICE_SETTING_STEPS[step]:.2f}'.replace('.', ','),
                              refresh=default.toggled)
        slider.setEnabled(value is not None)
        default.toggled.connect(lambda checked: slider.setEnabled(not checked))
        return default, slider

    def _slider(self,layout,caption,minimum,maximum,value,format_value,*,refresh=None):
        header=QHBoxLayout()
        label=QLabel(caption)
        exact=QLabel(format_value(value))
        header.addWidget(label)
        header.addStretch()
        header.addWidget(exact)
        layout.addLayout(header)
        control=QSlider(Qt.Orientation.Horizontal)
        control.setRange(minimum,maximum)
        control.setSingleStep(1)
        control.setPageStep(1)
        control.setValue(value)
        control.setAccessibleName(caption)
        label.setBuddy(control)
        control.valueChanged.connect(lambda amount:exact.setText(format_value(amount)))
        if refresh is not None:
            refresh.connect(lambda _: exact.setText(format_value(control.value())))
        layout.addWidget(control)
        return control

    def _reset_playback(self):
        self.gain.setValue(0)
        self.boost.setValue(0)

    def playback_values(self):
        return self.gain.value(),BOOST_STEPS[self.boost.value()]

    def identity_values(self):
        labels = [self.speaker_label.text().strip().removesuffix(':').rstrip()]
        labels.extend(line.strip().removesuffix(':').rstrip()
                      for line in self.alternate_labels.toPlainText().splitlines() if line.strip())
        return self.display_name.text().strip(), labels, self.group.currentData()

    def save(self):
        if self.save_action(self):self.accept()

    def fail(self,message):
        self.error.setText(message);self.error.show()
        self.layout().activate()
        height=self.layout().totalHeightForWidth(self.width())
        self.resize(self.width(),max(self.minimumSizeHint().height(),height if height>0 else self.sizeHint().height()))
