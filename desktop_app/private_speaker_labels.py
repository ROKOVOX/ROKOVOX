"""Local-only, bounded index of stabilized speaker labels."""

import json
import os
import re
import tempfile

from live_e2e.speaker_aliases import label_key


FILENAME = 'private-speaker-labels.json'
MAX_LABELS = 128
MAX_SESSIONS = 8
MAX_BYTES = 512 * 1024
STATUSES = {'known', 'provisional', 'rejected_conflict'}
LABEL = re.compile(r'[а-я]+(?:[ -][а-я]+)*')
SESSION = re.compile(r'\d{8}-\d{6}-\d{6}-[0-9a-f]{8}')


class PrivateSpeakerLabels:
    def __init__(self, session_id):
        self.session_id = session_id
        self.rows = {}

    def observe(self, label, at_s, resolution):
        key = label_key(label)
        # Restrict the index to short Russian labels and fixed schema values.
        # Callers pass only the label already separated by Gate, never the body.
        if not 1 <= len(key) <= 80 or not LABEL.fullmatch(key):
            return
        conflict = resolution.evidence in {
            'conflicting_subtitle_label', 'uncertain_subtitle_label', 'duplicate_speaker_label',
            'contradictory_bound_voice_profile',
        }
        status = ('rejected_conflict' if conflict else
                  'known' if resolution.character_id or resolution.evidence == 'explicit_descriptor'
                  else 'provisional')
        if key not in self.rows:
            if len(self.rows) >= MAX_LABELS:
                return
            self.rows[key] = dict(label=key, count=0, first_s=round(at_s, 3))
        row = self.rows[key]
        row.update(count=min(row['count'] + 1, 2**31 - 1), last_s=round(at_s, 3), status=status)

    def save(self, folder):
        if not self.rows:
            return
        path = folder / FILENAME
        try:
            with path.open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
            previous = json.loads(raw) if len(raw) <= MAX_BYTES else {}
        except (FileNotFoundError, ValueError, RecursionError):
            previous = {}
        history = previous.get('sessions', []) if isinstance(previous, dict) else []
        sessions = [_safe_session(item) for item in history[-(MAX_SESSIONS - 1):]] if isinstance(history, list) else []
        sessions = [item for item in sessions if item and item['session_id'] != self.session_id]
        sessions.append(dict(session_id=self.session_id, labels=list(self.rows.values())))
        payload = json.dumps(dict(schema_version=1, privacy='private_review_before_sharing', sessions=sessions),
                             ensure_ascii=False, indent=2).encode('utf-8')
        if len(payload) > MAX_BYTES:
            raise OSError('private_speaker_labels_size_limit')
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
            temporary = stream.name
            try:
                stream.write(payload)
                stream.close()
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)


def _safe_session(item):
    if (not isinstance(item, dict) or not isinstance(item.get('session_id'), str)
            or not SESSION.fullmatch(item['session_id']) or not isinstance(item.get('labels'), list)):
        return None
    labels = []
    for row in item['labels'][:MAX_LABELS]:
        if not isinstance(row, dict):
            continue
        label, status = row.get('label'), row.get('status')
        count, first, last = (row.get(key) for key in ('count', 'first_s', 'last_s'))
        if (isinstance(label, str) and len(label) <= 80 and LABEL.fullmatch(label)
                and isinstance(status, str) and status in STATUSES and type(count) is int
                and 1 <= count < 2**31 and type(first) in (int, float) and type(last) in (int, float)
                and 0 <= first <= last < 10**9):
            labels.append(dict(label=label, count=count, first_s=first, last_s=last, status=status))
    return dict(session_id=item['session_id'], labels=labels)
