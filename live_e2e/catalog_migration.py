"""Project reviewed legacy headers without changing the on-disk owner catalog."""

import copy


def project_catalog(data, defaults):
    if not defaults:
        return data
    data = copy.deepcopy(data)
    characters = {row['id']: row for row in data['characters']}
    ordinary = defaults.get('cast_labels', {})
    exact = defaults.get('exact_headers', {})
    for key, labels in {**ordinary, **exact}.items():
        if key not in characters:
            row = dict(id=key, display_name=labels[0], aliases=[], gender=None,
                       tier='unknown', scope='unknown', voice_id=None, voice_name=None,
                       voice_status='unassigned')
            data['characters'].append(row)
            characters[key] = row
        row = characters[key]
        row['aliases'] = list(dict.fromkeys([*row['aliases'], *labels]))
        row['approved_speaker_header'] = True
        if key in exact:
            row.setdefault('identity_evidence', defaults.get('exact_label_evidence'))
        else:
            row['identity_evidence'] = defaults.get('ordinary_label_evidence')
    return data
