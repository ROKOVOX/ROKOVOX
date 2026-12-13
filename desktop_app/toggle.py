"""Compact accessible toggle for the existing Test Mode checkbox."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QCheckBox

from .style import TOKENS


class ToggleSwitch(QCheckBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(54, 30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def hitButton(self, position):
        return self.rect().contains(position)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        checked = self.isChecked()
        track = QColor(TOKENS["accent"] if checked else TOKENS["button"])
        enabled = self.isEnabled()
        if not enabled:
            track = QColor(TOKENS["surface"])
        edge = "text" if enabled and self.hasFocus() else "accent" if enabled and checked else "border"
        painter.setPen(QPen(QColor(TOKENS[edge]), 1))
        painter.setBrush(track)
        painter.drawRoundedRect(1, 2, 52, 26, 13, 13)
        painter.setPen(Qt.PenStyle.NoPen)
        knob = "accent_text" if checked else "text"
        painter.setBrush(QColor(TOKENS[knob if enabled else "muted"]))
        painter.drawEllipse(31 if checked else 5, 5, 20, 20)
        painter.end()
