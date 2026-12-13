"""Dialogs for the editable fields of a game profile."""

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLineEdit

from .ui_language import add_labeled_row
from .style import settings_primary, settings_surface


class GameDetailsDialog(QDialog):
    def __init__(self, parent, *, name='', ocr_tag=None, tts_code=None):
        super().__init__(parent)
        self.setWindowTitle('Настройки игры' if name else 'Новая игра')
        self.name = QLineEdit(name)
        self.name.setMaxLength(80)
        self.ocr = QLineEdit(ocr_tag or '')
        self.ocr.setPlaceholderText('Например, en-US · пусто для языка Windows')
        self.tts = QLineEdit(tts_code or '')
        self.tts.setPlaceholderText('Например, en · пусто для автоопределения')
        for field in (self.ocr, self.tts):
            field.setMinimumWidth(300)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        settings_primary(buttons.button(QDialogButtonBox.StandardButton.Save)).setText('Сохранить')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QFormLayout(self)
        settings_surface(self, layout)
        add_labeled_row(layout, 'Название', self.name)
        add_labeled_row(layout, 'Язык распознавания', self.ocr)
        add_labeled_row(layout, 'Язык синтеза', self.tts)
        layout.addRow(buttons)
        self.name.setFocus()

    def details(self):
        return (self.name.text(), self.ocr.text().strip() or None, self.tts.text().strip().lower() or None)
