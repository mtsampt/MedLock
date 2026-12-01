import hashlib
import io
import json
import sqlite3
import zipfile

import pytest
from PIL import Image, ImageDraw, ImageFilter

from dev_capture.__main__ import create_app
from dev_capture.import_bundle import import_bundle
from medlock_lab.store import Store


def frame(offset):
    # Make an upright stopper edge and textured barrel, then mimic the Pi orientation.
    image = Image.new('RGB', (420, 640), '#dedede')
    draw = ImageDraw.Draw(image)
    draw.rectangle((177, 210, 242, 235), fill='#212121')
    draw.rectangle((178, 255, 241, 480), outline='#424242', width=3)
    draw.ellipse((195, 310 + offset, 216, 331 + offset), outline='#555555', width=2)
    buffer = io.BytesIO()
    image.rotate(-90, expand=True).save(buffer, format='JPEG')
    return buffer.getvalue()


class BenchCamera:
    simulated = False

    def __init__(self):
        self.count = 0
        self.fail_next = False

    def capture(self):
        if self.fail_next:
            self.fail_next = False
            raise OSError('camera disconnected')
        self.count += 1
        return frame(self.count * 10), 'camera.jpg'


def start(client, split='train'):
    response = client.post('/api/sessions', json={
        'name': 'Bench morning', 'syringe': 'S1', 'dock': 'D1',
        'split': split, 'fills': [1.5], 'repeats': 1,
    })
    assert response.status_code == 201
    return response.json


def capture(client, url, state):
    return client.post(url + '/capture', json={
        'slot': state['next']['slot'], 'previous': (state['pending'] or {}).get('id'),
    })


def save(client, url, state, label):
    return client.post(url + '/label', json={
        'photo': state['pending']['id'], 'label': label, 'reference_fill_ml': 1.48,
    })


def download(client, url, path):
    with client.get(url + '/export') as response:
        assert response.status_code == 200
        path.write_bytes(response.data)
    return path


def test_capture_resume_export_and_import(tmp_path):
    data = tmp_path / 'capture'
    camera = BenchCamera()
    client = create_app(data, camera, 90).test_client()
    status = start(client)
    url = '/api/sessions/' + status['id']
    draft = capture(client, url, status).json
    assert draft['pending']['has_crop']
    assert not draft['pending']['messages']

    client = create_app(data, camera, 90).test_client()
    assert client.get(url).json == draft
    camera.fail_next = True
    assert capture(client, url, draft).status_code == 503
    assert client.get(url).json == draft
    assert capture(client, url, status).status_code == 409
    assert client.get(f"{url}/photos/{draft['pending']['id']}/crop").mimetype == 'image/png'
    label = draft['next']['label']
    wrong = 'air' if label == 'no_air' else 'no_air'
    assert save(client, url, draft, wrong).status_code == 422

    status = save(client, url, draft, 'review').json
    assert status['review'] == 1 and status['accepted'] == 0
    assert status['next'] == draft['next']
    accepted_frame = capture(client, url, status).json
    status = save(client, url, accepted_frame, label).json
    assert status['accepted'] == 1 and status['next']['label'] == wrong
    assert save(client, url, accepted_frame, label).status_code == 409

    path = download(client, url, tmp_path / 'session.zip')
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        assert manifest['session']['rotation'] == 90
        review, photo = manifest['photos']
        assert review['label'] == 'review'
        assert photo['reference_fill_ml'] == 1.48
        assert hashlib.sha256(frame(20)).hexdigest() == photo['sha256']
        assert archive.read(photo['path']) == frame(20)

    lab = Store(tmp_path / 'lab')
    assert import_bundle(path, lab) == {'added': 1, 'duplicates': 0, 'review_skipped': 1}
    assert import_bundle(path, lab) == {'added': 0, 'duplicates': 1, 'review_skipped': 1}
    row, = lab.all()
    assert row['label'] == label
    assert row['session'] == 'capture:' + status['id']
    assert row['prep_group'] == photo['preparation_id']
    assert (lab.root / 'originals' / row['original_file']).read_bytes() == frame(20)
    assert json.loads(row['cleaning'])['original_height'] == 640

    final_draft = capture(client, url, status).json
    done = save(client, url, final_draft, wrong).json
    assert done['next'] is None and done['accepted'] == 2
    assert import_bundle(download(client, url, path), lab) == {
        'added': 1, 'duplicates': 1, 'review_skipped': 1,
    }


@pytest.mark.parametrize(('simulated', 'split'), [(False, 'evaluate'), (True, 'train')])
def test_held_out_and_replay_stay_out_of_training(tmp_path, simulated, split):
    camera = BenchCamera()
    camera.simulated = simulated
    client = create_app(tmp_path / 'capture', camera, 90).test_client()
    assert client.get('/', headers={'Host': 'pi.local'}).status_code == 403
    assert client.post('/api/sessions', json={}, headers={'Origin': 'https://other.example'}).status_code == 403
    status = start(client, split)
    url = '/api/sessions/' + status['id']
    draft = capture(client, url, status).json
    assert save(client, url, draft, draft['next']['label']).status_code == 200
    path = download(client, url, tmp_path / 'excluded.zip')
    lab = Store(tmp_path / 'lab')
    with pytest.raises(ValueError, match='Only Pi camera sessions marked for training'):
        import_bundle(path, lab)
    assert lab.all() == []


def test_study_preset_allocates_all_trials_and_resumes(tmp_path):
    from collections import Counter

    data = tmp_path / 'capture'
    camera = BenchCamera()
    client = create_app(data, camera, 90).test_client()
    payload = {'syringe': 'S1', 'dock': 'D1'}
    assert client.post('/api/study', json=payload).status_code == 201
    assert client.post('/api/study', json=payload).status_code == 409
    study = client.get('/api/sessions').json['study']
    assert [(part['split'], part['total']) for part in study] == [
        ('train', 60), ('train', 60), ('train', 60),
        ('evaluate', 80), ('evaluate', 80), ('edge', 30),
    ]

    totals = Counter()
    for part in study:
        status = client.get('/api/sessions/' + part['id']).json
        for condition in status['remaining']:
            assert condition['left'] == condition['total']
            totals[part['split'], condition['fill_ml'], condition['condition']] += condition['total']
    for fill in (0.5, 1, 1.5, 2, 2.5):
        for condition, train_count, test_count in (
            ('No air', 18, 16), ('Small bubble', 6, 4),
            ('Near-threshold bubble', 6, 6), ('Larger bubble', 6, 6),
        ):
            assert totals['train', fill, condition] == train_count
            assert totals['evaluate', fill, condition] == test_count
    assert totals['edge', 0, 'Empty syringe'] == 10
    assert totals['edge', 1.5, 'Lighting or glare'] == 10
    assert totals['edge', 1.5, 'Partial seating or misalignment'] == 10

    url = '/api/sessions/' + study[0]['id']
    start_state = client.get(url).json
    draft = capture(client, url, start_state).json
    client = create_app(data, camera, 90).test_client()
    assert client.get(url).json == draft
    saved = save(client, url, draft, draft['next']['label']).json
    assert saved['completed'] == 1
    assert sum(row['left'] for row in saved['remaining']) == 59
    assert client.get('/api/sessions').json['study'][0]['completed'] == 1
    lab = Store(tmp_path / 'lab')
    assert import_bundle(download(client, url, tmp_path / 'study-train.zip'), lab)['added'] == 1


def test_study_holdout_and_edge_failures_are_exported_and_never_imported(tmp_path):
    camera = BenchCamera()
    client = create_app(tmp_path / 'capture', camera, 90).test_client()
    assert client.post('/api/study', json={'syringe': 'S1', 'dock': 'D1'}).status_code == 201
    study = client.get('/api/sessions').json['study']
    url = '/api/sessions/' + study[3]['id']
    state = client.get(url).json
    air_ml = {'none': 0, 'below': 0.05, 'near': 0.10, 'above': 0.20}[state['next']['condition']]
    camera.fail_next = True
    assert capture(client, url, state).status_code == 503
    failed = {'slot': state['next']['slot'], 'photo': None,
              'reason': 'Camera failed', 'reference_air_ml': air_ml}
    response = client.post(url + '/unable', json=failed)
    assert response.status_code == 200
    assert response.json['unable'] == response.json['completed'] == 1
    assert client.post(url + '/unable', json=failed).status_code == 409

    next_draft = capture(client, url, response.json).json
    planned = next_draft['next']
    observed = 'no_air' if planned['label'] == 'air' else 'air'
    payload = {'photo': next_draft['pending']['id'], 'label': observed,
               'reference_air_ml': 0 if planned['label'] == 'air' else 0.25}
    assert client.post(url + '/label', json=payload).status_code == 422
    payload['reference_air_ml'] = {'none': 0, 'below': 0.05, 'near': 0.10, 'above': 0.20}[planned['condition']]
    assert client.post(url + '/label', json=payload).json['completed'] == 2

    heldout = download(client, url, tmp_path / 'holdout.zip')
    with zipfile.ZipFile(heldout) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        failure, = manifest['failures']
        assert failure['path'] is None
        assert failure['reference_air_ml'] == air_ml
        photo, = manifest['photos']
        assert photo['label'] == observed
        assert photo['reference_label'] == planned['label']
        assert manifest['plan'][photo['slot']]['condition'] == planned['condition']

    edge_url = '/api/sessions/' + study[-1]['id']
    edge = client.get(edge_url).json
    buffer = io.BytesIO()
    Image.new('RGB', (640, 420), '#dedede').save(buffer, format='JPEG')
    camera.capture = lambda: (buffer.getvalue(), 'edge.jpg')
    draft = capture(client, edge_url, edge).json
    assert not draft['pending']['has_crop']
    assert save(client, edge_url, draft, 'edge').json['completed'] == 1
    edge_zip = download(client, edge_url, tmp_path / 'edge.zip')
    lab = Store(tmp_path / 'lab')
    for path in (heldout, edge_zip):
        with pytest.raises(ValueError, match='Only Pi camera sessions marked for training'):
            import_bundle(path, lab)
    assert lab.all() == []


@pytest.mark.parametrize('split', ['train', 'evaluate'])
def test_soft_focus_requires_override_and_preserves_it(tmp_path, split):
    camera = BenchCamera()
    buffer = io.BytesIO()
    with Image.open(io.BytesIO(frame(20))) as source:
        source.filter(ImageFilter.GaussianBlur(2)).save(buffer, format='JPEG')
    camera.capture = lambda: (buffer.getvalue(), 'soft.jpg')
    client = create_app(tmp_path / 'capture', camera, 90).test_client()
    state = start(client, split)
    url = '/api/sessions/' + state['id']
    draft = capture(client, url, state).json
    assert draft['pending']['has_crop'] and draft['pending']['messages']
    assert draft['pending']['focus_override_allowed'] is True
    label = draft['next']['label']
    assert save(client, url, draft, label).status_code == 422
    response = client.post(url + '/label', json={
        'photo': draft['pending']['id'], 'label': label, 'focus_override': True,
    })
    assert response.json['completed'] == 1
    path = download(client, url, tmp_path / 'focus.zip')
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        photo, = manifest['photos']
        assert photo['focus_override'] is True
        assert photo['reference_air_ml'] is None
    lab = Store(tmp_path / 'lab')
    if split == 'evaluate':
        saved, = client.get(url + '/results').json['trials']
        assert saved['focus_override'] == 1
        with pytest.raises(ValueError, match='Only Pi camera sessions marked for training'):
            import_bundle(path, lab)
    else:
        assert import_bundle(path, lab)['added'] == 1
        assert 'accepted soft focus' in lab.all()[0]['label_basis']


def test_review_preserves_corrected_observation_and_leaves_trial_open(tmp_path):
    client = create_app(tmp_path / 'capture', BenchCamera(), 90).test_client()
    state = start(client)
    url = '/api/sessions/' + state['id']
    draft = capture(client, url, state).json
    observed = 'air' if state['next']['label'] == 'no_air' else 'no_air'
    response = client.post(url + '/label', json={
        'photo': draft['pending']['id'], 'label': 'review',
        'observed_label': observed, 'reference_fill_ml': 1.48,
    })
    assert response.json['next'] == state['next']
    path = download(client, url, tmp_path / 'review.zip')
    with zipfile.ZipFile(path) as archive:
        photo, = json.loads(archive.read('manifest.json'))['photos']
        assert photo['label'] == 'review' and photo['observed_label'] == observed
        assert photo['reference_fill_ml'] == 1.48 and not photo['focus_override']


def test_retakes_are_retained_and_full_backup_restores_originals_and_labels(tmp_path):
    data = tmp_path / 'live'
    client = create_app(data, BenchCamera(), 90).test_client()
    state = start(client)
    url = '/api/sessions/' + state['id']

    first = capture(client, url, state).json
    second = capture(client, url, first).json
    saved = save(client, url, second, second['next']['label']).json
    draft = capture(client, url, saved).json
    assert draft['completed'] == 1 and draft['pending']

    session_export = download(client, url, tmp_path / 'session.zip')
    with zipfile.ZipFile(session_export) as archive:
        archived, accepted = json.loads(archive.read('manifest.json'))['photos']
        assert archived['label'] == 'superseded'
        assert archive.read(archived['path']) == frame(10)
        assert archive.read(accepted['path']) == frame(20)
    lab = Store(tmp_path / 'lab')
    assert import_bundle(session_export, lab)['added'] == 1

    with sqlite3.connect(data / 'capture.sqlite3') as db:
        with pytest.raises(sqlite3.IntegrityError, match='photos are retained'):
            db.execute('DELETE FROM photos')
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            db.execute("UPDATE photos SET original = x'00'")

    restored_dir = tmp_path / 'restored'
    restored_dir.mkdir()
    with client.get('/api/backup') as response:
        assert response.status_code == 200
        assert 'attachment' in response.headers['Content-Disposition']
        restored_file = restored_dir / 'capture.sqlite3'
        restored_file.write_bytes(response.data)

    with sqlite3.connect(restored_file) as db:
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert db.execute('SELECT label, original FROM photos ORDER BY rowid').fetchall() == [
            ('superseded', frame(10)), (second['next']['label'], frame(20)), (None, frame(30)),
        ]
    restored = create_app(restored_dir, BenchCamera(), 90).test_client()
    assert restored.get(url).json == draft


def test_reopen_last_training_photo_preserves_original_and_reopens_slot(tmp_path):
    client = create_app(tmp_path / 'capture', BenchCamera(), 90).test_client()
    state = start(client)
    url = '/api/sessions/' + state['id']
    first = capture(client, url, state).json
    photo_id = first['pending']['id']
    saved = save(client, url, first, state['next']['label']).json
    assert saved['last_training_photo'] == photo_id
    draft = capture(client, url, saved).json
    assert draft['pending']['slot'] == 1

    reopened = client.post(url + '/reopen-last', json={'photo': photo_id})
    assert reopened.status_code == 200
    assert reopened.json['completed'] == 0
    assert reopened.json['next'] == state['next']
    assert reopened.json['pending'] is None
    assert client.post(url + '/reopen-last', json={'photo': photo_id}).status_code == 409

    redo = capture(client, url, reopened.json).json
    assert save(client, url, redo, state['next']['label']).json['completed'] == 1
    path = download(client, url, tmp_path / 'corrected.zip')
    with zipfile.ZipFile(path) as archive:
        original, superseded, replacement = json.loads(archive.read('manifest.json'))['photos']
        assert original['label'] == 'review' and original['observed_label'] == state['next']['label']
        assert superseded['label'] == 'superseded'
        assert replacement['label'] == state['next']['label']
        assert [archive.read(photo['path']) for photo in (original, superseded, replacement)] == [
            frame(10), frame(20), frame(30),
        ]
    lab = Store(tmp_path / 'lab')
    assert import_bundle(path, lab)['added'] == 1
    photo, = lab.all()
    assert (lab.root / 'originals' / photo['original_file']).read_bytes() == frame(30)

    heldout = start(client, 'evaluate')
    heldout_url = '/api/sessions/' + heldout['id']
    heldout_draft = capture(client, heldout_url, heldout).json
    saved = save(client, heldout_url, heldout_draft, heldout['next']['label']).json
    assert saved['last_training_photo'] is None
    assert client.post(heldout_url + '/reopen-last', json={
        'photo': heldout_draft['pending']['id'],
    }).status_code == 422


def test_quick_test_is_balanced_resumable_and_kept_out_of_training(tmp_path):
    client = create_app(tmp_path / 'capture', BenchCamera(), 90).test_client()
    endpoint = '/api/study/quick-test'
    assert client.post(endpoint, json={}).status_code == 422
    client.post('/api/study', json={'syringe': 'S1', 'dock': 'D1'})
    original_study = client.get('/api/sessions').json['study']

    quick = client.post(endpoint, json={}).json
    assert quick['split'] == 'evaluate' and quick['total'] == 60
    assert (quick['syringe'], quick['dock']) == ('S1', 'D1')
    for fill in (0.5, 1, 1.5, 2, 2.5):
        assert {row['condition']: row['left'] for row in quick['remaining'] if row['fill_ml'] == fill} == {
            'No air': 6, 'Small bubble': 2, 'Near-threshold bubble': 2, 'Larger bubble': 2,
        }

    url = '/api/sessions/' + quick['id']
    failed = client.post(url + '/unable', json={
        'slot': quick['next']['slot'], 'photo': None, 'reason': 'Camera did not return a frame',
    }).json
    assert failed['completed'] == 1 and failed['unable'] == 1
    assert client.post(endpoint, json={}).json == failed
    assert client.get('/api/sessions').json['study'] == original_study
    path = download(client, url, tmp_path / 'quick-test.zip')
    lab = Store(tmp_path / 'lab')
    with pytest.raises(ValueError, match='Only Pi camera sessions marked for training'):
        import_bundle(path, lab)


def test_heldout_results_are_available_incrementally_after_labels_are_saved(tmp_path):
    class Evaluator:
        metadata = {'version': 'frozen-test', 'threshold': .5}
        scored = 0

        def predict(self, image):
            assert image.size == (224, 224) and image.mode == 'RGB'
            self.scored += 1
            return {'label': 'air', 'air_score': .73}

    evaluator = Evaluator()
    client = create_app(tmp_path / 'capture', BenchCamera(), 90, evaluator=evaluator).test_client()
    training = start(client)
    assert client.get(f"/api/sessions/{training['id']}/results").status_code == 422

    client.post('/api/study', json={'syringe': 'S1', 'dock': 'D1'})
    session = client.post('/api/study/quick-test', json={}).json
    url = '/api/sessions/' + session['id']
    results = url + '/results'
    assert client.get(results).json['trials'] == []
    current_trial = session['next']
    frame_state = capture(client, url, session).json
    assert frame_state['pending']['has_crop']
    assert client.get(results + '/0').status_code == 404
    assert evaluator.scored == 0

    state = save(client, url, frame_state, current_trial['label']).json
    assert state['completed'] == 1 and state['total'] == 60
    summary = client.get(results).json
    assert summary['model'] == evaluator.metadata
    saved, = summary['trials']
    assert saved['photo_id'] == frame_state['pending']['id']
    assert saved['reference_label'] == saved['planned']['label'] == current_trial['label']
    assert client.get(results + '/0').json['prediction'] == {'label': 'air', 'air_score': .73}
    assert evaluator.scored == 1

    next_trial = state['next']
    assert client.post(url + '/unable', json={
        'slot': next_trial['slot'], 'photo': None, 'reason': 'Camera failed',
    }).status_code == 200
    unavailable = client.get(results).json['trials'][1]
    assert unavailable['photo_id'] is None and unavailable['reference_label'] is None
    assert unavailable['reason'] == 'Camera failed'
    assert client.get(results + '/1').json['prediction'] == {'label': 'unable', 'air_score': None}
    assert evaluator.scored == 1


def test_heldout_running_tally_counts_errors_and_reuses_predictions(tmp_path):
    class Evaluator:
        metadata = {'version': 'frozen-test', 'threshold': .5}
        labels = []
        calls = 0

        def predict(self, image):
            label = self.labels[self.calls]
            self.calls += 1
            return {'label': label, 'air_score': .7 if label == 'air' else .3}

    evaluator = Evaluator()
    client = create_app(tmp_path / 'capture', BenchCamera(), 90, evaluator=evaluator).test_client()
    response = client.post('/api/sessions', json={
        'name': 'Tally', 'dock': 'D1', 'syringe': 'S1', 'split': 'evaluate',
        'fills': [1.5], 'repeats': 2,
    })
    state = response.json
    url = '/api/sessions/' + state['id']
    results = url + '/results'
    assert client.get(results + '/tally').json['tally']['percent_correct'] is None

    seen = set()
    for number in range(1, 5):
        actual = state['next']['label']
        predicted = actual if actual in seen else {'air': 'no_air', 'no_air': 'air'}[actual]
        seen.add(actual)
        evaluator.labels.append(predicted)
        draft = capture(client, url, state).json
        state = save(client, url, draft, actual).json
        tally = client.get(results + '/tally').json['tally']
        assert tally['recorded'] == tally['reference_total'] == number
        assert client.get(f'{results}/{number - 1}').json['prediction']['label'] == predicted
        assert evaluator.calls == number

    assert tally == {'correct': 2, 'missed_air': 1, 'false_air': 1, 'unable': 0,
                     'unconfirmed': 0, 'reference_air': 2, 'reference_no_air': 2,
                     'recorded': 4, 'reference_total': 4, 'percent_correct': 50.0,
                     'demo_passed': 2, 'demo_percent_passed': 50.0,
                     'air_benchmark': {'threshold_ml': .10, 'detected': 0, 'total': 0, 'percent_detected': None}}


def test_tally_counts_confirmed_unable_air_as_a_miss(tmp_path, monkeypatch):
    import random

    class Evaluator:
        metadata = {'version': 'frozen-test', 'threshold': .5}

    monkeypatch.setattr(random.SystemRandom, 'shuffle', lambda self, plan: plan.sort(
        key=lambda trial: trial.get('label') != 'air',
    ))
    client = create_app(tmp_path / 'capture', BenchCamera(), 90, evaluator=Evaluator()).test_client()
    client.post('/api/study', json={'syringe': 'S1', 'dock': 'D1'})
    state = client.post('/api/study/quick-test', json={}).json
    url = '/api/sessions/' + state['id']
    assert state['next']['condition'] == 'below'
    state = client.post(url + '/unable', json={
        'slot': state['next']['slot'], 'photo': None, 'reason': 'Camera unavailable',
        'reference_air_ml': .05,
    }).json
    client.post(url + '/unable', json={
        'slot': state['next']['slot'], 'photo': None, 'reason': 'Reference unconfirmed',
    })
    tally = client.get(url + '/results/tally').json['tally']
    assert tally['recorded'] == tally['unable'] == 2
    assert tally['reference_total'] == tally['missed_air'] == tally['unconfirmed'] == 1
    assert tally['percent_correct'] == 0.0
    assert tally['demo_passed'] == 0


def test_air_benchmark_uses_measured_threshold_and_preserves_overall_accuracy(tmp_path, monkeypatch):
    import random

    class Evaluator:
        metadata = {'version': 'frozen-test', 'threshold': .5}
        labels = iter(('no_air', 'air', 'no_air', 'air'))

        def predict(self, image):
            label = next(self.labels)
            return {'label': label, 'air_score': .7 if label == 'air' else .3}

    monkeypatch.setattr(random.SystemRandom, 'shuffle', lambda self, plan: plan.sort(
        key=lambda trial: trial.get('label') != 'air',
    ))
    client = create_app(tmp_path / 'capture', BenchCamera(), 90, evaluator=Evaluator()).test_client()
    state = client.post('/api/sessions', json={
        'name': 'Threshold', 'syringe': 'S1', 'dock': 'D1', 'split': 'evaluate',
        'fills': [1.5], 'repeats': 4,
    }).json
    url = '/api/sessions/' + state['id']
    for measured in (.09, .10, .20, None):
        draft = capture(client, url, state).json
        state = client.post(url + '/label', json={
            'photo': draft['pending']['id'], 'label': 'air', 'reference_air_ml': measured,
        }).json
    tally = client.get(url + '/results/tally').json['tally']
    assert tally['percent_correct'] == 50.0 and tally['missed_air'] == 2
    assert tally['demo_passed'] == 3 and tally['demo_percent_passed'] == 75.0
    assert tally['air_benchmark'] == {
        'threshold_ml': .10, 'detected': 1, 'total': 2, 'percent_detected': 50.0,
    }

    client.post('/api/study', json={'syringe': 'S1', 'dock': 'D1'})
    state = client.post('/api/study/quick-test', json={}).json
    quick_url = '/api/sessions/' + state['id']
    for measured in (.05, .09, .10):
        state = client.post(quick_url + '/unable', json={
            'slot': state['next']['slot'], 'photo': None, 'reason': 'Camera unavailable',
            'reference_air_ml': measured,
        }).json
    tally = client.get(quick_url + '/results/tally').json['tally']
    assert tally['missed_air'] == tally['unable'] == 3
    assert tally['air_benchmark'] == {
        'threshold_ml': .10, 'detected': 0, 'total': 1, 'percent_detected': 0.0,
    }


def test_holdout_cannot_override_a_missing_crop(tmp_path):
    camera = BenchCamera()
    buffer = io.BytesIO()
    Image.new('RGB', (640, 420), '#dedede').save(buffer, format='JPEG')
    camera.capture = lambda: (buffer.getvalue(), 'blank.jpg')
    client = create_app(tmp_path / 'capture', camera, 90).test_client()
    session = start(client, 'evaluate')
    url = '/api/sessions/' + session['id']
    draft = capture(client, url, session).json
    assert not draft['pending']['has_crop'] and not draft['pending']['focus_override_allowed']
    response = client.post(url + '/label', json={
        'photo': draft['pending']['id'], 'label': session['next']['label'], 'focus_override': True,
    })
    assert response.status_code == 422
    assert client.get(url).json['completed'] == 0
