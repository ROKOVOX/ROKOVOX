"""Russian labels for Qt-provided controls and app forms."""

from PySide6.QtCore import QLibraryInfo, Qt, QTranslator
from PySide6.QtWidgets import QLabel


class RussianQt(QTranslator):
    def translate(self, context, source_text, disambiguation=None, n=-1):
        if context == 'QPlatformTheme' and source_text == 'OK':
            return 'Подтвердить'
        # A null result keeps Qt's fallback to the original text.
        return super().translate(context, source_text, disambiguation, n) or None


def install_ui_language(app):
    if hasattr(app, '_rokovox_translation'):
        return
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    translator = RussianQt(app)
    translator.load('qtbase_ru', QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    app.installTranslator(translator)
    app._rokovox_translation = translator


def add_labeled_row(form, caption, control, *, wrap=False):
    label = QLabel(caption)
    label.setWordWrap(wrap)
    label.setBuddy(control)
    if not control.accessibleName():
        control.setAccessibleName(caption)
    form.addRow(label, control)
