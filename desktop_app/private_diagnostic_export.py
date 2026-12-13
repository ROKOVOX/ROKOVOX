"""Export the retained evidence from one session for local analysis."""

import json
import os
import re
import tempfile
import zipfile
from pathlib import Path

from .diagnostic_export import linked, open_session_file


SESSION_NAME = re.compile(r'\d{8}-\d{6}-\d{6}(?:-[0-9a-f]{8})?')
RUNTIME_NAME = re.compile(r'runtime(?:\.([1-9]\d*))?\.jsonl')
ARTIFACTS = ('session-summary.json', 'resource-summary.json', 'cues.json', 'scope.json',
             'scheduler.json', 'tts-cues.json', 'tts-voice-summary.json',
             'budget-summary.json', 'audio_recording.json', 'audio_timing.json')
REDACTED = '[REDACTED]'
SECRET_FIELD = re.compile(r'(?i)^(?:.*apikey|.*authorization|.*headers?|accesstoken|'
                          r'refreshtoken|authtoken|bearertoken|token|password|secret|credentials)$')
HEADER_VALUE = re.compile(
    r"""(?im)\b(?:proxy[-_ ]?)?authorization(?:[-_ ]header)?["']?\s*[:=][^\r\n]*""")
KEY_VALUE = re.compile(
    r"""(?i)\b(?:xi[-_]?)?(?:elevenlabs[-_]?)?api[-_ ]?key["']?\s*[:=]\s*"""
    r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}&]+)""")
TOKEN_VALUE = re.compile(r'(?i)\b(?:(?:Bearer|Basic)[ \t]+[A-Za-z0-9._~+/\-=]+|sk_[A-Za-z0-9_-]{16,})')


def available_sessions(root):
    root = Path(root)
    if not root.is_dir() or linked(root):
        return []
    return sorted((entry for entry in root.iterdir()
                   if SESSION_NAME.fullmatch(entry.name) and not linked(entry)
                   and entry.is_dir() and any(
                       RUNTIME_NAME.fullmatch(file.name) and not linked(file) and file.is_file()
                       for file in entry.iterdir())), reverse=True)


def redact_evidence(value, secrets):
    if isinstance(value, dict):
        return {redact_evidence(key, secrets): redact_evidence(entry, secrets)
                for key, entry in value.items()
                if not SECRET_FIELD.fullmatch(re.sub(r'[^a-zA-Z]', '', key))}
    if isinstance(value, list):
        return [redact_evidence(entry, secrets) for entry in value]
    if isinstance(value, str):
        value = TOKEN_VALUE.sub(REDACTED, KEY_VALUE.sub(REDACTED, HEADER_VALUE.sub(REDACTED, value)))
        for secret in secrets:
            value = value.replace(secret, REDACTED)
    return value


def export_private_session(runs_root, session, destination, *, secrets=(), overwrite=False):
    root, folder, dest = map(Path, (runs_root, session, destination))
    if (linked(root) or linked(folder) or folder.resolve().parent != root.resolve()
            or not SESSION_NAME.fullmatch(folder.name)):
        raise ValueError('invalid_session_path')
    if dest.suffix.lower() != '.zip' or linked(dest):
        raise ValueError('invalid_zip_destination')
    if dest.exists() and not overwrite:
        raise FileExistsError('export_exists')
    base = folder.resolve()
    runtime = [(int(match[1] or 0), entry.name) for entry in base.iterdir()
               if (match := RUNTIME_NAME.fullmatch(entry.name))]
    if not runtime:
        raise ValueError('missing_runtime')
    secrets = sorted({secret for secret in secrets if secret}, key=len, reverse=True)
    warnings = set()
    manifest = dict(schema_version=1, export_type='private_session_diagnostics',
                    session_id=folder.name, contains_private_data=True, files=[])
    written_events = 0
    summary = {}
    fd, temp = tempfile.mkstemp(prefix='.rokovox-private-', suffix='.tmp', dir=dest.parent)
    os.close(fd)
    try:
        with zipfile.ZipFile(temp, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for _, name in sorted(runtime, reverse=True):
                with open_session_file(base / name, base) as source, archive.open(name, 'w', force_zip64=True) as output:
                    for line in source:
                        try:
                            record = json.loads(line)
                            if not isinstance(record, dict):
                                raise ValueError('invalid_record')
                            clean = json.dumps(redact_evidence(record, secrets), ensure_ascii=False).encode('utf-8')
                        except (ValueError, RecursionError):
                            warnings.add((name, 'invalid_record_omitted'))
                            continue
                        if b'[TRUNCATED]' in clean or b'"_truncated": true' in clean or record.get('record_truncated'):
                            warnings.add((name, 'truncated_at_source'))
                        output.write(clean + b'\n')
                        written_events += 1
                manifest['files'].append(name)

            for name in ARTIFACTS:
                try:
                    with open_session_file(base / name, base) as source:
                        record = json.load(source)
                    if not isinstance(record, (dict, list)):
                        raise ValueError('invalid_artifact')
                    clean = json.dumps(redact_evidence(record, secrets), ensure_ascii=False).encode('utf-8')
                    if b'[TRUNCATED]' in clean or b'"_truncated": true' in clean:
                        warnings.add((name, 'truncated_at_source'))
                except FileNotFoundError:
                    continue
                except (ValueError, RecursionError):
                    warnings.add((name, 'invalid_artifact_omitted'))
                    continue
                if name == 'session-summary.json' and isinstance(record, dict):
                    summary = record
                if name == 'resource-summary.json' and (
                        not isinstance(record, dict) or record.get('complete') is not True):
                    warnings.add((name, 'incomplete_resource_summary'))
                archive.writestr(name, clean)
                manifest['files'].append(name)

            if not written_events:
                raise ValueError('missing_runtime_records')
            missing = set(ARTIFACTS) - set(manifest['files'])
            manifest['absent_artifacts'] = sorted(missing)
            for name in missing & {'cues.json', 'scheduler.json', 'resource-summary.json'}:
                warnings.add((name, 'missing_artifact'))
            if summary.get('complete') is not True:
                warnings.add(('session-summary.json', 'missing_or_incomplete_checkpoint'))
            if (summary.get('dropped_events') or summary.get('written_events') != written_events
                    or not any(number == 0 for number, _ in runtime)
                    or len(runtime) != max(number for number, _ in runtime) + 1):
                warnings.add(('session-summary.json', 'incomplete_runtime_history'))
            final = summary.get('final_state')
            if isinstance(final, dict) and final.get('retained_cues') != final.get('cues'):
                warnings.add(('cues.json', 'cue_history_limited_at_source'))
            manifest['written_events'] = written_events
            manifest['complete_evidence'] = not warnings
            manifest['warnings'] = [dict(file=name, reason=reason) for name, reason in sorted(warnings)]
            archive.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False))
        if linked(dest):
            raise ValueError('linked_destination_rejected')
        if overwrite:
            os.replace(temp, dest)
        elif os.name == 'nt':
            os.rename(temp, dest)
        else:
            os.link(temp, dest)
    finally:
        Path(temp).unlink(missing_ok=True)
    return manifest
