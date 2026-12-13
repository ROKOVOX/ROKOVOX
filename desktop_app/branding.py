"""One local icon path for source and PyInstaller resource layouts."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication

from .paths import RESOURCES
from .style import TOKENS


def app_icon():
    return QIcon(str(RESOURCES/'branding'/'rokovox-feather.ico'))


def apply_app_icon(app):
    icon=app_icon()
    app.setWindowIcon(icon)
    return icon


def gamepad_icon(size, *, color='text'):
    ratio = QApplication.primaryScreen().devicePixelRatio()
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 24, size / 24)
    painter.setPen(QPen(QColor(TOKENS[color]), 1.8, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    outline = QPainterPath()
    outline.moveTo(7, 6)
    outline.lineTo(17, 6)
    outline.cubicTo(20, 6, 21, 8, 21.5, 11)
    outline.lineTo(22.5, 16)
    outline.cubicTo(23, 19, 20.5, 20.5, 18.5, 18.5)
    outline.lineTo(16, 16)
    outline.lineTo(8, 16)
    outline.lineTo(5.5, 18.5)
    outline.cubicTo(3.5, 20.5, 1, 19, 1.5, 16)
    outline.lineTo(2.5, 11)
    outline.cubicTo(3, 8, 4, 6, 7, 6)
    outline.closeSubpath()
    painter.drawPath(outline)
    painter.drawLine(5, 11, 9, 11)
    painter.drawLine(7, 9, 7, 13)
    painter.drawPoint(16, 10)
    painter.drawPoint(18, 12)
    painter.end()
    return QIcon(pixmap)
