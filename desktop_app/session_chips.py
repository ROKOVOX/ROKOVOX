"""Compact read-only summary of the selected or running session."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPalette
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from live_e2e.character_scope import ScopeMode
from .character_cards import ElidedLabel


VOICE_SCOPE_LABELS = {
    ScopeMode.LEADS_ONLY: 'Главные герои',
    ScopeMode.NAMED_CHARACTERS: 'Основные персонажи',
    ScopeMode.ALL_NAMED_CHARACTERS: 'Именованные персонажи',
    ScopeMode.ALL_CHARACTERS: 'Все персонажи',
}


class SessionChip(ElidedLabel):
    def __init__(self, *, tag=False):
        super().__init__()
        self.tag = tag
        self.setProperty('role', 'sessionParameter')
        self.setProperty('tagIcon', tag)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setIndent(0)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(26)

    def set_value(self, text):
        self.ensurePolished()
        padding = self.width() - self.contentsRect().width()
        self.setFixedWidth(min(420, self.fontMetrics().horizontalAdvance(text) + padding + 2))
        self.setFullText(text)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.tag:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            painter.translate(9, (self.height() - 12) / 2)
            outline = QPainterPath(QPointF(1, 1))
            for point in (QPointF(6, 1), QPointF(12, 7), QPointF(7, 12), QPointF(1, 6)):
                outline.lineTo(point)
            outline.closeSubpath()
            painter.drawPath(outline)
            painter.drawEllipse(QPointF(4, 4), 0.8, 0.8)
            painter.end()


class SessionChips(QWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName('Параметры сессии')
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.labels = {key: SessionChip(tag=key == 'tag') for key in ('mode', 'scope', 'tag')}
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(6)
        self.row = QHBoxLayout()
        self.row.setSpacing(6)
        for chip in self.labels.values():
            self.row.addWidget(chip)
        self.row.addStretch()
        self.column.addLayout(self.row)
        self._tag_wrapped = False
        self.setFixedHeight(self.labels['mode'].height())

    def set_values(self, mode, scope, tag):
        self.labels['mode'].set_value(mode)
        self.labels['scope'].set_value(scope)
        chip = self.labels['tag']
        chip.set_value(tag or '')
        chip.setVisible(bool(tag))
        if tag:
            chip.setAccessibleName(f'Активный тег кеша: {tag}')
        self._place_tag()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_tag()

    def _place_tag(self):
        tag = self.labels['tag']
        width = sum(chip.width() for chip in self.labels.values()) + 2 * self.row.spacing()
        wrapped = not tag.isHidden() and width > self.width()
        if wrapped == self._tag_wrapped:
            return
        self._tag_wrapped = wrapped
        if wrapped:
            self.row.removeWidget(tag)
            self.column.addWidget(tag, alignment=Qt.AlignmentFlag.AlignLeft)
        else:
            self.column.removeWidget(tag)
            self.row.insertWidget(2, tag)
        height = tag.height()
        self.setFixedHeight(2 * height + self.column.spacing() if wrapped else height)
