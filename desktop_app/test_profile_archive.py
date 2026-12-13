"""Targeted profile exchange fixtures. All game data and WAVs are temporary."""

import json
from hashlib import sha256
from pathlib import Path
import shutil
from stat import S_IFLNK
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from live_e2e import speaker_review
from live_e2e.game_profile import GameProfile
from live_e2e.pcm_io import write_wav
from live_e2e.registry import CharacterRegistry
from live_e2e.voice_profiles import VoiceProfile

from . import cache_metadata, cache_trash, profile_archive as archive, profile_import, profile_transaction, single_instance
from .cache import AudioCache, CacheRequest


def write(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')


class ProfileArchiveTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(single_instance, '_app_owns_instance', True))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.game('sender', 'orbit')
        self.recipient = self.root / 'receiver/data/games'
        self.zip = self.root / 'profile.zip'

    def game(self, store, game_id, name='Captain Cedar'):
        root = self.root / store / 'data/games' / game_id
        root.mkdir(parents=True)
        profile = GameProfile(game_id, root / 'characters.json')
        write(profile.catalog, dict(schema_version=1, game_id=game_id, display_name='Orbit',
                                    characters=[dict(id='captain', display_name=name, aliases=[name],
                                                     tier='minor', voice_status='unassigned')],
                                    generic_voices={}, fallback={}))
        return profile

    def sound(self, profile, sample=0, store='tts-cache'):
        wav = self.root / 'fixture.wav'
        write_wav(wav, bytes((sample, 0)) * 600)
        key = CacheRequest('elevenlabs', 'turbo', 'fixture-voice', 'Fixture line', {})
        return AudioCache(profile.root / store).store(wav, key, provenance={
            'type': 'verified_import', 'character_id': 'captain', 'source_file': 'C:/PRIVATE/input.wav'})

    def annotate(self, wav, tag, root):
        def edit(data):
            cache_metadata.create_tag(data, tag)
            return cache_metadata.annotate(data, cache_metadata.entry_id(wav), character='captain', tag=tag,
                                           flag=('favorite', True), played_at=50, origin={
                                               'source': 'flash', 'session_id': '20261202-100000-123456-1234abcd'})
        cache_metadata.edit(root, edit)

    def snapshot(self, root):
        return {path.relative_to(root): path.read_bytes() for path in root.rglob('*') if path.is_file()}

    def test_components_round_trip_into_read_only_plan_and_minimal_review(self):
        registry = CharacterRegistry(context=self.source)
        review = self.source.root / speaker_review.FILENAME
        speaker_review.decide(review, registry, 'Pilot Oak', 'named', voice_id='fixture-named', alias_confirmed=True)
        speaker_review.decide(review, registry, 'Panel Glyph', 'ocr_error')
        speaker_review.decide(review, registry, 'Unreviewed', 'deferred')
        label = registry.language.alias_key('Pilot Oak')
        named = speaker_review.character_id(label)
        write(self.source.root / 'config.json', dict(capture_device='PRIVATE', audio_output_device='PRIVATE',
                                                    video_file='C:/PRIVATE/input.mp4', ocr_fps=20,
                                                    elevenlabs_socks5h='socks5h://PRIVATE', api_key='PRIVATE'))
        write(self.source.root / 'character-playback.json', dict(schema_version=1, characters={
            named: dict(gain_db=2, boost_percent=10)}))
        write(self.source.root / 'speaker-aliases.json', dict(schema_version=1, aliases={
            'Guard': 'npc_masculine', 'Old Captain': 'captain'}))
        write(self.source.root / 'npc-voice-pools.json', dict(schema_version=1, enabled=True,
              model='eleven_v4_turbo', profiles={'masculine': [dict(voice_id='fixture-npc', voice_name='Guard',
                    status='approved', settings={}, api_key='PRIVATE')], 'feminine': []}, api_key='PRIVATE'))
        (self.source.root / '.env').write_text('PRIVATE')
        (self.source.root / 'cache-deletions.json').write_text('PRIVATE')
        (self.source.root / 'character-portrait.png').write_text('PRIVATE')
        wav = self.sound(self.source)
        self.sound(self.source, store='voice-preview-cache')
        # A deletion ledger can contain local decisions, but export does not open or copy it.
        self.annotate(wav, 'Scene', self.source.root)
        before = self.snapshot(self.source.root)
        archive.create_archive(self.source, self.zip, archive.COMPONENTS)
        plan = archive.plan_import(self.zip, self.recipient)
        self.assertTrue(plan['new_game'])
        self.assertEqual(plan['conflicts'], [])
        self.assertEqual(plan['missing_dependencies'], [])
        self.assertEqual({row['status'] for row in plan['audio'].values()}, {'added'})
        self.assertEqual(len(plan['audio']), 2)
        self.assertFalse(self.recipient.exists())
        self.assertEqual(self.snapshot(self.source.root), before)
        with ZipFile(self.zip) as bundle:
            raw = b''.join(bundle.read(name) for name in bundle.namelist())
            decisions = json.loads(bundle.read('decisions.json'))['data']
            self.assertEqual(decisions[label]['character_id'], named)
            self.assertNotIn('voice_id', decisions[label])
            self.assertNotIn('Unreviewed', str(decisions))
            self.assertEqual(set(json.loads(bundle.read('cards.json'))['data']['aliases'].values()), {'captain'})
            self.assertEqual(set(json.loads(bundle.read('npc.json'))['data']['aliases'].values()), {'npc_masculine'})
            for token in (b'PRIVATE', b'20261202-100000', b'observed_voice', b'cache-deletions', b'character-portrait'):
                self.assertNotIn(token, raw)

    def test_npc_overrides_round_trip_and_old_archives_keep_local_removals(self):
        catalog = json.loads(self.source.catalog.read_bytes())
        catalog['language'] = {'descriptors': {'ranger': 'masculine'}, 'strip_name_accents': True}
        write(self.source.catalog, catalog)
        registry = CharacterRegistry(context=self.source)
        review = self.source.root / speaker_review.FILENAME
        speaker_review.decide(review, registry, 'Guard', 'npc_masculine')
        speaker_review.decide(review, registry, 'Pilot', 'npc_feminine')
        old_zip = self.root / 'old.zip'
        archive.create_archive(self.source, old_zip, {'npc', 'decisions'})

        write(self.source.aliases, dict(schema_version=1, aliases={
            'Guard': {'npc': None}, 'Ranger': {'npc': None}, 'Pilot': {'npc': 'npc_masculine'},
            'Tower Guard': {'npc': 'npc_feminine'},
        }))
        archive.create_archive(self.source, self.zip, {'npc', 'decisions'})
        plan = archive.plan_import(self.zip, self.recipient)
        self.assertEqual(plan['conflicts'], [])
        profile_import.apply_import(self.zip, plan, games=self.recipient)
        received = GameProfile('orbit', self.recipient / 'orbit' / 'characters.json')

        def verify():
            local = CharacterRegistry(context=received)
            self.assertIsNone(local.npc_target('Guard'))
            self.assertIsNone(local.npc_target('Ranger'))
            self.assertIsNone(local.npc_target('Ránger'))
            self.assertEqual(local.npc_target('Pilot'), 'npc_masculine')
            self.assertEqual(local.npc_target('Tower Guard'), 'npc_feminine')
            self.assertEqual(speaker_review.load(received.root / speaker_review.FILENAME,
                                                 language=local.language)['guard']['status'],
                             'npc_masculine')

        verify()
        plan = archive.plan_import(self.zip, self.recipient)
        self.assertEqual(plan['conflicts'], [])
        self.assertEqual(profile_import.apply_import(self.zip, plan, games=self.recipient)['changed_files'], 0)
        old_plan = archive.plan_import(old_zip, self.recipient)
        self.assertIn(('speaker_label', 'guard', None, 'npc_masculine'), old_plan['conflicts'])
        profile_import.apply_import(old_zip, old_plan, games=self.recipient)
        verify()

        existing = self.game('second-recipient', 'orbit')
        write(existing.catalog, catalog)
        plan = archive.plan_import(self.zip, existing.root.parent)
        conflict = ('speaker_label', 'ranger', 'npc_masculine', None)
        self.assertIn(conflict, plan['conflicts'])
        profile_import.apply_import(self.zip, plan, {conflict[:2]: 'accept_incoming'}, games=existing.root.parent)
        self.assertIsNone(CharacterRegistry(context=existing).npc_target('Ranger'))

        history_only = self.root / 'history-only.zip'
        archive.create_archive(self.source, history_only, {'decisions'})
        with ZipFile(history_only) as bundle:
            self.assertEqual(json.loads(bundle.read('decisions.json'))['data'], {})

    def test_independent_voices_and_annotations_report_dependencies_and_repeats(self):
        voice = VoiceProfile.empty('orbit')
        voice.data['assignments']['captain'] = dict(primary_voice_id='fixture-voice', status='approved')
        voice.save(self.source.voice_profile)
        wav = self.sound(self.source)
        self.annotate(wav, 'Scene', self.source.root)
        archive.create_archive(self.source, self.zip, {'voices', 'annotations'})
        missing = archive.plan_import(self.zip, self.recipient)['missing_dependencies']
        self.assertIn(('character', 'captain'), missing)
        self.assertIn(('annotation_audio', f'tts-cache/{wav.stem}'), missing)
        clone = self.game('receiver', 'orbit')
        voice.save(clone.voice_profile)
        shutil.copytree(wav.parent, clone.root / wav.parent.name)
        shutil.copyfile(self.source.root / cache_metadata.FILENAME, clone.root / cache_metadata.FILENAME)
        before = self.snapshot(self.recipient)
        plan = archive.plan_import(self.zip, self.recipient, target_game_id='orbit')
        self.assertEqual(plan['missing_dependencies'], [])
        self.assertEqual(plan['conflicts'], [])
        self.assertEqual(plan['changed'], [])
        self.assertEqual(list(plan['annotations'].values()), ['identical'])
        self.assertEqual(plan['tags'], {'Scene': 'identical'})
        self.assertEqual(self.snapshot(self.recipient), before)

    def test_conflicts_keep_local_identity_audio_labels_and_metadata(self):
        self.sound(self.source)
        write(self.source.root / 'speaker-aliases.json', dict(schema_version=1, aliases={'Guard': 'npc_masculine'}))
        local = self.game('receiver', 'orbit', 'Captain Maple')
        write(local.root / 'speaker-aliases.json', dict(schema_version=1, aliases={'Guard': 'npc_feminine'}))
        self.sound(local, sample=1)
        archive.create_archive(self.source, self.zip, {'audio', 'cards', 'npc'})
        before = self.snapshot(self.recipient)
        plan = archive.plan_import(self.zip, self.recipient)
        self.assertIn(('character_id', 'captain'), plan['conflicts'])
        self.assertIn(('speaker_label', 'guard', 'npc_feminine', 'npc_masculine'), plan['conflicts'])
        self.assertEqual(list(plan['audio'].values())[0]['status'], 'conflicts')
        self.assertEqual(plan['default_resolution'], 'keep_local')
        self.assertEqual(self.snapshot(self.recipient), before)
        with self.assertRaisesRegex(ValueError, 'different game'):
            archive.plan_import(self.zip, self.recipient, target_game_id='other')

    def test_audio_repeat_metadata_difference_and_deleted_wav(self):
        wav = self.sound(self.source)
        self.annotate(wav, 'Scene', self.source.root)
        local = self.game('receiver', 'orbit')
        copy = self.sound(local)
        self.annotate(copy, 'Local', local.root)
        archive.create_archive(self.source, self.zip, {'audio', 'annotations'})
        plan = archive.plan_import(self.zip, self.recipient)
        self.assertEqual(list(plan['audio'].values())[0]['status'], 'identical')
        self.assertEqual(list(plan['annotations'].values()), ['conflicts'])
        cache_trash.operate(local.root, 'trash', [copy])
        snapshot = self.snapshot(local.root)
        plan = archive.plan_import(self.zip, self.recipient)
        self.assertEqual(list(plan['audio'].values())[0]['status'], 'deleted')
        self.assertEqual(self.snapshot(local.root), snapshot)

    def test_rejects_bad_schema_checksums_and_paths_before_touching_recipient(self):
        archive.create_archive(self.source, self.zip, {'cards'})
        with ZipFile(self.zip) as original:
            files = {name: original.read(name) for name in original.namelist()}
        manifest = json.loads(files[archive.MANIFEST])
        wrong_size = json.loads(files[archive.MANIFEST])
        wrong_size['components']['cards']['size'] += 1
        foreign = json.loads(files[archive.MANIFEST])
        foreign_card = files['cards.json'].replace(b'orbit', b'other')
        foreign['components']['cards']['sha256'] = sha256(foreign_card).hexdigest()
        link = ZipInfo('cards.json')
        link.create_system = 3
        link.external_attr = (S_IFLNK | 0o777) << 16
        cases = [
            {**files, '../.env': b'fixture'},
            {**files, 'cards.json': files['cards.json'].replace(b'Cedar', b'Maple')},
            {**files, archive.MANIFEST: json.dumps({**manifest, 'version': 2})},
            {**files, archive.MANIFEST: json.dumps(wrong_size)},
            {**files, archive.MANIFEST: json.dumps(foreign), 'cards.json': foreign_card},
            {archive.MANIFEST: files[archive.MANIFEST], link: files['cards.json']},
        ]
        for index, entries in enumerate(cases):
            broken = self.root / f'broken-{index}.zip'
            with ZipFile(broken, 'x') as out:
                for name, raw in entries.items():
                    out.writestr(name, raw)
            with self.subTest(index=index), self.assertRaises(ValueError):
                archive.plan_import(broken, self.recipient)
        self.assertFalse(self.recipient.exists())

    def test_apply_new_game_repeat_and_partial_keeps_edition_data(self):
        wav = self.sound(self.source)
        self.annotate(wav, 'Scene', self.source.root)
        archive.create_archive(self.source, self.zip, {'cards', 'audio', 'annotations'})
        other = self.game('other-edition', 'orbit', 'Other Edition')
        untouched = self.snapshot(other.root)
        self.recipient.parent.mkdir(parents=True)
        (self.recipient.parent / 'appearance.ini').write_text('local appearance')
        (self.recipient.parent.parent / '.env').write_text('synthetic credential')
        plan = archive.plan_import(self.zip, self.recipient)
        with profile_transaction.idle(), self.assertRaises(BlockingIOError):
            profile_import.apply_import(self.zip, plan, games=self.recipient)
        with self.assertRaises(FileExistsError):
            profile_import.apply_import(self.zip, plan, games=other.root.parent)
        result = profile_import.apply_import(self.zip, plan, games=self.recipient)
        game = self.recipient / 'orbit'
        self.assertGreater(result['changed_files'], 0)
        self.assertEqual((game / 'tts-cache' / wav.name).read_bytes(), wav.read_bytes())
        self.assertEqual(profile_import.apply_import(self.zip, archive.plan_import(self.zip, self.recipient),
                                                     games=self.recipient)['changed_files'], 0)
        (game / 'config.json').write_text((game / 'config.json').read_text().replace(
            'Configure capture device', 'local capture'), encoding='utf-8')
        before = (game / 'config.json').read_bytes()
        subset = self.root / 'cards-and-voices.zip'
        cast = VoiceProfile.empty('orbit')
        cast.data['assignments']['captain'] = dict(primary_voice_id='fixture-voice', status='approved')
        cast.save(self.source.voice_profile)
        archive.create_archive(self.source, subset, {'cards', 'voices'})
        partial = archive.plan_import(subset, self.recipient, selected={'voices'})
        profile_import.apply_import(subset, partial, games=self.recipient)
        self.assertEqual(VoiceProfile.load(game / 'voice-profile.json').data['assignments'], cast.data['assignments'])
        self.assertEqual((game / 'config.json').read_bytes(), before)
        self.assertEqual(self.snapshot(other.root), untouched)
        self.assertEqual((self.recipient.parent.parent / '.env').read_text(), 'synthetic credential')

    def test_apply_separate_character_updates_references_and_keeps_wav_conflict(self):
        cast = VoiceProfile.empty('orbit')
        cast.data['assignments']['captain'] = dict(primary_voice_id='fixture-voice', status='approved')
        cast.save(self.source.voice_profile)
        write(self.source.root / 'speaker-aliases.json', dict(schema_version=1, aliases={'Old Captain': 'captain'}))
        write(self.source.root / 'character-playback.json', dict(schema_version=1, characters={
            'captain': dict(gain_db=2, boost_percent=10)}))
        registry = CharacterRegistry(context=self.source)
        speaker_review.record_link(self.source.root / speaker_review.FILENAME, 'Old Captain', 'captain',
                                   language=registry.language)
        occupied = self.game('receiver', 'orbit', 'Captain Maple')
        local_wav = self.sound(occupied, sample=1)
        old_audio = local_wav.read_bytes()
        incoming_wav = self.sound(self.source)
        annotation_wav = self.sound(self.source, store='voice-preview-cache')
        self.annotate(annotation_wav, 'Scene', self.source.root)
        archive.create_archive(self.source, self.zip, {'cards', 'voices', 'decisions', 'audio', 'annotations'})
        plan = archive.plan_import(self.zip, self.recipient)
        result = profile_import.apply_import(self.zip, plan, {('character_id', 'captain'): 'separate'},
                                             games=self.recipient)
        key = result['remapped']['captain']
        self.assertEqual(local_wav.read_bytes(), old_audio)
        self.assertNotEqual(local_wav.read_bytes(), incoming_wav.read_bytes())
        self.assertEqual(CharacterRegistry(context=occupied).speaker_aliases['old captain'], key)
        self.assertIn(key, VoiceProfile.load(occupied.voice_profile).data['assignments'])
        self.assertIn(key, json.loads((occupied.root / 'character-playback.json').read_bytes())['characters'])
        self.assertEqual(set(row['character_id'] for row in speaker_review.load(
            occupied.root / speaker_review.FILENAME, language=registry.language).values()), {key})
        row, = cache_metadata.load(occupied.root)['entries'].values()
        self.assertEqual(row['characters'], [key])

    def test_stale_plan_and_recovery_after_interrupted_file_publication(self):
        import os
        local = self.game('receiver', 'orbit')
        wav = self.sound(self.source)
        archive.create_archive(self.source, self.zip, {'audio', 'cards'})
        plan = archive.plan_import(self.zip, self.recipient)
        (local.root / 'voice-profile.json').write_bytes(b'{"changed":true}')
        with self.assertRaises(FileExistsError):
            profile_import.apply_import(self.zip, plan, games=self.recipient)
        (local.root / 'voice-profile.json').unlink()
        plan = archive.plan_import(self.zip, self.recipient)
        before = self.snapshot(local.root)
        replace = os.replace

        def interrupted(src, dest):
            replace(src, dest)
            if Path(dest) == local.root / 'tts-cache' / wav.name:
                raise KeyboardInterrupt()

        with patch.object(profile_transaction.os, 'replace', side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            profile_import.apply_import(self.zip, plan, games=self.recipient)
        self.assertNotEqual(self.snapshot(local.root), before)
        profile_transaction.recover(self.recipient)
        self.assertEqual(self.snapshot(local.root), before)
        profile_transaction.recover(self.recipient)
        self.assertEqual(self.snapshot(local.root), before)

    def test_exception_after_new_game_rename_rolls_back_before_retry(self):
        self.sound(self.source)
        archive.create_archive(self.source, self.zip, {'cards', 'audio'})
        plan = archive.plan_import(self.zip, self.recipient)
        replace = profile_transaction.config_storage._atomic_replace

        def fail_commit(path, content):
            if path.name == profile_transaction.JOURNAL and json.loads(content)['state'] == 'committed':
                raise OSError('fixture commit failure')
            return replace(path, content)

        with patch.object(profile_transaction.config_storage, '_atomic_replace', side_effect=fail_commit):
            with self.assertRaisesRegex(OSError, 'fixture commit failure'):
                profile_import.apply_import(self.zip, plan, games=self.recipient)
        self.assertFalse((self.recipient / 'orbit').exists())
        self.assertTrue(profile_import.apply_import(self.zip, plan, games=self.recipient)['backup'].is_dir())

    def test_accept_assignment_skip_playback_and_keep_backup_outside_inventory(self):
        from scripts.portable_release import personal_game_roots
        local = self.game('receiver', 'orbit')
        for profile, voice, gain in ((self.source, 'incoming-voice', 3), (local, 'local-voice', 1)):
            cast = VoiceProfile.empty('orbit')
            cast.data['assignments']['captain'] = dict(primary_voice_id=voice, status='approved')
            cast.save(profile.voice_profile)
            write(profile.root / 'character-playback.json', dict(schema_version=1, characters={
                'captain': dict(gain_db=gain, boost_percent=0)}))
        before = local.voice_profile.read_bytes()
        playback = (local.root / 'character-playback.json').read_bytes()
        archive.create_archive(self.source, self.zip, {'voices'})
        plan = archive.plan_import(self.zip, self.recipient)
        result = profile_import.apply_import(self.zip, plan,
            {('assignment', 'captain'): 'accept_incoming', ('playback', 'captain'): 'skip'}, games=self.recipient)
        self.assertEqual(VoiceProfile.load(local.voice_profile).data['assignments']['captain']['primary_voice_id'],
                         'incoming-voice')
        self.assertEqual((local.root / 'character-playback.json').read_bytes(), playback)
        self.assertEqual((result['backup'] / 'before/voice-profile.json').read_bytes(), before)
        self.assertEqual(personal_game_roots(self.recipient.parent.parent), {'orbit': local.root})
