"""Version information for a build made from a specific source snapshot."""

from pathlib import Path
from runpy import run_path


def snapshot_version(snapshot):
    source = Path(snapshot) / 'desktop_app/version.py'
    if not source.is_file():
        return None  # Older managed commits did not declare a version.
    fields = run_path(str(source))
    version = fields['APP_VERSION']
    if not fields['VERSION_PATTERN'].fullmatch(version) or any(
            int(part) > 65535 for part in version.split('.')):
        raise ValueError('invalid_application_version')
    return version


def version_resource(version):
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
    )

    number = (*map(int, version.split('.')), 0)
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=number, prodvers=number, OS=0x40004, fileType=1),
        kids=[
            StringFileInfo([StringTable('040904b0', [
                StringStruct('FileDescription', 'ROKOVOX'),
                StringStruct('ProductName', 'ROKOVOX'),
                StringStruct('OriginalFilename', 'ROKOVOX.exe'),
                StringStruct('FileVersion', '.'.join(map(str, number))),
                StringStruct('ProductVersion', version),
            ])]),
            VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
        ],
    )
