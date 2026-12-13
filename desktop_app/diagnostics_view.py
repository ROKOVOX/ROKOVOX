"""Presentation of existing GUI events and saved session summaries."""

from datetime import datetime
from hashlib import sha256
import json
import math
import re

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QRadioButton, QVBoxLayout

from .diagnostic_export import linked, sanitize
from .style import settings_primary, settings_surface
from live_e2e.voice_profiles import VoiceProfile


class DiagnosticExportDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle('Экспорт диагностики')
        self.setObjectName('diagnosticExportOptions')
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        settings_surface(self, layout)
        self.safe = QRadioButton('Безопасный экспорт')
        self.private = QRadioButton('Полный локальный экспорт')
        for choice, description in (
                (self.safe, 'Очищенный журнал последней сессии. Подходит для передачи при разборе ошибок.'),
                (self.private, 'Полный доступный журнал выбранной сессии, включая распознанный текст '
                               'и назначения голосов. Архив содержит приватные данные и предназначен '
                               'для локального хранения.')):
            description_label = QLabel(description)
            description_label.setIndent(24)
            description_label.setWordWrap(True)
            description_label.setProperty('role', 'secondary')
            choice.setAccessibleDescription(description)
            option = QVBoxLayout()
            option.setSpacing(3)
            option.addWidget(choice)
            option.addWidget(description_label)
            layout.addLayout(option)
        self.safe.setChecked(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        proceed = settings_primary(buttons.addButton('Продолжить', QDialogButtonBox.ButtonRole.AcceptRole))
        proceed.setDefault(True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def latest_session(root):
    sessions = [path for path in root.iterdir() if path.is_dir() and not linked(path)] if root.exists() else []
    # Late checkpoint writes must not make an older session latest.
    return max(sessions, key=lambda path: (getattr(path.stat(), 'st_birthtime', path.stat().st_ctime), path.name),
               default=None)


def saved_summary(folder, name):
    path = folder / name
    try:
        if not linked(path):
            with path.open('rb') as stream:
                raw = stream.read(512 * 1024 + 1)
            if len(raw) <= 512 * 1024:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def json_for_display(item):
    private_keys = {'voice_id_sha256', 'config_summary', 'config_sha256', 'profile_sha256', 'voice_profile_sha256'}

    def omit_private_fields(value):
        if isinstance(value, dict):
            return {key: omit_private_fields(entry) for key, entry in value.items() if key not in private_keys}
        if isinstance(value, list):
            return [omit_private_fields(entry) for entry in value]
        return value

    return json.dumps(omit_private_fields(sanitize(item)), ensure_ascii=False)


def nonnegative_count(value):
    return value if type(value) is int and value >= 0 else None


def session_date(session_id):
    # The runtime names folders using local time, before adding the random suffix.
    if isinstance(session_id, str) and re.fullmatch(r'\d{8}-\d{6}-\d{6}-[a-f0-9]{8}', session_id):
        try:
            return datetime.strptime(session_id[:15], '%Y%m%d-%H%M%S').strftime('%d.%m.%Y %H:%M')
        except ValueError:
            pass
    return None


def saved_game_name(summary, profiles):
    metadata = summary.get('metadata')
    digest = metadata.get('voice_profile_sha256') if isinstance(metadata, dict) else None
    if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
        return None
    matches = []
    for profile, name in profiles:
        try:
            path = profile.voice_profile
            if linked(path) or linked(path.parent):
                continue
            with path.open('rb') as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024 or sha256(raw).hexdigest() != digest:
                continue
            VoiceProfile(json.loads(raw.decode('utf-8-sig'))).require_game(profile.game_id)
            matches.append(name)
        except (OSError, ValueError, TypeError, RecursionError):
            continue
    return matches[0] if len(matches) == 1 else None


class DiagnosticsView:
    def __init__(self, *, live=False):
        self.live = live
        self.session_id = self.game_name = self.date = None
        self.observed = False
        self.incomplete = False
        self.has_errors = False
        self.last_issue = None
        self.duration_s = self.accepted = None
        self.played = self.skipped = self.partial = None
        self.errors = None
        self.unknown_split = False

    def on_event(self, item):
        kind = item['kind']
        refresh = False
        if item.get('session_id') and not self.observed:
            self.observed = refresh = True
            self.session_id = item['session_id']
            self.date = session_date(self.session_id)
        elapsed = item.get('time_s')
        if self.live and type(elapsed) in (float, int) and 0 <= elapsed < math.inf:
            self.duration_s = max(self.duration_s or 0, int(elapsed))
        if item.get('diagnostic_warning') and not self.incomplete:
            self.incomplete = refresh = True
        if kind == 'scheduler':
            action = item.get('action')
            if action == 'playback_finished' and not (item.get('partial') or item.get('error')):
                self.played = (self.played or 0) + 1
                return True
            if action == 'skipped':
                self.skipped = self.skipped or 0
                self.partial = self.partial or 0
                if item.get('partially_played'):
                    self.partial += 1
                else:
                    self.skipped += 1
                return True
            return refresh
        if kind in ('finished', 'cue'):
            self.accepted = nonnegative_count(item.get('cues' if kind == 'finished' else 'number'))
            return True
        if kind == 'scheduler_summary':
            self.apply_scheduler_summary(item)
            return True
        if kind == 'diagnostic_summary':
            self.apply_diagnostic_summary(item)
            return True
        if kind in ('error', 'session_failed') or kind == 'tts_recovery' and item.get('status') in ('failure', 'manual_action_required'):
            self.has_errors = True
            self.last_issue = ('Возникла ошибка во время сессии.' if kind != 'tts_recovery'
                               else 'Зафиксирован сбой подключения или озвучивания.')
            return True
        return refresh

    def apply_diagnostic_summary(self, summary):
        if not summary:
            return
        self.observed = True
        self.incomplete |= bool(summary.get('complete') is False or summary.get('history_truncated')
                                or summary.get('warning') or summary.get('dropped_events'))
        self.has_errors |= bool(summary.get('recent_errors'))
        final = summary.get('final_state')
        if isinstance(final, dict):
            elapsed = final.get('time_s')
            if type(elapsed) in (float, int) and 0 <= elapsed < math.inf:
                self.duration_s = int(elapsed)
            if (accepted := nonnegative_count(final.get('cues'))) is not None:
                self.accepted = accepted

    def apply_scheduler_summary(self, summary):
        self.played = nonnegative_count(summary.get('played'))
        self.errors = nonnegative_count(summary.get('errors'))
        self.observed |= self.played is not None or self.errors is not None
        self.has_errors |= bool(self.errors)
        reasons = summary.get('skips')
        if not isinstance(reasons, dict) or any(nonnegative_count(value) is None for value in reasons.values()):
            return
        total = sum(reasons.values())
        skipped, partial = self.skipped or 0, self.partial or 0
        if self.live and skipped + partial == total:
            self.skipped, self.partial = skipped, partial
        elif not (reasons.get('npc_handoff_to_p0') or reasons.get('session_stop')):
            self.partial = reasons.get('tts_failed_partial', 0)
            self.skipped = total - self.partial
        else:
            self.skipped = self.partial = None
            self.unknown_split = True
