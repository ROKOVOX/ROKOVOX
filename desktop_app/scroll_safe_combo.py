"""A combo box that leaves page scrolling to its parent while closed."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QComboBox, QStyle, QStyleOptionComboBox

from .style import TOKENS


class ScrollSafeComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                            QStyle.SubControl.SC_ComboBoxArrow, self)
        center = arrow.center()
        chevron = QPainterPath(QPointF(center.x() - 4, center.y() - 2))
        chevron.lineTo(center.x(), center.y() + 2)
        chevron.lineTo(center.x() + 4, center.y() - 2)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = QColor(TOKENS['text' if self.isEnabled() else 'muted'])
            painter.setPen(QPen(color, 1.6, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawPath(chevron)

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
        else:
            event.ignore()
