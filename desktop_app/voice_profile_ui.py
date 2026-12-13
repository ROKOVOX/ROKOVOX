"""Small local cast import/export actions; no accounts, providers or speaker edits."""
import copy
from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog,QDialogButtonBox,QVBoxLayout,QLabel,
                              QPlainTextEdit,QFileDialog,QMessageBox)

from live_e2e.voice_profiles import VoiceProfile
from live_e2e.registry import CharacterRegistry
from live_e2e.profile_activation import fingerprint

from .character_management import card_name
from .scroll_safe_combo import ScrollSafeComboBox
from .style import settings_primary, settings_surface
from . import profile_components, config_storage
from .cache_transfer import _json, _decode


def snapshot(path,*,allow_missing=False,game_id=None):
    before=fingerprint(path)
    if before=='missing' and not allow_missing:raise FileNotFoundError('Profile missing')
    profile=VoiceProfile.empty(game_id) if before=='missing' else VoiceProfile.load(path,game_id=game_id)
    if fingerprint(path)!=before:raise FileExistsError('Profile changed')
    return profile,before


def duplicate_voices(profile):
    voices={}
    for key,entry in profile.data['assignments'].items():
        voices.setdefault(entry['primary_voice_id'],[]).append(key)
    return {voice:keys for voice,keys in voices.items() if len(keys)>1}


def exchange_document(profile, registry):
    proofs = profile_components.identities(registry)
    return dict(version=2, profile=profile.data,
                identities={key: proofs[key] for key in profile.data['assignments'] if key in proofs})


def read_exchange(source, registry):
    with source.open('rb') as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024:
        raise ValueError('Voice document exceeds the limit')
    document = _decode(raw)
    if set(document) != {'version', 'profile', 'identities'} or type(document['version']) is not int or document['version'] != 2:
        raise ValueError('Voice import requires identity evidence')
    profile = VoiceProfile(document['profile']).require_game(registry.game_id)
    identities = document['identities']
    if not isinstance(identities, dict) or identities.keys() - profile.data['assignments'].keys():
        raise ValueError('Invalid identity inventory')
    local = profile_components.identities(registry)
    if any(not local.get(key) or identities.get(key) != local[key] for key in profile.data['assignments']):
        raise ValueError('Character identity could not be verified')
    return profile, sha256(raw).hexdigest()


def preview(current,incoming,catalog):
    incoming.require_game(catalog.game_id)
    current.require_game(catalog.game_id)
    assigned=incoming.data['assignments']
    known=[key for key,entry in assigned.items() if key in catalog.characters and
           entry.get('identity_status','confirmed')=='confirmed']
    merged=copy.deepcopy(incoming.data)
    merged['assignments']={**current.data['assignments'],**assigned}
    return dict(display_name=incoming.data['display_name'],total=len(assigned),known=known,
                names={key: card_name(catalog, key, key) for key in catalog.characters},
                pending=[key for key in assigned if key not in known],
                overwritten=len(set(current.data['assignments']) & set(assigned)),
                removed_by_replace=len(set(current.data['assignments'])-set(assigned)),
                duplicates=duplicate_voices(incoming),merge_duplicates=duplicate_voices(VoiceProfile(merged)))


class ImportProfileDialog(QDialog):
    def __init__(self,info,parent=None):
        super().__init__(parent)
        self.setWindowTitle('Импорт голосовых назначений')
        self.resize(570,390)
        layout=QVBoxLayout(self)
        settings_surface(self, layout)
        label=QLabel(info['display_name']);label.setTextFormat(Qt.TextFormat.PlainText)
        label.setProperty('role', 'section')
        layout.addWidget(label)
        names=lambda keys:', '.join(info['names'].get(key, key) for key in keys)
        lines=[f"Назначений: {info['total']}",
               f"Известные персонажи ({len(info['known'])}): "+names(info['known']),
               f"Ожидают подтверждения ({len(info['pending'])}): "+names(info['pending']),
               f"Совпадающих назначений для замены: {info['overwritten']}",
               f"Будет удалено только при замене: {info['removed_by_replace']}"]
        for key,label in [('merge_duplicates','при объединении'),('duplicates','при замене')]:
            if info[key]:
                lines.append('ВНИМАНИЕ: одинаковые основные Voice ID '+label+':')
                lines.extend(f"{voice}: {names(keys)}" for voice,keys in info[key].items())
        lines.extend(['Неизвестные персонажи останутся неподтверждёнными.',
                      'Несохранённые поля голосов будут заменены. Изменения применятся при следующем запуске озвучки.'])
        self.details=QPlainTextEdit('\n\n'.join(lines));self.details.setReadOnly(True)
        self.details.setAccessibleName('Сводка импорта набора голосов')
        self.details.setTabChangesFocus(True)
        layout.addWidget(self.details)
        self.mode=ScrollSafeComboBox()
        self.mode.addItem('Объединить — сохранить остальные назначения','merge')
        self.mode.addItem('Заменить — использовать только импортированный набор','replace')
        layout.addWidget(self.mode)
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Ok|QDialogButtonBox.StandardButton.Cancel)
        settings_primary(buttons.button(QDialogButtonBox.StandardButton.Ok)).setText('Импортировать')
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText('Отмена')
        buttons.accepted.connect(self.accept);buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class VoiceProfileActions:
    def _choose_profile_mode(self,info):
        dialog=ImportProfileDialog(info,self)
        return dialog.mode.currentData() if dialog.exec()==QDialog.DialogCode.Accepted else None

    def _profile_running(self):
        return bool(self.session and self.session.isRunning())

    def _profile_error(self,conflict=False):
        self._notify_action('voice_profile',
            'Файл изменился. Откройте импорт/экспорт заново.' if conflict else
                              'Не удалось обработать назначения. Проверьте игру и персонажей. Для импорта нужен JSON, экспортированный с подтверждением идентичности.', error=True)

    def _refresh_profile_cards(self):
        self._populate_cast_cards()
        self.tabs.setCurrentWidget(self.character_page)

    def import_voice_profile(self):
        if self._profile_running():return
        path,_=QFileDialog.getOpenFileName(self,'Импорт голосовых назначений','','JSON (*.json)')
        if not path:return
        try:
            source=Path(path)
            target=self.registry._profile_path
            if source.resolve()==target.resolve():
                raise ValueError('Choose a separate import file')
            current,target_digest=snapshot(target,allow_missing=True,game_id=self.registry.game_id)
            catalog_digest=fingerprint(self.registry.path)
            catalog=CharacterRegistry(context=self.registry.context)
            incoming,source_digest=read_exchange(source,catalog)
            current=catalog.with_review_assignments(catalog.migrate_local_cast(current))
            info=preview(current,incoming,catalog)
            mode=self._choose_profile_mode(info)
            if mode is None:return
            if mode not in ('merge','replace'):raise ValueError('Invalid import mode')
            if self._profile_running():return
            data=copy.deepcopy(incoming.data)
            if mode=='merge':
                data['assignments']={**copy.deepcopy(current.data['assignments']),**data['assignments']}
            profile=VoiceProfile(data)
            refreshed=CharacterRegistry(context=self.registry.context)
            if (fingerprint(source)!=source_digest or fingerprint(target)!=target_digest or
                    fingerprint(self.registry.path)!=catalog_digest or
                    profile_components.identities(refreshed)!=profile_components.identities(catalog)):
                raise FileExistsError('Import conflict')
            profile.save(target,expected_sha256=None if target_digest=='missing' else target_digest)
            self.registry=catalog.use_profile(profile,target)
            self._refresh_profile_cards()
            self._notify_action('voice_profile', 'Набор голосов импортирован. Применится при следующем запуске озвучки.')
        except FileExistsError:self._profile_error(conflict=True)
        except (OSError,ValueError,TypeError,KeyError,AttributeError):self._profile_error()

    def export_voice_profile(self):
        try:
            profile,source_digest=snapshot(self.registry._profile_path, game_id=self.registry.game_id)
            profile=self.registry.with_review_assignments(profile)
            path,_=QFileDialog.getSaveFileName(self,'Экспорт голосовых назначений','voice-assignments.json',
                'JSON (*.json)',options=QFileDialog.Option.DontConfirmOverwrite)
            if not path:return
            target=Path(path)
            if not target.suffix:target=target.with_suffix('.json')
            if target.suffix.lower()!='.json':raise ValueError('JSON output required')
            from .session import CONFIG
            from live_e2e.speaker_review import FILENAME
            if target.resolve() in (self.registry.path.resolve(),self.registry._profile_path.resolve(),CONFIG.resolve(),
                                    self.registry.path.with_name(FILENAME).resolve()):
                raise ValueError('Cannot export over active user data')
            if target.resolve().is_relative_to(self.registry.context.root.resolve()):
                raise ValueError('Choose an export destination outside the game')
            destination_digest=fingerprint(target)
            if destination_digest!='missing':
                box=QMessageBox(self)
                box.setWindowTitle('Экспорт голосовых назначений')
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setText('Заменить существующий файл?\n'+str(target))
                box.setStandardButtons(QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
                box.setDefaultButton(QMessageBox.StandardButton.No)
                if box.exec()!=QMessageBox.StandardButton.Yes:return
            if fingerprint(self.registry._profile_path)!=source_digest or fingerprint(target)!=destination_digest:
                raise FileExistsError('Export conflict')
            document = exchange_document(profile, self.registry)
            profile_components.private_text_check(document)
            if destination_digest != 'missing':
                config_storage._atomic_replace(target.with_name(target.stem+'.backup.json'), target.read_bytes())
            config_storage._atomic_replace(target, _json(document))
            message = 'Сохранённый набор голосов экспортирован.'
            if duplicate_voices(profile):
                message += ' Повторяющиеся Voice ID сохранены.'
            self._notify_action('voice_profile', message)
        except FileExistsError:self._profile_error(conflict=True)
        except (OSError,ValueError,TypeError,KeyError,AttributeError):self._profile_error()
