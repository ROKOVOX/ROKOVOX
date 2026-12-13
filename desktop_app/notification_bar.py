"""Compact feedback shared by the main window and modal voice pickers."""

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from .character_cards import ElidedLabel


class NotificationBar(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.label = ElidedLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setObjectName('notificationText')
        self.label.setProperty('role', 'status')
        self.label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(self.label, 1)
        self.timer = QTimer(self, singleShot=True, interval=5000)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._expire)
        self._message = ''
        self._issues = {}
        self._render()
        self.label.ensurePolished()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.label.fontMetrics().lineSpacing() + 2)

    def show_message(self, message):
        self._message = message
        if message:
            self.timer.start()
        else:
            self.timer.stop()
        self._render()

    def set_issue(self, key, message):
        if self._issues.get(key, '') == message:
            return
        self._issues.pop(key, None)
        if message:
            self._issues[key] = message
        self._render()

    def clear_message(self, message):
        if self._message == message:
            self._expire()

    def _expire(self):
        self.show_message('')

    def _render(self):
        keys = ('session', *reversed(self._issues))
        messages = list(dict.fromkeys(self._issues[key] for key in keys if key in self._issues))
        if len(messages) > 1:
            text = f'Ошибок: {len(messages)} · ' + ' · '.join(messages)
        else:
            text = messages[0] if messages else self._message
        self.label.setProperty('tone', 'error' if messages else 'muted')
        self.label.style().unpolish(self.label)
        self.label.style().polish(self.label)
        self.label.setFullText(text)
