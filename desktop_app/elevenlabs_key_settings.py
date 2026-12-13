"""Global ElevenLabs key controls. Network checks are delegated to the window's worker."""

from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget

from . import elevenlabs_credentials as credentials
from .style import settings_layout, settings_primary


class KeySettings(QWidget):
    def __init__(self, path, check, changed, can_edit, parent=None, *, notify):
        super().__init__(parent)
        self.path, self.changed, self.can_edit = path, changed, can_edit
        self.notify = notify
        self.has_key = False
        layout = settings_layout(QVBoxLayout(self), (0, 0, 0, 0), spacing=6)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setProperty('role', 'secondary')
        layout.addWidget(self.status)
        self.field = QLineEdit()
        self.field.setAccessibleName('Ключ API ElevenLabs')
        self.field.setPlaceholderText('Введите новый ключ')
        self.field.setMaxLength(credentials.MAX_KEY_LENGTH)
        self.field.setEchoMode(QLineEdit.EchoMode.Password)
        layout.addWidget(self.field)
        self.reveal = QCheckBox('Показать ключ')
        self.reveal.toggled.connect(self._reveal)
        layout.addWidget(self.reveal)
        row = QHBoxLayout()
        self.save = settings_primary(QPushButton('Сохранить ключ'))
        self.save.clicked.connect(self.save_pending_edit)
        self.field.textChanged.connect(lambda: self.save.setEnabled(self.has_pending_edit()))
        self.remove = QPushButton('Удалить ключ')
        self.remove.clicked.connect(self._remove)
        row.addWidget(self.save)
        row.addWidget(self.remove)
        layout.addLayout(row)
        self.check = QPushButton('Проверить подключение')
        self.check.setToolTip('Проверяет сохранённый ключ без синтеза речи')
        self.check.clicked.connect(check)
        self.refresh()

    def refresh(self):
        try:
            self.has_key = bool(credentials.effective_key(self.path))
            self.status.setText('Ключ настроен' if self.has_key else 'Ключ не настроен')
        except (OSError, ValueError):
            self.has_key = False
            self.status.setText('Не удалось прочитать ключ')
        self.field.setPlaceholderText('••••••••' if self.has_key else 'Введите новый ключ')
        self.save.setEnabled(self.has_pending_edit())
        self.remove.setEnabled(self.has_key)

    def _reveal(self, shown):
        if shown and not self.field.text():
            try:
                self.field.setText(credentials.effective_key(self.path))
            except (OSError, ValueError):
                self.notify('key', 'Не удалось прочитать ключ.', error=True)
        elif not shown and not self.field.isModified():
            self.field.clear()
        self.field.setEchoMode(QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password)

    def has_pending_edit(self):
        return self.field.isModified() and bool(self.field.text())

    def save_pending_edit(self):
        if not self.has_pending_edit():
            return True
        if not self.can_edit():
            self.notify('key', 'Дождитесь завершения текущей операции.')
            return False
        try:
            credentials.save_key(self.path, self.field.text())
        except ValueError:
            self.notify('key', 'Введите ключ без пробелов и управляющих символов.', error=True)
        except OSError:
            self.notify('key', 'Не удалось сохранить ключ в хранилище Windows.', error=True)
        else:
            self._saved('Ключ сохранён.')
            return True
        return False

    def _remove(self):
        if not self.can_edit():
            self.notify('key', 'Дождитесь завершения текущей операции.')
            return
        if QMessageBox.question(self, 'Удалить ключ ElevenLabs?',
                'ROKOVOX перестанет использовать этот ключ, включая ключ из .env.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if not self.can_edit():
            return
        try:
            credentials.remove_key(self.path)
        except OSError:
            self.notify('key', 'Не удалось удалить ключ из хранилища Windows.', error=True)
        else:
            self._saved('Ключ удалён.')

    def _saved(self, message):
        self.reveal.setChecked(False)
        self.field.clear()
        self.refresh()
        self.notify('key', message)
        self.changed()

    def show_check(self, status):
        self.notify('key', {
            'checking': 'Проверяем подключение…',
            'verified': 'Подключение подтверждено.',
            'rejected': 'ElevenLabs отклонил ключ или доступ к подписке.',
            'missing': 'Сохраните ключ для проверки.',
            'offline': 'Проверка отключена в офлайн-режиме.',
        }.get(status, 'Не удалось проверить подключение.'),
            error=status not in {'checking', 'verified', 'offline'})
