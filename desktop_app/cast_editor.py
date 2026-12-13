"""Profile editor projection, independent from runtime speaker admission."""
import copy
import hashlib
from live_e2e.voice_profiles import VoiceProfile
from live_e2e.registry import CharacterRegistry
from live_e2e.dialogue_focus import trusted_named
from .scroll_safe_combo import ScrollSafeComboBox as CastStatusCombo


def editor_rows(registry):
    assignments=registry._profile.data['assignments'] if hasattr(registry,'_profile') else {}
    rows=[]
    for key in dict.fromkeys((*assignments,*registry.characters)):
        entry=assignments.get(key,{})
        catalog=registry.characters.get(key,{})
        legacy=not hasattr(registry,'_profile')
        primary=entry.get('primary_voice_id') if not legacy else catalog.get('voice_id')
        label=entry.get('label',catalog.get('display_name',key)) if not legacy else catalog.get('voice_name')
        provisional=entry.get('identity_status')=='provisional'
        recognized=trusted_named(registry,key) and not provisional
        rows.append(dict(id=key,display_name=entry.get('label') or catalog.get('display_name',key),
            voice_name=label or '',voice_id=primary or '',backup_voice_id=entry.get('backup_voice_id') or '',
            voice_status=entry.get('voice_status','primary') if primary else catalog.get('voice_status','unassigned') if legacy else 'unassigned',
            recognized=recognized,recognition=('Личность предварительная' if provisional else
                'Имя распознаётся по каталогу' if recognized else 'Ожидает подтверждения имени'),
            casting_status=entry.get('status','legacy' if legacy else 'unassigned'),
            assigned=bool(primary),notes=('Голос выбран; runtime-распознавание имени ещё не подтверждено.' if primary and not recognized else
                'Выбранный голос доступен при подтверждённой метке говорящего.' if primary else 'Голос не назначен.')))
    return rows


def save_editor(registry,fields,backups,initial):
    if hasattr(registry,'_profile_path'):
        path=registry._profile_path
        digest=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        if digest!=registry._profile_digest:raise FileExistsError('Набор голосов изменился; откройте его заново.')
    changed={key for key,(name,vid,status) in fields.items() if
        (name.text().strip(),vid.text().strip(),backups[key].text().strip(),status.currentText())!=initial[key]}
    if not changed:return False
    if not hasattr(registry,'_profile_path'):
        for key in changed:
            name,vid,status=fields[key]
            registry.characters[key].update(voice_name=name.text().strip() or None,
                voice_id=vid.text().strip() or None,voice_status=status.currentText())
        registry.save()
        return True
    data=copy.deepcopy(registry._profile.data)
    for key in changed:
        name,vid,status=fields[key]
        primary=vid.text().strip();backup=backups[key].text().strip()
        if not primary:
            if backup:raise ValueError('Сначала укажите основной Voice ID; резервный не используется автоматически.')
            data['assignments'].pop(key,None)
            continue
        selected=status.currentText()
        if selected in {'uncast','unassigned'}:
            if not initial[key][1] and selected==initial[key][3]:selected='primary'
            else:raise ValueError('Для выбранного голоса укажите статус primary, temporary, backup или generic.')
        entry=data['assignments'].setdefault(key,dict(status='approved'))
        entry.update(primary_voice_id=primary,label=name.text().strip() or key)
        if backup:entry['backup_voice_id']=backup
        else:entry.pop('backup_voice_id',None)
        # Preserve absent defaults and all untouched provisional metadata exactly.
        if selected!=entry.get('voice_status','primary'):
            entry['voice_status']=selected
    profile=VoiceProfile(data)
    profile.save(registry._profile_path,expected_sha256=registry._profile_digest)
    registry.use_profile(profile,registry._profile_path)
    return True


def save_primary_voice(registry,character_id,voice_id):
    """Single-field UI edit: preserve every other profile value verbatim.

    Reuse VoiceProfile validation, conflict fencing and atomic replacement.
    The general editor adapter intentionally normalizes labels/backup fields;
    this dialog must not normalize values the user cannot edit.
    """
    path=registry._profile_path
    digest=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    if digest!=registry._profile_digest:raise FileExistsError('Voice profile changed')
    data=copy.deepcopy(registry._profile.data)
    entry=data['assignments'].get(character_id)
    if entry is not None:
        if entry['primary_voice_id']==voice_id:return False
        entry['primary_voice_id']=voice_id
    else:
        if not voice_id:return False
        data['assignments'][character_id]=dict(primary_voice_id=voice_id,status='approved')
    profile=VoiceProfile(data)
    profile.save(path,expected_sha256=registry._profile_digest)
    registry.use_profile(profile,path)
    return True
