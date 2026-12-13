"""Explicit CLEAN/PERSONAL packaging. Preflight by default; never launch the EXE."""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import importlib.metadata
import json
import marshal
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import wave
import zipfile

if __package__:
    from . import release_privacy as privacy
    from .windows_version import snapshot_version
else:
    import release_privacy as privacy
    from windows_version import snapshot_version

SECRET = privacy.SECRET
SENSITIVE = privacy.SENSITIVE
ReleaseError = privacy.ReleaseError
fail = privacy.fail
check_content = privacy.check_content

ROOT=Path(__file__).resolve().parents[1]
EXCLUDED_RUNTIME_FILES = frozenset({'qt6virtualkeyboard.dll', 'qtvirtualkeyboardplugin.dll'})
CLEAN_FFMPEG_ROOT = Path('dist/BL-056E')
CLEAN_FFMPEG_SHA256 = '58866b2215c059c407c00b776b95ce47775ef4ca22cdba0db74cf40da0ac77ea'
CLEAN_FFMPEG_SOURCE = 'ffmpeg-9.1-win64-corresponding-source.zip'
CLEAN_FFMPEG_SOURCE_SHA256 = 'bd6d4b634bd43f1bb49e7120bb99e9ad15c633624d6b850d1800bf1e4aee994c'
DATA_FILES=('config.json','characters.json','voice-profile.json','subtitle-profile.json',
            'dialogue-scheduler.json','npc-voice-pools.json')
PERSONAL_DATA_DEFAULTS={
    'data/characters.json':'config-templates/characters.json',
    'data/voice-profile.json':'packaging/clean/voice-profile.json',
}
CLEAN_INPUTS={
    'data/config.json':'config-templates/desktop-config.json',
    'data/dialogue-scheduler.json':'config-templates/dialogue-scheduler.json',
    **{'data/'+n:'packaging/clean/'+n for n in ('subtitle-profile.json','npc-voice-pools.json')},
    '.env.example':'packaging/clean/.env.example','README.txt':'packaging/PORTABLE_README.txt'}
CLEAN_INPUTS.update({
    'licenses/ROKOVOX-LICENSE.txt': 'LICENSE',
    'licenses/ROKOVOX-NOTICE.txt': 'NOTICE',
    'licenses/FFmpeg-build.txt': 'packaging/clean/licenses/FFmpeg-build.txt',
    'licenses/FFmpeg-upstream.md': 'packaging/clean/licenses/FFmpeg-upstream.md',
    'licenses/RubberBand-GPL-2.0.txt': 'packaging/clean/licenses/RubberBand-GPL-2.0.txt',
    'licenses/GCC-Runtime-Exception.txt': 'packaging/clean/licenses/GCC-Runtime-Exception.txt',
    'licenses/MinGW-w64-CRT-COPYING.txt': 'packaging/clean/licenses/MinGW-w64-CRT-COPYING.txt',
    'licenses/MinGW-w64-runtime.txt': 'packaging/clean/licenses/MinGW-w64-runtime.txt',
    'licenses/MinGW-w64.txt': 'packaging/clean/licenses/MinGW-w64.txt',
    'licenses/Winpthreads-COPYING.txt': 'packaging/clean/licenses/Winpthreads-COPYING.txt',
    'licenses/numpy-LICENSE.txt': 'packaging/clean/licenses/numpy-LICENSE.txt',
    'licenses/pillow-LICENSE.txt': 'packaging/clean/licenses/pillow-LICENSE.txt',
    'licenses/PDFium-LICENSE.txt': 'packaging/clean/licenses/PDFium-LICENSE.txt',
    'licenses/PDFium-AUTHORS.txt': 'packaging/clean/licenses/PDFium-AUTHORS.txt',
    'licenses/Chromium-LICENSE.txt': 'packaging/clean/licenses/Chromium-LICENSE.txt',
    'licenses/Mesa-11.2.2-COPYING.txt': 'packaging/clean/licenses/Mesa-11.2.2-COPYING.txt',
    'licenses/LLVM-3.6.2-LICENSE.txt': 'packaging/clean/licenses/LLVM-3.6.2-LICENSE.txt',
    'licenses/GPL-3.0.txt': 'packaging/clean/licenses/GPL-3.0.txt',
    'licenses/LGPL-3.0.txt': 'packaging/clean/licenses/LGPL-3.0.txt',
    'licenses/OpenSSL-3.5.8.txt': 'packaging/clean/licenses/OpenSSL-3.5.8.txt',
    'licenses/PortAudio.txt': 'packaging/clean/licenses/PortAudio.txt',
    'licenses/Python-3.12.14.txt': 'packaging/clean/licenses/Python-3.12.14.txt',
    'licenses/Python-wheels.txt': 'packaging/clean/licenses/Python-wheels.txt',
    'licenses/PyWinRT-3.2.1.txt': 'packaging/clean/licenses/PyWinRT-3.2.1.txt',
    'licenses/THIRD-PARTY-NOTICES.md': 'packaging/clean/licenses/THIRD-PARTY-NOTICES.md',
})
RESOURCES={Path(name).name:source for name,source in CLEAN_INPUTS.items() if name.startswith('data/')}
PERSONAL_RESOURCES={
    **RESOURCES,
    **{Path(name).name:source for name,source in PERSONAL_DATA_DEFAULTS.items()},
    'game-profiles/gtavi.json':'resources/game-profiles/gtavi.json',
}
# Approved neutral bytes. Review intentional changes to public seeds before
# updating these hashes, including changes to device/app settings or artwork.
NEUTRAL_SHA256 = {
    'LICENSE': 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30',
    'NOTICE': 'e8033f974d21de6f9952068347f691f0b071452955754b4f6768bcc5b91aaac0',
    'resources/game-profiles/gtavi.json': 'b8090f1ad00ab3f874e31c4608eff0d16397cde5c773ce88ed9b3bfabc562f25',
    'config-templates/desktop-config.json': 'b0e27b822a85e1240ce6555fb9cec9e4d60f0fc781083bed49ee5a01f2d751c4',
    'config-templates/characters.json': '6219830f7c4e8eeea09a7dfdeb79927adb20ab5518fe996d18c102dba514704e',
    'config-templates/dialogue-scheduler.json': 'a497d1f1e12bafd70441f1b38f2c1c45241f79e0a3f98b004a19ac5643240d78',
    'packaging/clean/subtitle-profile.json': '7040373a6dcf53982d79850d5ed06279c3a802d3bc5914232efa1f8d9aacaf25',
    'packaging/clean/voice-profile.json': '3b081467426e1bba95fb0f7ce9b9c33d387a7fc2201f955b8461b070705ce083',
    'packaging/clean/npc-voice-pools.json': 'f6399d4c0f1ebcc5e67fd0908218d6d61a6b5cc78d8927235eedf6dd1d7d42c6',
    'packaging/clean/.env.example': '04950fb956fc8dcdccd832772fc2fdd4137b55d0ced6435db267095ee816e6c3',
    'packaging/PORTABLE_README.txt': '98eaddbf1250b65c838ffef164e7489d3754f084980cb670a8623e82f79ec99b',
    'packaging/clean/licenses/FFmpeg-build.txt': 'c405627e299e40410d1273a58e8e8bd978fa54b613e3f8dfde1a79f93e994ff5',
    'packaging/clean/licenses/FFmpeg-upstream.md': 'e6dc72d5665a1ebd6dcc841de59278dad4ca77ecc47b03f1064a55c3e9ea8bb8',
    'packaging/clean/licenses/RubberBand-GPL-2.0.txt': 'cedd4c1885d75991bf1077cc6e33359103cf04fbc996f20d30ab043d5fc5fcc5',
    'packaging/clean/licenses/GCC-Runtime-Exception.txt': '9d6b43ce4d8de0c878bf16b54d8e7a10d9bd42b75178153e3af6a815bdc90f74',
    'packaging/clean/licenses/MinGW-w64-CRT-COPYING.txt': '99a69660981156c21336fdb5661f89341b013c94e4bf9e1c7467b4745718397f',
    'packaging/clean/licenses/MinGW-w64-runtime.txt': '1db8da07b436c68833c0673ffee3d9fcb2526047f3820b81661865dfedc79a1f',
    'packaging/clean/licenses/MinGW-w64.txt': 'f38e6194bd3bfa1b654f118e5acefe0aead437bbe669eee43957ccc65a7127f1',
    'packaging/clean/licenses/Winpthreads-COPYING.txt': '63263614cdd29f2f93cba85e992f041b31f9fc7b4033692f31269489a8a1b177',
    'packaging/clean/licenses/numpy-LICENSE.txt': '14256cc3a2c9d32ac284da96b937feb44f72dd90bee2317ac3020166846ad99d',
    'packaging/clean/licenses/pillow-LICENSE.txt': '988ffe8ab3480b0f4e9a0ab2702bffd73d9fb6b47198043fb3ba101a62fac236',
    'packaging/clean/licenses/PDFium-LICENSE.txt': '1fe9dea718fbd75cf149adaf4d8a22a4335604d964ddb76d1b45383dec8668c9',
    'packaging/clean/licenses/PDFium-AUTHORS.txt': '57b11cf4d954df8d6aa13507db27072c1d74525e11cc6911b4729561775be792',
    'packaging/clean/licenses/Chromium-LICENSE.txt': '368cca1106be99d39ecd32a38d8305585d802a475effb66380b91ffc9bcf709b',
    'packaging/clean/licenses/Mesa-11.2.2-COPYING.txt': 'e8800bd573e8f844a5b87cf43cc4d55767314b4e95a6092cf26ce9c6ed00b877',
    'packaging/clean/licenses/LLVM-3.6.2-LICENSE.txt': 'e3bc36440fc927c62d5cc24efeefe225a14d4e34ffeb0c92e430625cce9ee444',
    'packaging/clean/licenses/GPL-3.0.txt': '8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903',
    'packaging/clean/licenses/LGPL-3.0.txt': 'da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768',
    'packaging/clean/licenses/OpenSSL-3.5.8.txt': '7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a',
    'packaging/clean/licenses/PortAudio.txt': 'ec52a1952d701f94e5135719a47376da4ee0b4a0201f1cafb49f61db6480ac3d',
    'packaging/clean/licenses/Python-3.12.14.txt': '886a0ead2d89030ee62dbff52b04e47ab91998341295bb9c56fb952b4e081c7a',
    'packaging/clean/licenses/Python-wheels.txt': '2d53c5067e4338615e69366663413ef5aae8fb63e3de5eed7f2e7234e68c58cf',
    'packaging/clean/licenses/PyWinRT-3.2.1.txt': '6e898069e8b3c6d8d23dc70ac7067cc2b7c9db14c36df873026758db82c0891d',
    'packaging/clean/licenses/THIRD-PARTY-NOTICES.md': 'd2540f8e5422a084715de870f02a50a1bf5c6606ed82e0bf5937e880cffdd36c',
}


def no_links(path):
    """Reject symlinks/junctions before resolution hides their provenance."""
    path=Path(os.path.abspath(path))
    for node in (path,*path.parents):
        if node.is_symlink() or (node.exists() and getattr(node.lstat(),'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT):
            fail('linked_path_not_allowed')
    return path


def files(root):
    no_links(root)
    result=[]
    for path in sorted(Path(root).rglob('*')):
        no_links(path)
        if path.is_file():result.append(path)
        elif not path.is_dir():fail('non_regular_file')
    return result


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def build_metadata(snapshot, payload, mode, commit, build_id):
    info = dict(mode=mode, source_commit=commit, build_id=build_id,
                exe_sha256=digest(payload/'ROKOVOX.exe'))
    version = snapshot_version(snapshot)
    if version is not None:
        info.update(version=version, built_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
    return info


def build_dependencies(mode='PERSONAL'):
    try:
        names = ('PyInstaller', 'PySide6', 'winrt-Windows.Globalization')
        dependencies = dict(python=sys.version.split()[0],
                            versions={name: importlib.metadata.version(name) for name in names})
        if mode == 'CLEAN':
            return dependencies
        dependencies['versions']['imageio-ffmpeg'] = importlib.metadata.version('imageio-ffmpeg')
        import imageio_ffmpeg
        candidates=list((Path(imageio_ffmpeg.__file__).parent/'binaries').glob('ffmpeg-win-*.exe'))
        if len(candidates)!=1:fail('explicit_imageio_ffmpeg_binary_unavailable')
        binary=no_links(candidates[0])
        return dict(dependencies,ffmpeg=str(binary),ffmpeg_sha256=digest(binary))
    except (ImportError,OSError,importlib.metadata.PackageNotFoundError):fail('required_packaging_dependency_missing')


def clean_ffmpeg(root):
    if sysconfig.get_platform() != 'win-amd64':
        fail('clean_ffmpeg_requires_windows_x64')
    kit = root / CLEAN_FFMPEG_ROOT
    binary = no_links(kit / 'candidate/ffmpeg.exe')
    source = no_links(kit / CLEAN_FFMPEG_SOURCE)
    if not binary.is_file() or digest(binary) != CLEAN_FFMPEG_SHA256:
        fail('clean_ffmpeg_binary_missing_or_unapproved')
    if not source.is_file() or digest(source) != CLEAN_FFMPEG_SOURCE_SHA256:
        fail('clean_ffmpeg_corresponding_source_missing_or_unapproved')
    return dict(ffmpeg=str(binary), ffmpeg_sha256=CLEAN_FFMPEG_SHA256,
                ffmpeg_version='9.1', rubber_band_version='4.0.0',
                ffmpeg_corresponding_source=dict(filename=CLEAN_FFMPEG_SOURCE,
                                                 sha256=CLEAN_FFMPEG_SOURCE_SHA256))


def json_bytes(raw):
    try:
        def pairs(items):
            result={}
            for key,value in items:
                if key in result:fail('duplicate_json_key')
                result[key]=value
            return result
        return json.loads(raw.decode('utf-8-sig'),object_pairs_hook=pairs,
                          parse_constant=lambda _:fail('invalid_json_number'))
    except (UnicodeError,ValueError):fail('invalid_or_unreadable_json')


def json_input(path):
    try:
        return json_bytes(Path(path).read_bytes())
    except OSError:
        fail('invalid_or_unreadable_json')


def strings(value):
    if isinstance(value,dict):
        for v in value.values():yield from strings(v)
    elif isinstance(value,list):
        for v in value:yield from strings(v)
    elif isinstance(value,str):yield value


def has_credentials(value):
    if isinstance(value,dict):
        return any((k.lower() in SENSITIVE and bool(v)) or has_credentials(v) for k,v in value.items())
    if isinstance(value,list):return any(map(has_credentials,value))
    return isinstance(value,str) and bool(re.search(r'://[^/\s]+@',value))


def contains_voice(value):
    if isinstance(value,dict):
        return any((k in ('voice_id','primary_voice_id','backup_voice_id') and bool(v)) or contains_voice(v) for k,v in value.items())
    return isinstance(value,list) and any(map(contains_voice,value))


def clean_json(path):
    value=json_input(path)
    if has_credentials(value) or contains_voice(value):fail('clean_template_contains_personal_assignment_or_credential')
    if any(re.match(r'^(?:[A-Za-z]:[\\/]|/|\\\\)',v) for v in strings(value)):
        fail('clean_template_contains_absolute_path')
    return value


def repository(root):
    def git(*args):return subprocess.check_output(['git','-C',str(root),*args],stderr=subprocess.DEVNULL).decode().strip()
    try:return dict(commit=git('rev-parse','HEAD'),tracked_dirty=bool(git('diff','HEAD','--name-only')))
    except subprocess.CalledProcessError:fail('source_git_baseline_unavailable')


def personal_game_roots(personal):
    """Find authoritative game directories without migrating the source."""
    from desktop_app.game_storage import ACTIVE_GAME, LEGACY_GAME
    from desktop_app.profile_transaction import pending
    from live_e2e.game_profile import GameProfile, validate_game_id

    data = no_links(personal / 'data')
    games = no_links(data / 'games')
    if pending(games):
        fail('personal_profile_import_pending_recovery')
    roots = {}
    if os.path.lexists(games):
        if not games.is_dir():
            fail('invalid_personal_games_directory')
        for child in sorted(games.iterdir()):
            no_links(child)
            if child.name == ACTIVE_GAME:
                if not child.is_file():
                    fail('invalid_personal_active_game')
                continue
            if child.name in ('shared-settings.json', 'shared-settings.json.bak') or re.fullmatch(
                    r'shared-settings[.]json[.]damaged-[0-9a-f]{32}', child.name):
                if not child.is_file():
                    fail('invalid_personal_shared_settings')
                continue
            try:
                game_id = validate_game_id(child.name)
            except ValueError:
                fail('invalid_personal_game_directory')
            if child.is_reserved() or not child.is_dir():
                fail('invalid_personal_game_directory')
            roots[game_id] = child
    if not roots and os.path.lexists(games / 'shared-settings.json'):
        fail('personal_game_data_missing')
    if not roots or (LEGACY_GAME not in roots and os.path.lexists(data / 'voice-profile.json')):
        for name in ('characters.json', 'voice-profile.json'):
            if not no_links(data / name).is_file():
                fail('personal_required_data_missing: '+name)
        try:
            context = GameProfile.open(data)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            fail('invalid_personal_game_profile')
        if context.game_id not in roots:
            roots[context.game_id] = data
    return roots


def _personal_json(selected, personal, path, include_secrets):
    no_links(path)
    if has_credentials(json_input(path)) and not include_secrets:
        fail('personal_credentials_require_explicit_include_secrets')
    selected[path.relative_to(personal).as_posix()] = path


def _personal_files(selected, personal, folder, suffixes, include_secrets):
    if not os.path.lexists(folder):
        return
    if not no_links(folder).is_dir():
        fail('unexpected_personal_cache_or_profile_file')
    for path in files(folder):
        if path.suffix.lower() not in suffixes:
            fail('unexpected_personal_cache_or_profile_file')
        if path.suffix.lower() == '.json':
            _personal_json(selected, personal, path, include_secrets)
        else:
            try:
                with wave.open(str(path),'rb') as wav:
                    if wav.getnchannels()!=1 or wav.getsampwidth()!=2 or wav.getframerate()!=24000:
                        fail('unsupported_cache_wav')
                    if len(wav.readframes(wav.getnframes()))!=wav.getnframes()*2:
                        fail('truncated_cache_wav')
            except (wave.Error, EOFError):
                fail('invalid_cache_wav')
            selected[path.relative_to(personal).as_posix()] = path


def _select_personal(selected, personal, include_secrets):
    from desktop_app import cache_metadata, cache_trash
    from desktop_app.character_playback import validate as validate_playback
    from desktop_app.character_visibility import validate as validate_visibility
    from desktop_app.credit_accounting import BACKUP_FILENAME, MAX_JOURNAL_BYTES, validate_credit_state
    from desktop_app.game_storage import ACTIVE_GAME, SHARED_KEYS, validate_active, validate_shared
    from desktop_app.voice_names import validate as validate_voice_names
    from live_e2e.game_profile import GameProfile
    from live_e2e.speaker_review import load as load_review
    from live_e2e.voice_profiles import VoiceProfile

    games = personal_game_roots(personal)
    if any(folder != personal / 'data' for folder in games.values()):
        shared = personal / 'data/games/shared-settings.json'
        try:
            validate_shared(json_input(no_links(shared)))
        except (ValueError, TypeError, AttributeError):
            fail('invalid_personal_shared_settings')
        _personal_json(selected, personal, shared, include_secrets)
        backup = shared.with_name(shared.name + '.bak')
        if os.path.lexists(backup):
            _personal_json(selected, personal, backup, include_secrets)
        active = no_links(shared.with_name(ACTIVE_GAME))
        if os.path.lexists(active):
            marker = json_input(active)
            try:
                validate_active(marker)
            except (ValueError, TypeError, KeyError):
                fail('invalid_personal_active_game')
            if games.get(marker['game_id'], personal / 'data').parent != shared.parent:
                fail('personal_active_game_missing')
            _personal_json(selected, personal, active, include_secrets)

    for game_id, folder in games.items():
        for name in (*cache_trash.STORES, cache_trash.JOURNAL):
            no_links(folder / name)
        try:
            cache_trash.ensure_idle(folder)
        except (OSError, cache_trash.CacheOperationError):
            fail('personal_cache_operation_pending')
        scoped = folder != personal / 'data'
        required = DATA_FILES if not scoped else (
            'config.json', 'characters.json', 'subtitle-profile.json',
        )
        for name in DATA_FILES:
            source = no_links(folder / name)
            if not source.is_file():
                if name in required or os.path.lexists(source):
                    fail('personal_required_data_missing: '+name)
                continue
            _personal_json(selected, personal, source, include_secrets)
        if scoped and SHARED_KEYS.intersection(json_input(folder / 'config.json')):
            fail('shared_settings_in_personal_game_config')
        try:
            context = GameProfile.open(folder, legacy_game_id=game_id)
            language = context.language()
            if context.voice_profile.is_file():
                VoiceProfile.load(context.voice_profile, game_id=game_id)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            fail('invalid_personal_game_profile')

        aliases = no_links(context.aliases)
        if aliases.is_file():
            if has_credentials(json_input(aliases)):
                fail('speaker_aliases_contain_credentials')
            selected[aliases.relative_to(personal).as_posix()] = aliases
        elif 'alias_filename' in context.defaults and not scoped:
            fail('personal_required_data_missing: '+aliases.name)

        review = no_links(folder / 'speaker-review.json')
        if os.path.lexists(review):
            try:
                load_review(review, language=language)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                fail('invalid_speaker_review')
            _personal_json(selected, personal, review, include_secrets)
        for name, validate, limit, error in (
                ('character-playback.json', validate_playback, 1024*1024, 'invalid_character_playback'),
                ('hidden-character-cards.json', validate_visibility, 128*1024, 'invalid_character_visibility'),
                ('voice-display-names.json', validate_voice_names, 1024*1024, 'invalid_voice_display_names'),
                (cache_metadata.FILENAME, cache_metadata.validate, None, 'invalid_cache_annotations')):
            path = no_links(folder / name)
            if os.path.lexists(path):
                try:
                    if limit is not None and path.stat().st_size > limit:
                        fail(error)
                    validate(json_input(path))
                except (OSError, ValueError, TypeError, KeyError, RecursionError):
                    fail(error)
                _personal_json(selected, personal, path, include_secrets)

        for pattern in ('characters.*.json', 'voice-profile.backup.json', '*.json.bak'):
            backup_names = {*DATA_FILES, aliases.name, review.name, 'character-playback.json',
                            'hidden-character-cards.json', 'voice-display-names.json'}
            for path in sorted(folder.glob(pattern)):
                if path.name.endswith('.bak') and path.name[:-4] not in backup_names:
                    continue
                _personal_json(selected, personal, path, include_secrets)
        ledger = folder / cache_trash.LEDGER
        if os.path.lexists(ledger):
            _personal_json(selected, personal, ledger, include_secrets)
        trash = no_links(folder / cache_trash.TRASH)
        if os.path.lexists(trash):
            if not trash.is_dir() or any(child.name not in cache_trash.STORES for child in trash.iterdir()):
                fail('invalid_personal_cache_trash')
            for name in cache_trash.STORES:
                _personal_files(selected, personal, trash / name, {'.json', '.wav'}, include_secrets)
        for name in (*cache_trash.STORES, 'subtitle-profiles'):
            suffixes = {'.json'} if name == 'subtitle-profiles' else {'.json', '.wav'}
            _personal_files(selected, personal, folder / name, suffixes, include_secrets)

    from desktop_app.character_portraits import DIRECTORY, validate_record
    from live_e2e.game_profile import validate_game_id

    portraits = no_links(personal / 'data' / DIRECTORY)
    if os.path.lexists(portraits):
        if not portraits.is_dir():
            fail('invalid_personal_portrait_directory')
        for path in files(portraits):
            try:
                if path.parent.parent != portraits:
                    raise ValueError('invalid_portrait_location')
                validate_game_id(path.parent.name)
                validate_record(path)
            except (OSError, ValueError, SyntaxError):
                fail('invalid_personal_portrait')
            selected[path.relative_to(personal).as_posix()] = path

    journal = no_links(personal / 'data/tts-credit-holds.json')
    if os.path.lexists(journal):
        try:
            if journal.stat().st_size > MAX_JOURNAL_BYTES:
                fail('invalid_credit_journal')
            validate_credit_state(json_input(journal))
        except (OSError, ValueError, RecursionError):
            fail('invalid_credit_journal')
        selected['data/tts-credit-holds.json'] = journal
        selected['data/'+BACKUP_FILENAME] = journal
    _personal_files(selected, personal, personal / 'profiles', {'.json'}, include_secrets)
    if include_secrets and (personal / '.env').is_file():
        selected['.env'] = personal / '.env'


def selected_inputs(root,mode,personal=None,include_secrets=False):
    selected={name:root/source for name,source in CLEAN_INPUTS.items()
              if mode=='CLEAN' or not name.startswith('licenses/')}
    if mode=='PERSONAL':
        selected.update({name:root/source for name,source in PERSONAL_DATA_DEFAULTS.items()})
        if personal is None:fail('personal_source_required')
        personal=no_links(personal)
        # Runtime modules are also used when this file is called as a script.
        sys.path.insert(0, str(ROOT))
        try:
            _select_personal(selected, personal, include_secrets)
        finally:
            sys.path.pop(0)
        if (any(name.startswith('data/games/') for name in selected)
                and selected['data/characters.json'] == root / PERSONAL_DATA_DEFAULTS['data/characters.json']):
            for name in DATA_FILES:
                selected.pop('data/'+name, None)
    elif mode!='CLEAN':fail('invalid_package_mode')
    for name,path in selected.items():
        no_links(path)
        if not path.is_file():fail('required_input_missing: '+name)
        if mode=='CLEAN' and path.suffix=='.json':clean_json(path)
    return selected


def personal_check(root, destination, personal, references, selected, hashes, approval_path=None):
    if not references:
        fail('personal_reference_required: declare the other known working PERSONAL sources')
    references = [no_links(path) for path in references]
    if len(set(references)) != len(references) or any(
            path == root or path == personal or path in personal.parents or personal in path.parents
            or path == destination or path in destination.parents or destination in path.parents
            for path in references):
        fail('personal_reference_overlap_or_duplicate')

    sys.path.insert(0, str(ROOT))
    try:
        from desktop_app.audio_output import SYSTEM_DEFAULT
        from desktop_app.game_storage import LEGACY_GAME, split_config
        from scripts import personal_source_check

        def inspect(source, inputs, digests):
            games = {game_id: personal_source_check.inspect(
                source, game_root, game_id, inputs, digests, json_input, json_bytes, fail)
                for game_id, game_root in personal_game_roots(source).items()}
            first = LEGACY_GAME if LEGACY_GAME in games else next(iter(games))
            shared_path = inputs.get('data/games/shared-settings.json')
            shared = (json_input(shared_path) if shared_path is not None
                      else split_config(json_input(inputs['data/config.json']))[1])
            shared.setdefault('audio_output_device', SYSTEM_DEFAULT)
            if shared.get('audio_output_hostapi') is None:
                shared.pop('audio_output_hostapi', None)
            summary = dict(games[first]['summary'],
                           games={key: value['summary'] for key, value in games.items()},
                           input_fingerprint=personal_source_check.fingerprint(digests))
            return games, shared, summary

        approval = None
        if approval_path is not None:
            path = no_links(approval_path)
            if not path.is_file() or path.stat().st_size > 16384:
                fail('personal_approval_missing_or_invalid')
            approval = personal_source_check.read_npc_removal_approval(
                json_input(path), personal, references, fail)
        current, shared, summary = inspect(personal, selected, hashes)
        reports, conflicts = [], []
        accepted = None
        for path in references:
            if not path.is_dir():
                fail('personal_reference_missing: '+str(path))
            inputs = selected_inputs(root, 'PERSONAL', path, include_secrets=True)
            inputs.pop('.env', None)
            prior_hashes = {name:digest(value) for name,value in inputs.items()}
            prior, prior_shared, prior_summary = inspect(path, inputs, prior_hashes)
            reports.append(prior_summary)
            from desktop_app.character_portraits import DIRECTORY
            removed = hashlib.sha256(b'').hexdigest()
            changes = [f'{name}: missing or different portrait' for name, previous in prior_hashes.items()
                       if name.startswith('data/' + DIRECTORY + '/') and hashes.get(name) not in (previous, removed)]
            if shared != prior_shared:
                changes.append('shared-settings.json: audio settings differ')
            approved_game = None
            if approval is not None and approval['reference'] == path:
                default_game = next(iter(prior)) if len(current) == len(prior) == 1 else LEGACY_GAME
                approved_game = approval.get('game_id', default_game)
                if approved_game not in current or approved_game not in prior:
                    fail('personal_approval_game_mismatch')
                removal = personal_source_check.confirm_npc_removal(
                    current[approved_game], prior[approved_game], approval, fail)
                accepted = dict(operation='remove_npc_voice', reference=str(path),
                                group=removal[0], reference_position=removal[1])
                if 'game_id' in approval:
                    accepted['game_id'] = approved_game
            for game_id, previous in prior.items():
                if game_id not in current:
                    changes.append(f'{game_id}: game data missing')
                    continue
                game_changes = personal_source_check.differences(
                    current[game_id], previous, approved_npc_removal=removal if game_id == approved_game else None)
                changes.extend(f'{game_id}: {change}' for change in game_changes)
            if changes:
                conflicts.append(f'{path}\n'+'\n'.join(f'  {change}' for change in changes))
        if conflicts:
            fail(f'personal_source_conflicts: {personal}\n'+'\n'.join(conflicts))
        report = dict(working=summary, references=reports)
        if accepted is not None:
            report['approved_change'] = accepted
        return report
    finally:
        sys.path.pop(0)


def preflight(root,destination,mode,build_id,personal=None,include_secrets=False,*,
              privacy_reference=None,personal_references=(),personal_approval=None):
    root=no_links(root);destination=no_links(destination)
    if os.path.lexists(destination):fail('destination_already_exists')
    if not destination.parent.is_dir():fail('destination_parent_missing')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}',build_id):fail('invalid_build_id')
    if mode=='CLEAN' and (personal is not None or include_secrets or personal_references or personal_approval is not None):
        fail('clean_cannot_import_personal_data')
    if privacy_reference is not None:
        if mode!='CLEAN':fail('privacy_reference_requires_clean_mode')
        privacy_reference=no_links(privacy_reference)
        if (privacy_reference==destination or privacy_reference in destination.parents
                or destination in privacy_reference.parents):
            fail('privacy_reference_destination_overlap')
    if mode=='PERSONAL':
        if personal is None:
            fail('personal_source_required')
        personal=no_links(personal)
        if not personal.is_dir():
            fail('personal_source_missing: '+str(personal))
        if personal==root:
            fail('personal_source_must_differ_from_code_root')
        if personal==destination or personal in destination.parents or destination in personal.parents:
            fail('personal_source_destination_overlap')
    selected=selected_inputs(root,mode,personal,include_secrets)
    resources=RESOURCES if mode=='CLEAN' else PERSONAL_RESOURCES
    hashes={name:digest(path) for name,path in sorted(selected.items())}
    personal_data = {}
    if mode=='PERSONAL':
        personal_data['personal_data'] = personal_check(
            root,destination,personal,personal_references,selected,hashes,personal_approval)
    if mode=='CLEAN':
        known=clean_reference_values(root,privacy_reference)
        for name,path in selected.items():privacy.inspect_blob(path.read_bytes(),known,name)
        for line in selected['.env.example'].read_text(encoding='utf-8-sig').splitlines():
            if not line.strip() or line.lstrip().startswith('#'):continue
            key,sep,value=line.partition('=')
            if not sep or (key.strip()=='ELEVENLABS_API_KEY' and value.strip()):fail('unsafe_env_example')
    for name in ('LiveDub.spec','desktop_app/style.py',
                 'desktop_app/ui_preferences.py',*resources.values()):
        p=no_links(root/name)
        if not p.is_file():fail('required_source_resource_missing: '+name)
    if mode=='CLEAN':
        for name in sorted(set(CLEAN_INPUTS.values()) | set(RESOURCES.values())):
            if digest(root/name)!=NEUTRAL_SHA256.get(name):
                fail('unreviewed_clean_seed: '+name)
        for name in RESOURCES.values():
            privacy.inspect_blob((root/name).read_bytes(),known,name)
    identity=repository(root);dependencies=build_dependencies(mode)
    if mode=='CLEAN':
        dependencies = dict(dependencies, **clean_ffmpeg(root))
    return dict(schema_version=1,build_id=build_id,**identity,mode=mode,destination=str(destination),
        include_secrets=include_secrets,ready=not identity['tracked_dirty'],build_performed=False,dependencies=dependencies,
        resources=[dict(path='_internal/resources/'+name,sha256=digest(root/source)) for name,source in sorted(resources.items())],
        checks=dict(safe_inputs=True,reviewed_resources=True,no_existing_destination=True,
                    personal_source_explicit=mode=='PERSONAL',
                    privacy_reference_used=privacy_reference is not None,
                    theme_store='portable_ini' if mode=='CLEAN' else 'existing_QSettings_not_modified'),
        inputs=[dict(path=name,sha256=value) for name,value in hashes.items()],
        **({'source_license':'Apache-2.0'} if mode=='CLEAN' else {}),**personal_data)


def clean_reference_values(root, reference):
    """Validate an explicit reference before collecting its values for comparison only."""
    if reference is None:
        return private_values(root)

    from desktop_app.elevenlabs_credentials import effective_key
    from live_e2e.game_profile import GameProfile
    from live_e2e.npc_voice_pool import NpcVoicePool
    from live_e2e.voice_profiles import VoiceProfile

    data = no_links(reference / 'data')
    games = no_links(data / 'games')
    if os.path.lexists(games):
        game_roots = personal_game_roots(reference)
        if not any(folder.parent == games for folder in game_roots.values()):
            fail('privacy_reference_game_data_missing')
    else:
        game_roots = {None: data}

    for game_id, folder in game_roots.items():
        cast = no_links(folder / 'voice-profile.json')
        pools = no_links(folder / 'npc-voice-pools.json')
        if not cast.is_file() or not pools.is_file():
            fail('privacy_reference_requires_profile_and_npc_pools')
        try:
            if game_id is not None:
                GameProfile.open(folder, catalog=no_links(folder / 'characters.json'), legacy_game_id=game_id)
            VoiceProfile.load(cast, game_id=game_id)
            pool_data = json_input(pools)
            if not isinstance(pool_data, dict):
                fail('invalid_privacy_reference_game_data')
            NpcVoicePool(pool_data)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            fail('invalid_privacy_reference_game_data')

    values = private_values(root, reference)
    values.update(path.encode('utf-8') for path in (str(reference), reference.as_posix()))
    try:
        key = effective_key(no_links(reference / '.env'))
    except (OSError, ValueError):
        fail('privacy_reference_credential_unreadable')
    if key:
        values.add(key.encode('utf-8'))
    return values


def private_values(root,personal=None):
    """Scan-only developer values: never copy these inputs or report the values."""
    values=set()
    for base in (root,personal):
        if base is None:continue
        for pattern in ('.env', '.env.bak', '.env.backup'):
            env=no_links(base/pattern)
            if not env.is_file():continue
            for line in env.read_text(encoding='utf-8-sig').splitlines():
                key,sep,value=line.partition('=')
                if not sep or key.lstrip().startswith('#') or not any(
                    token in key.upper() for token in ('API_KEY','TOKEN','SECRET','PASSWORD')
                ):
                    continue
                value=value.strip()
                if value[:1] in ('"', "'"):
                    value=value[1:].rsplit(value[0],1)[0]
                else:
                    value=re.split(r'\s+#',value,maxsplit=1)[0].strip()
                if len(value)>=8:values.add(value.encode())
        for folder in ('data','profiles','logs'):
            directory=base/folder
            if not directory.is_dir():continue
            for path in files(directory):
                name=path.name.lower()
                if name.endswith(('.json','.json.bak')):
                    data = json_input(path)
                    values.update(v.encode() for v in privacy.private_json_values(data))
                    if name in ('voice-display-names.json', 'voice-display-names.json.bak') and isinstance(data, dict):
                        names = data.get('names')
                        if isinstance(names, dict):
                            values.update(v.encode() for v in names if re.fullmatch(r'[A-Za-z0-9_-]{1,128}', v))
                elif name.endswith('.jsonl'):
                    with path.open(encoding='utf-8-sig') as stream:
                        for line in stream:
                            try:value=json.loads(line)
                            except ValueError:continue  # An interrupted logger can leave a partial line.
                            values.update(v.encode() for v in privacy.private_json_values(value))
    return values


def dependency_allowed(name, resources=RESOURCES, *, mode='CLEAN'):
    if not name.startswith('_internal/'):return name=='ROKOVOX.exe'
    rest=name[len('_internal/'):]
    if rest.startswith('resources/'):return rest[len('resources/'):] in resources
    if rest in ('certifi/cacert.pem','certifi/py.typed','codex-rejected-cas.pem',
                'setuptools/_vendor/jaraco/text/Lorem ipsum.txt',
                '_sounddevice_data/portaudio-binaries/README.md'):return True
    # Observed PyInstaller hook output. importlib.metadata reads these at runtime.
    metadata=re.fullmatch(r'(?:setuptools/_vendor/)?(click|numpy|webrtcvad_wheels|websockets|importlib_metadata)-[^/]+\.dist-info/([^/]+)',rest)
    if metadata and metadata[2] in {'INSTALLER','METADATA','RECORD','WHEEL','REQUESTED',
                                    'DELVEWHEEL','entry_points.txt','top_level.txt'}:return True
    p=Path(rest)
    if mode=='CLEAN' and rest.lower().startswith('_sounddevice_data/portaudio-binaries/libportaudio'):
        return rest.lower() == '_sounddevice_data/portaudio-binaries/libportaudio64bit.dll'
    if p.name.lower() in EXCLUDED_RUNTIME_FILES or p.name.startswith('_multiarray_tests.'):return False
    if p.name.startswith(('LICENSE','COPYING')) or '.dist-info/licenses/' in rest:return True
    return p.suffix.lower() in {'.dll','.pyd','.pyz','.zip','.qm','.ttf','.otf','.dat'}


def audit_archives(payload,known):
    """Inspect compressed code/data, not just visible filenames. No code execution."""
    from PyInstaller.archive.readers import CArchiveReader
    try:
        archive=CArchiveReader(str(payload/'ROKOVOX.exe'))
        for name in archive.toc:
            privacy.check_name(name,known)
            if name.endswith('.pyz'):
                pyz=archive.open_embedded_archive(name)
                for module in pyz.toc:
                    privacy.check_name(module,known,module=True)
                    if (module == 'numpy._core.tests' or module.startswith('numpy._core.tests.')
                            or module == 'numpy._core._multiarray_tests'
                            or any(part.startswith('test_') for part in module.split('.'))):
                        fail('test_module_in_runtime_archive')
                    context='ROKOVOX.exe/'+name+'/'+module
                    value=pyz.extract(module)
                    privacy.inspect_code(value,known,context)
                    privacy.inspect_blob(marshal.dumps(value),known,context)
            else:
                raw=archive.extract(name)
                if not raw:continue
                context='ROKOVOX.exe/'+name
                privacy.inspect_blob(raw,known,context)
                if archive.toc[name][-1] in ('m','M','s'):
                    privacy.inspect_code(marshal.loads(raw),known,context)
                if zipfile.is_zipfile(io.BytesIO(raw)):
                    privacy.inspect_zip(io.BytesIO(raw),known,context)
                    fail('unexpected_embedded_runtime_zip')
        for path in files(payload):
            context=path.relative_to(payload).as_posix()
            if context=='ROKOVOX.exe':continue
            if path.suffix.lower()=='.zip' or zipfile.is_zipfile(path):
                privacy.inspect_zip(path,known,context)
                if context!='_internal/base_library.zip':fail('unexpected_runtime_zip')
    except ReleaseError:raise
    except Exception:fail('runtime_archive_inspection_failed')


def inventory(folder):
    return [dict(path=p.relative_to(folder).as_posix(),bytes=p.stat().st_size,sha256=digest(p)) for p in files(folder)]


def validate_payload(payload,known, *, resources=RESOURCES, mode='CLEAN'):
    if not (payload/'ROKOVOX.exe').is_file():fail('runtime_exe_missing')
    for p in files(payload):
        name=p.relative_to(payload).as_posix()
        privacy.check_name(name,known)
        if not dependency_allowed(name, resources, mode=mode):fail('unexpected_runtime_payload_file: '+name)
        privacy.inspect_blob(p.read_bytes(),known,name)
    for relative in resources:
        path=payload/'_internal/resources'/relative
        if not path.is_file():fail('required_bundled_resource_missing: '+relative)
    audit_archives(payload,known)


def source_snapshot(root,destination,commit):
    raw=subprocess.check_output(['git','-C',str(root),'archive','--format=tar',commit])
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive.getmembers():
            if not (member.isfile() or member.isdir()) or member.name.startswith('/') or '..' in Path(member.name).parts:
                fail('unsafe_source_archive_entry')
        archive.extractall(destination,filter='data')


def pyinstaller_build(snapshot,stage, *, mode='PERSONAL'):
    subprocess.run([sys.executable,'-m','PyInstaller','--clean','--distpath',str(stage/'dist'),
                    '--workpath',str(stage/'work'),'LiveDub.spec'],cwd=snapshot,check=True,
                   env=dict(os.environ, ROKOVOX_BUILD_MODE=mode))
    return stage/'dist/LiveDub'


def assemble(root,destination,mode,build_id,personal=None,include_secrets=False,*,
             builder=None,privacy_reference=None,personal_references=(),personal_approval=None,
             report_preflight=None):
    plan=preflight(root,destination,mode,build_id,personal,include_secrets,privacy_reference=privacy_reference,
                   personal_references=personal_references,personal_approval=personal_approval)
    if not plan['ready']:fail('commit_source_changes_before_build')
    if os.name!='nt':fail('windows_packaging_required')
    destination=no_links(destination)
    selected=selected_inputs(root,mode,personal,include_secrets)
    resources=RESOURCES if mode=='CLEAN' else PERSONAL_RESOURCES
    expected={r['path']:r['sha256'] for r in plan['inputs']}
    if set(selected)!=set(expected):fail('selected_source_changed_during_build')
    if report_preflight is not None and mode=='PERSONAL':
        report_preflight(plan['personal_data'])
    known=clean_reference_values(root,no_links(privacy_reference) if privacy_reference is not None else None) \
        if mode=='CLEAN' else private_values(root,personal)
    # Own staging only; no recursive deletion of a caller-supplied destination.
    with tempfile.TemporaryDirectory(prefix='.rokovox-stage-',dir=destination.parent) as directory:
        stage=no_links(directory)
        if stage.parent!=destination.parent:fail('invalid_staging_parent')
        snapshot=stage/'source';snapshot.mkdir();source_snapshot(root,snapshot,plan['commit'])
        payload=pyinstaller_build(snapshot,stage,mode=mode) if builder is None else builder(snapshot,stage)
        if payload.resolve()!=stage/'dist/LiveDub':fail('builder_payload_outside_staging')
        bundled = files(payload)
        validate_payload(payload,known,resources=resources,mode=mode)
        # Validate exact bundled seed bytes, including the icon. No local data/ seeds.
        resource_hashes={r['path']:r['sha256'] for r in plan['resources']}
        for relative,source in resources.items():
            if digest(snapshot/source)!=resource_hashes['_internal/resources/'+relative]:fail('source_resource_changed')
            if digest(payload/'_internal/resources'/relative)!=digest(snapshot/source):fail('bundled_resource_mismatch')
        for name,path in selected.items():
            if digest(path)!=expected[name]:fail('selected_source_changed_during_build')
            if mode=='CLEAN' and expected[name]!=NEUTRAL_SHA256[CLEAN_INPUTS[name]]:
                fail('unreviewed_clean_seed: '+CLEAN_INPUTS[name])
            target=payload/name;target.parent.mkdir(parents=True,exist_ok=True)
            if target.exists():fail('payload_overlay_collision')
            shutil.copyfile(path,target)
            if digest(target)!=expected[name]:fail('personal_or_template_copy_mismatch')
        # FFmpeg is a required explicit build dependency, not an old portable copy.
        ffmpeg=no_links(plan['dependencies']['ffmpeg'])
        if not ffmpeg.is_file():fail('ffmpeg_dependency_missing')
        if digest(ffmpeg)!=plan['dependencies']['ffmpeg_sha256']:fail('ffmpeg_dependency_changed')
        target=payload/'tools/ffmpeg/ffmpeg.exe';target.parent.mkdir(parents=True)
        shutil.copyfile(ffmpeg,target)
        if digest(target)!=digest(ffmpeg):fail('ffmpeg_copy_mismatch')
        if mode=='CLEAN' and clean_ffmpeg(root)['ffmpeg_corresponding_source'] != plan['dependencies']['ffmpeg_corresponding_source']:
            fail('clean_ffmpeg_corresponding_source_changed')
        additional=set(selected)|{'tools/ffmpeg/ffmpeg.exe'}
        allowed={p.relative_to(payload).as_posix() for p in bundled}|additional
        if {p.relative_to(payload).as_posix() for p in files(payload)}!=allowed:
            fail('unexpected_final_file')
        if mode=='CLEAN':
            for name in additional:
                privacy.inspect_blob((payload/name).read_bytes(),known,name)
        info=build_metadata(snapshot,payload,mode,plan['commit'],build_id)
        manifest=dict(plan,build_performed=True,ready=False,status='STATIC_PASS_RUNTIME_ACCEPTANCE_REQUIRED',
                      exe_sha256=info['exe_sha256'],checks=dict(plan['checks'],payload_audit=True,
                      archives_inspected=True,byte_integrity=True,runtime_executed=False,
                      clean_privacy_gate=mode=='CLEAN'))
        # Delivered metadata contains no developer's source/dependency/destination paths.
        manifest.pop('destination',None)
        manifest.pop('personal_data',None)
        manifest['dependencies']=dict(plan['dependencies'])
        manifest['dependencies'].pop('ffmpeg',None)
        # Manifest hashes all delivered files except itself (no circular hash).
        (payload/'BUILD_INFO.json').write_text(json.dumps(info,indent=2),encoding='utf8')
        manifest['files']=inventory(payload)
        (payload/'package-manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf8')
        if mode=='CLEAN':
            for name in ('BUILD_INFO.json','package-manifest.json'):
                privacy.inspect_blob((payload/name).read_bytes(),known,name)
        else:
            current=selected_inputs(root,mode,personal,include_secrets)
            hashes={name:digest(path) for name,path in current.items()}
            if hashes!=expected or personal_check(
                    root,destination,no_links(personal),personal_references,current,hashes,
                    personal_approval)!=plan['personal_data']:
                fail('personal_data_changed_during_build')
        if os.path.lexists(destination):fail('destination_appeared_during_build')
        os.rename(payload,destination)  # Windows rename never replaces an existing destination.
    return manifest


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode',choices=['CLEAN'],required=True)
    p.add_argument('--destination',type=Path,required=True);p.add_argument('--build-id',required=True)
    p.add_argument('--personal-source',type=Path);p.add_argument('--include-secrets',action='store_true')
    p.add_argument('--personal-reference',type=Path,action='append',default=[],
                   help='Other known working PERSONAL folder to compare before packaging (repeatable)')
    p.add_argument('--personal-approval',type=Path,
                   help='Local JSON approving one exact, hash-bound NPC voice removal')
    p.add_argument('--privacy-reference',type=Path,help='Scan-only PERSONAL folder for CLEAN')
    p.add_argument('--action',choices=['Preflight','Build'],default='Preflight')
    p.add_argument('--plan-file',type=Path)
    args=p.parse_args()
    try:
        action=preflight if args.action=='Preflight' else assemble
        reporting = {'report_preflight':lambda data: print(
            json.dumps({'personal_data':data},ensure_ascii=False),file=sys.stderr,flush=True)} if args.action=='Build' else {}
        result=action(ROOT,args.destination,args.mode,args.build_id,args.personal_source,args.include_secrets,
                      privacy_reference=args.privacy_reference,personal_references=args.personal_reference,
                      personal_approval=args.personal_approval,**reporting)
        if args.plan_file:
            with args.plan_file.open('x',encoding='utf8') as out:json.dump(result,out,indent=2)
        print(json.dumps(dict(mode=args.mode,build_id=args.build_id,commit=result['commit'],
            ready=result['ready'],build_performed=result['build_performed'],checks=result['checks'],
            **({'personal_data':result['personal_data']} if 'personal_data' in result else {})),ensure_ascii=False))
        return 0 if args.action=='Build' or result['ready'] else 2
    except ReleaseError as exc:print('PACKAGING_BLOCKED: '+str(exc),file=sys.stderr);return 1
    except Exception:print('PACKAGING_BLOCKED: operation_failed; no secrets logged',file=sys.stderr);return 1


if __name__=='__main__':
    if not __package__:
        sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
