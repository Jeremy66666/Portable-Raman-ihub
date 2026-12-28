"""Compare a saved lab Review and five predictions with the iHub 07 and CSV references.

Run on the Raman PC. By default this is read-only. Use --record to attach the
pointwise comparison to the local iHub reference after all checks succeed.
"""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re

LAB = Path(__file__).resolve().parent
ROOT = Path(os.environ.get('RAMAN_ROOT', LAB.parent)).resolve()
EXPERIMENTS = ROOT / 'Machine_Learning' / 'experiments'
REF = LAB / 'ihub_reference.json'
VOTES = {
    'pca_svm': (0, 'pca_svm'), 'cnn': (0, 'cnn'), 'transformer': (0, 'transformer'),
    'baseline_svm': (1, 'pca_svm'), 'baseline_deepcnn': (1, 'deepcnn'),
    'baseline_transformer': (1, 'ramanformer'),
}


def replay_ids(ref):
    """Use the locally recorded review and five prediction runs."""
    audit = ref.get('audit', {})
    predictions = audit.get('predictions')
    if not audit.get('review_id') or not isinstance(predictions, list) or len(predictions) != 5:
        raise ValueError('Provide --jobs with one review ID and five prediction IDs.')
    return [audit['review_id'], *predictions]


def job(key, action):
    if not re.fullmatch('[a-f0-9]{32}', key):
        raise ValueError('Use the full local run ID.')
    data = json.loads((LAB / 'runs' / (key + '.json')).read_bytes())
    if (data['id'], data['action'], data['status']) != (key, action, 'completed'):
        raise ValueError('Expected a completed ' + action + ' run.')
    return data['result']


def index(records):
    rows = {}
    for row in records:
        key = (row['session'], int(row['point']))
        if key in rows:
            raise ValueError(f'Duplicate scan and point {key}')
        rows[key] = row
    return rows


def verify(ids, ref):
    summary = job(ids[0], 'review')
    for name, field in [('review', 'message'), ('analysis', 'analysis_text'), ('baseline', 'baseline_text')]:
        if summary[field] != ref[name]:
            raise ValueError('iHub 07 output does not match ' + name)
    votes = index(r for key in ids[1:] for r in job(key, 'predict')['rows'])
    grids = {s for s, _ in votes}
    if len(grids) != 15 or set(votes) != {(s, p) for s in grids for p in range(1, 401)}:
        raise ValueError('Expected 15 complete grids of 400 points.')
    tables, digests = [], {}
    for version in ['pure_300ms_v2_2_20261228', 'pure_baseline_v1']:
        file = EXPERIMENTS / version / 'run_01' / 'training_replay.csv'
        digests[version] = hashlib.sha256(file.read_bytes()).hexdigest()
        with file.open(encoding='utf-8-sig', newline='') as stream:
            table = index(csv.DictReader(stream))
        if table.keys() != votes.keys():
            raise ValueError('Coverage differs from the original replay table.')
        tables.append(table)
    correct, errors, labels = Counter(), Counter(), Counter()
    reviewed = 0
    for key, row in votes.items():
        original, baseline = (t[key] for t in tables)
        if any(original[k] != baseline[k] for k in ('label', 'counts_sha256', 'dark_sha256')):
            raise ValueError(f'The two references differ at {key}')
        labels[original['label']] += 1
        for vote, (n, col) in VOTES.items():
            errors[vote] += int(row[vote] != tables[n][key][col])
            correct[vote] += int(row[vote] == original['label'])
        errors['joint_qc'] += int(row['screening'] != original['screening'])
        reviewed += int(row['screening'] != 'PASS')
    if sorted(labels.values()) != [2000, 2000, 2000] or sum(errors.values()):
        raise ValueError(f'Unexpected class balance or differences. {labels} / {errors}')
    return dict(verified_at=datetime.now(timezone.utc).isoformat(), ihub_run=ref['run_id'],
                review_id=ids[0], predictions=ids[1:], spectra=len(votes), labels=labels,
                classifications=len(votes)*len(VOTES), correct=correct, differences=errors,
                flagged=reviewed, replay_sha256=digests)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--record', action='store_true')
    parser.add_argument('--jobs', nargs=6, help='One review and five prediction IDs')
    args = parser.parse_args()
    if not REF.is_file():
        parser.error('Add the local Campaign 07 outputs to ihub_reference.json before verification.')
    reference = json.loads(REF.read_bytes())
    try:
        ids = args.jobs or replay_ids(reference)
    except ValueError as error:
        parser.error(str(error))
    audit = verify(ids, reference)
    print(json.dumps(audit, indent=2))
    if args.record:
        reference['audit'] = audit
        tmp = REF.with_suffix('.new')
        with tmp.open('x', encoding='utf-8') as out:
            json.dump(reference, out, indent=2)
            out.write('\n')
        tmp.replace(REF)
