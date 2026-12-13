"""Offline tests for selected-session export, retention, and secret removal."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from .diagnostic_export import MAX_INPUT
from .private_diagnostic_export import available_sessions, export_private_session


class PrivateDiagnosticExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runs = self.root / 'runs'
        self.session = self.runs / '20261202-005427-480924-1234abcd'
        self.session.mkdir(parents=True)
        self.zip = self.root / 'private.zip'

    def write_json(self, name, obj):
        (self.session / name).write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')

    def test_exports_all_retained_events_and_private_artifacts_but_no_credentials(self):
        self.write_json('session-summary.json', {'complete': True, 'written_events': 4,
                                                 'final_state': {'cues': 1, 'retained_cues': 1}})
        self.write_json('cues.json', [{'ocr_text': 'Исходный OCR', 'voice_id': 'fixture-private-voice',
                                      'cache_key': 'a' * 64,
                                      'headers': {'Authorization': 'Basic fixtureBasic'},
                                      'settings': {'XI_API_KEY': 'fixture-header-key'}}])
        self.write_json('resource-summary.json', {'complete': True, 'samples': 10})
        self.write_json('scheduler.json', {'played': 1})
        payload = 'a' * (MAX_INPUT + 20)
        events = [{'kind': 'ocr_rejected', 'time_s': 1.25, 'samples': [{'reason': 'fixture_reason',
                    'text': 'Исходная строка'}]}, {'kind': 'scheduler', 'data': payload}]
        (self.session / 'runtime.1.jsonl').write_text('\n'.join(map(json.dumps, events)) + '\n', encoding='utf-8')
        (self.session / 'runtime.jsonl').write_text(
            json.dumps({'kind': 'tts', 'message': '''"Authorization": "Basic oldBasic"''',
                        'details': ["{'xi-api-key': 'old fixture with spaces'}", 'Bearer oldBearer',
                                    'fixture-vault fixture-legacy sk_fixture_key_123456789']}) + '\n'
            + json.dumps({'kind': 'audio', 'time_s': 10}) + '\n', encoding='utf-8')
        (self.session / '.env').write_text('ELEVENLABS_API_KEY=fixture-file-secret', encoding='utf-8')
        (self.session / 'live_output.wav').write_bytes(b'local audio')
        (self.runs / '20261203-005427-480924-4321abcd').mkdir()
        self.assertEqual(available_sessions(self.runs), [self.session])

        manifest = export_private_session(self.runs, self.session, self.zip,
                                          secrets=('fixture-vault', 'fixture-legacy', None))
        self.assertTrue(manifest['complete_evidence'])
        self.assertTrue(manifest['contains_private_data'])
        with zipfile.ZipFile(self.zip) as archive:
            self.assertEqual(archive.namelist()[:2], ['runtime.1.jsonl', 'runtime.jsonl'])
            self.assertEqual([json.loads(line) for line in archive.read('runtime.1.jsonl').splitlines()], events)
            self.assertNotIn('.env', archive.namelist())
            self.assertNotIn('live_output.wav', archive.namelist())
            cues = json.loads(archive.read('cues.json'))
            self.assertEqual(cues[0]['ocr_text'], 'Исходный OCR')
            self.assertEqual(cues[0]['voice_id'], 'fixture-private-voice')
            self.assertEqual(cues[0]['cache_key'], 'a' * 64)
            self.assertNotIn('headers', cues[0])
            self.assertEqual(cues[0]['settings'], {})
            runtime = archive.read('runtime.jsonl')
            for secret in (b'oldBasic', b'oldBearer', b'old fixture', b'fixture-vault',
                           b'fixture-legacy', b'sk_fixture'):
                self.assertNotIn(secret, runtime)
            self.assertEqual(json.loads(runtime.splitlines()[1]), {'kind': 'audio', 'time_s': 10})

    def test_flags_incomplete_local_history_and_omits_malformed_records(self):
        self.write_json('session-summary.json', {'complete': False, 'written_events': 20, 'dropped_events': 3,
                                                 'final_state': {'cues': 4, 'retained_cues': 1}})
        (self.session / 'runtime.jsonl').write_bytes(
            b'{"kind":"cache","value":"[TRUNCATED]"}\n{broken fixture-secret\n')
        manifest = export_private_session(self.runs, self.session, self.zip)
        self.assertFalse(manifest['complete_evidence'])
        self.assertEqual(manifest['written_events'], 1)
        self.assertIn('invalid_record_omitted', {entry['reason'] for entry in manifest['warnings']})
        self.assertIn('incomplete_runtime_history', {entry['reason'] for entry in manifest['warnings']})
        self.assertIn('cue_history_limited_at_source', {entry['reason'] for entry in manifest['warnings']})
        self.assertIn('truncated_at_source', {entry['reason'] for entry in manifest['warnings']})
        original = self.zip.read_bytes()
        with self.assertRaises(FileExistsError):
            export_private_session(self.runs, self.session, self.zip)
        (self.session / 'runtime.jsonl').write_bytes(b'{broken fixture-secret\n')
        with self.assertRaises(ValueError):
            export_private_session(self.runs, self.session, self.zip, overwrite=True)
        self.assertEqual(self.zip.read_bytes(), original)
        with zipfile.ZipFile(self.zip) as archive:
            self.assertNotIn(b'fixture-secret', archive.read('runtime.jsonl'))
