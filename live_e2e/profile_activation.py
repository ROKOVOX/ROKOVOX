"""Explicit offline user-profile activation. No provider/cache/device imports.

Plan by default; --apply requires caller-supplied source/destination fingerprints.
Canonical catalog sync is a separate opt-in, independent of assignment labels.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import tempfile

from .registry import CharacterRegistry
from .game_profile import GameProfile
from .voice_profiles import VoiceProfile


def fingerprint(path):
    path=Path(path)
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else 'missing'


def routing_table(catalog, profile):
    routed=copy.deepcopy(catalog).use_profile(profile)
    rows=[]
    for key,entry in profile.data['assignments'].items():
        known=key in catalog.characters
        pending=('provisional_identity' if entry.get('identity_status')=='provisional' else
                 'catalog_id_missing' if not known else None)
        rows.append(dict(character_id=key,known_catalog_id=known,
                         trusted_label=catalog.characters[key]['display_name'] if known else None,
                         primary_voice_id=entry['primary_voice_id'],
                         backup_voice_id=entry.get('backup_voice_id'),
                         voice_status=entry['status'],status='PENDING' if pending else 'ACTIVE',
                         reason=pending or 'known_catalog_identity; accepted label required',
                         resolved_voice_id=routed.resolve(key).voice_id,
                         scope=catalog.character_scope(key)))
    return rows


def activate(source, target, catalog_path, *, expected_source, expected_target,
             catalog_template=None, expected_catalog=None, apply=False, game_id=None):
    source,target,catalog_path=map(Path,(source,target,catalog_path))
    if source.resolve()==target.resolve():
        raise ValueError('Source must be preserved separately')
    if fingerprint(source)!=expected_source:
        raise FileExistsError('Source profile conflict')
    context = GameProfile.open(catalog_path.parent, catalog=catalog_path, legacy_game_id=game_id)
    incoming=VoiceProfile.load(source, game_id=context.game_id)
    # Never overwrite unreadable/corrupt user data with a guessed empty profile.
    if fingerprint(target)!=expected_target:
        raise FileExistsError('User profile conflict')
    current=VoiceProfile.load(target, game_id=context.game_id) if target.exists() else VoiceProfile.empty(context.game_id)
    catalog=CharacterRegistry(context=context)
    if catalog_template is not None:
        if expected_catalog is None or fingerprint(catalog_path)!=expected_catalog:
            raise FileExistsError('Character catalog conflict')
        trusted=CharacterRegistry(catalog_template, context=context)
        # Identity data comes ONLY from the separately reviewed catalog.
        # Profile names/status cannot mint IDs or aliases.
        for item in trusted.data['characters']:
            if item['id'] not in catalog.characters:
                clean=copy.deepcopy(item)
                if clean.get('voice_id') or clean.get('voice_name'):
                    raise ValueError('Catalog sync cannot contain voice assignments')
                catalog.data['characters'].append(clean)
        # Reuse the actual Registry validator/alias index, including in plan mode.
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/'characters.json'
            path.write_text(json.dumps(catalog.data),encoding='utf-8')
            catalog=CharacterRegistry(path, context=context)
            catalog.path=catalog_path
    data=copy.deepcopy(catalog.migrate_local_cast(current).data)
    data['display_name']=incoming.data['display_name']
    data['assignments'].update(copy.deepcopy(incoming.data['assignments']))
    merged=VoiceProfile(data)
    result=dict(applied=False,source_sha256=expected_source,
                profile_before_sha256=expected_target,rows=routing_table(catalog,incoming))
    if not apply:return result
    # Single-app writer: repeat conflict checks immediately before modification.
    if fingerprint(source)!=expected_source or fingerprint(target)!=expected_target:
        raise FileExistsError('Activation conflict')
    if catalog_template is not None:
        if fingerprint(catalog_path)!=expected_catalog:
            raise FileExistsError('Character catalog conflict')
        before=catalog_path.read_bytes()
        if json.loads(before)!=catalog.data:
            backup=catalog_path.with_name('characters.before-f21b.json')
            if not backup.exists():
                with backup.open('xb') as stream:stream.write(before)
            catalog.save()  # Existing validation + atomic catalog replace.
    if merged.data!=current.data:
        merged.save(target,expected_sha256=None if expected_target=='missing' else expected_target)
    result.update(applied=True,profile_after_sha256=fingerprint(target))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--target',type=Path,required=True)
    parser.add_argument('--catalog',type=Path,required=True)
    parser.add_argument('--source-sha256',required=True)
    parser.add_argument('--expected-profile-sha256',required=True)
    parser.add_argument('--catalog-template',type=Path)
    parser.add_argument('--expected-catalog-sha256')
    parser.add_argument('--game-id', help='Explicit ID for a legacy catalog')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    result=activate(args.source,args.target,args.catalog,expected_source=args.source_sha256,
                    expected_target=args.expected_profile_sha256,catalog_template=args.catalog_template,
                    expected_catalog=args.expected_catalog_sha256,apply=args.apply)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
