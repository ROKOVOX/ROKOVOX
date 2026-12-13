"""Small layout helpers shared by settings and diagnostics."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QBoxLayout, QListWidget, QSizePolicy, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QWidget)

from .style import TOKENS


class LiveStatusGrid(QWidget):
    """Reserve one card height for each window width, independent of status."""

    def __init__(self, layout):
        super().__init__()
        layout.setContentsMargins(0, 0, 0, 0)
        self.setLayout(layout)
        self.setFixedHeight(105)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        height = 96 if event.size().width() >= 900 else 105
        if self.height() != height:
            self.setFixedHeight(height)


class CompactActionRow(QWidget):
    """Keep controls at their natural width and stack them when needed."""

    def __init__(self, *controls, flexible=None):
        super().__init__()
        self.controls = controls
        self.flexible = flexible
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(6)
        for control in controls:
            self.row.addWidget(control, alignment=Qt.Alignment() if control is flexible else Qt.AlignmentFlag.AlignLeft)
        self.row.addStretch()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        widths = sum(control.minimumWidth() if control is self.flexible else
                     min(control.sizeHint().width(), control.maximumWidth()) for control in self.controls)
        horizontal = widths + self.row.spacing() * (len(self.controls) - 1) <= self.width()
        direction = QBoxLayout.Direction.LeftToRight if horizontal else QBoxLayout.Direction.TopToBottom
        if self.row.direction() != direction:
            self.row.setDirection(direction)
            self.updateGeometry()


class _NavigationItem(QStyledItemDelegate):
    def paint(self, painter, option, index):
        navigation = self.parent()
        option = QStyleOptionViewItem(option)
        option.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, option, index)
        if navigation.keyboard_focus and navigation.hasFocus() and index == navigation.currentIndex():
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(TOKENS['accent_text']), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(option.rect).adjusted(2, 2, -2, -2), 7, 7)
            painter.restore()


class SettingsNavigation(QListWidget):
    def __init__(self):
        super().__init__()
        self.keyboard_focus = False
        self.setItemDelegate(_NavigationItem(self))

    def _set_keyboard_focus(self, enabled):
        if enabled != self.keyboard_focus:
            self.keyboard_focus = enabled
            self.viewport().update()

    def focusInEvent(self, event):
        self._set_keyboard_focus(event.reason() in (Qt.FocusReason.TabFocusReason,
                                                   Qt.FocusReason.BacktabFocusReason,
                                                   Qt.FocusReason.ShortcutFocusReason))
        super().focusInEvent(event)

    def mousePressEvent(self, event):
        self._set_keyboard_focus(False)
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        previous = self.currentIndex()
        super().keyPressEvent(event)
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End,
                           Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) or self.currentIndex() != previous:
            self._set_keyboard_focus(True)
