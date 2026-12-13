"""Appearance preferences only; separate from runtime config and voice data."""
import sys

from PySide6.QtCore import QSettings

from .build_info import read_build_info
from .paths import APP_ROOT, DATA, FROZEN, USER_ROOT
from .personal_store import ISOLATED_CHECKS


def theme_settings():
    if (USER_ROOT != APP_ROOT or read_build_info(APP_ROOT).get('mode') == 'CLEAN'
            or FROZEN and ISOLATED_CHECKS.intersection(sys.argv[1:])):
        settings = QSettings(str(DATA / 'appearance.ini'), QSettings.Format.IniFormat)
        settings.setFallbacksEnabled(False)
        return settings
    return QSettings('ROKOVOX','Appearance')


def load_theme(settings):
    value=settings.value('theme','light')
    return value if value in ('light','dark') else 'light'


def save_theme(settings,name):
    if name not in ('light','dark'):raise ValueError('invalid_theme')
    settings.setValue('theme',name);settings.sync()
    if settings.status()!=QSettings.Status.NoError:raise OSError('appearance_save_failed')
