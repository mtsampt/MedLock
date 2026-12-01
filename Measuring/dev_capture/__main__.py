from __future__ import annotations

import argparse
import io
import subprocess
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from flask import Flask, jsonify, request, send_file
from PIL import Image
from waitress import serve

from medlock_device.runtime import Engine, PiCamera, ReplayCamera
from .backup import snapshot
from .plans import AIR_BENCHMARK_ML
from .store import CaptureStore, Conflict


def create_app(data, camera, rotation, *, evaluator=None):
    source = 'replay' if camera.simulated else 'pi-camera'
    store = CaptureStore(data, rotation, source)
    app = Flask(__name__)
    app.config['MAX_CONTENT_LENGTH'] = 16 * 1024
    model_lock = Lock()
    model = ({key: evaluator.metadata[key] for key in ('version', 'threshold')}
             if evaluator is not None else None)

    @lru_cache(maxsize=256)
    def score_crop(session_id, photo_id):
        crop = store.image(session_id, photo_id, 'crop')
        with Image.open(io.BytesIO(crop)) as image:
            return evaluator.predict(image.convert('RGB'))

    def predict_trial(session_id, trial):
        if trial['reason'] or not trial['has_crop']:
            return {'label': 'unable', 'air_score': None}
        if evaluator is None:
            return None
        with model_lock:
            return score_crop(session_id, trial['photo_id'])

    @app.before_request
    def local_requests():
        if urlsplit(f'//{request.host}').hostname not in ('127.0.0.1', 'localhost'):
            return jsonify(error='Open the tool through your localhost SSH tunnel.'), 403
        if request.method == 'POST':
            origin = request.headers.get('Origin')
            if origin and origin != request.host_url.rstrip('/'):
                return jsonify(error='Open the tool in its own browser window.'), 403
            if not request.is_json:
                return jsonify(error='Send a JSON request.'), 415

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 409 if isinstance(error, Conflict) else 422

    @app.errorhandler(KeyError)
    def missing(error):
        return jsonify(error='Session or photo not found.'), 404

    @app.errorhandler(500)
    def unexpected(error):
        return jsonify(error='The operation failed. Check the capture server terminal.'), 500

    @app.get('/')
    def index():
        return app.send_static_file('index.html')

    @app.get('/api/backup')
    def backup():
        filename = f"medlock-capture-backup-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.sqlite3"
        return send_file(snapshot(store.path), mimetype='application/vnd.sqlite3', as_attachment=True,
                         download_name=filename)

    @app.get('/api/sessions')
    def sessions():
        return jsonify(sessions=store.sessions(), study=store.study(), rotation=rotation, source=source)

    @app.post('/api/study')
    def start_study():
        body = request.get_json()
        if not isinstance(body, dict):
            raise ValueError('Provide the syringe and dock IDs.')
        return jsonify(store.status(store.start_study(body))), 201

    @app.post('/api/study/quick-test')
    def start_quick_test():
        return jsonify(store.status(store.start_quick_test()))

    @app.post('/api/sessions')
    def create():
        body = request.get_json()
        if not isinstance(body, dict):
            raise ValueError('Provide session settings.')
        return jsonify(store.status(store.create(body))), 201

    @app.get('/api/sessions/<session_id>')
    def status(session_id):
        return jsonify(store.status(session_id))

    @app.post('/api/sessions/<session_id>/capture')
    def capture(session_id):
        body = request.get_json()
        if not isinstance(body, dict) or type(body.get('slot')) is not int:
            raise ValueError('Choose the current preparation.')
        try:
            return jsonify(store.capture(session_id, body['slot'], body.get('previous'), camera))
        except (OSError, subprocess.SubprocessError) as exc:
            app.logger.warning('Camera capture failed: %s', exc)
            return jsonify(error='Camera capture failed. Check the Pi camera connection and close other camera programs.'), 503

    @app.post('/api/sessions/<session_id>/label')
    def label(session_id):
        body = request.get_json()
        if not isinstance(body, dict):
            raise ValueError('Provide a photo and label.')
        return jsonify(store.label(session_id, body.get('photo'), body.get('label'),
                                   body.get('reference_fill_ml'), body.get('reference_air_ml'),
                                   focus_override=body.get('focus_override', False),
                                   observed_label=body.get('observed_label')))

    @app.post('/api/sessions/<session_id>/reopen-last')
    def reopen_last(session_id):
        body = request.get_json()
        if not isinstance(body, dict) or not isinstance(body.get('photo'), str):
            raise ValueError('Choose the last accepted training photo.')
        return jsonify(store.reopen_last_training_photo(session_id, body['photo']))

    @app.post('/api/sessions/<session_id>/unable')
    def record_unable(session_id):
        body = request.get_json()
        if not isinstance(body, dict) or type(body.get('slot')) is not int:
            raise ValueError('Choose the current preparation.')
        return jsonify(store.record_unable(session_id, body['slot'], body.get('photo'), body.get('reason'),
                                           body.get('reference_fill_ml'), body.get('reference_air_ml')))

    @app.get('/api/sessions/<session_id>/results')
    def results(session_id):
        return jsonify(model=model, trials=store.evaluation_trials(session_id))

    @app.get('/api/sessions/<session_id>/results/<int:slot>')
    def result(session_id, slot):
        trial = next((item for item in store.evaluation_trials(session_id) if item['slot'] == slot), None)
        if trial is None:
            raise KeyError(slot)
        return jsonify(prediction=predict_trial(session_id, trial))

    @app.get('/api/sessions/<session_id>/results/tally')
    def results_tally(session_id):
        trials = store.evaluation_trials(session_id)
        if evaluator is None:
            return jsonify(tally=None)
        counts = {'correct': 0, 'missed_air': 0, 'false_air': 0, 'unable': 0,
                  'unconfirmed': 0, 'reference_air': 0, 'reference_no_air': 0}
        eligible = detected = demo_passed = 0
        for trial in trials:
            reference = trial['reference_label']
            prediction = predict_trial(session_id, trial)['label']
            counts['unable'] += prediction == 'unable'
            measured_air = trial['reference_air_ml']
            if measured_air is not None and measured_air >= AIR_BENCHMARK_ML:
                eligible += 1
                detected += prediction == 'air'
            if reference is None:
                counts['unconfirmed'] += 1
                continue
            counts['reference_' + reference] += 1
            counts['correct'] += prediction == reference
            counts['missed_air'] += reference == 'air' and prediction != 'air'
            counts['false_air'] += reference == 'no_air' and prediction == 'air'
            small_bubble = reference == 'air' and (
                measured_air < AIR_BENCHMARK_ML if measured_air is not None
                else trial['planned'].get('condition') == 'below'
            )
            demo_passed += prediction == reference or (small_bubble and prediction == 'no_air')
        total = counts['reference_air'] + counts['reference_no_air']
        percent_correct = round(100 * counts['correct'] / total, 1) if total else None
        benchmark = {'threshold_ml': AIR_BENCHMARK_ML, 'detected': detected, 'total': eligible,
                     'percent_detected': round(100 * detected / eligible, 1) if eligible else None}
        return jsonify(tally={**counts, 'recorded': len(trials), 'reference_total': total,
                              'percent_correct': percent_correct, 'air_benchmark': benchmark,
                              'demo_passed': demo_passed,
                              'demo_percent_passed': round(100 * demo_passed / total, 1) if total else None})

    @app.get('/api/sessions/<session_id>/photos/<photo_id>/<kind>')
    def image(session_id, photo_id, kind):
        data = store.image(session_id, photo_id, kind)
        return send_file(io.BytesIO(data), mimetype='image/png' if kind == 'crop' else 'image/jpeg')

    @app.get('/api/sessions/<session_id>/export')
    def export(session_id):
        status = store.status(session_id)
        prefix = f'medlock-capture-{status["split"]}' if status['study_slot'] else 'medlock-capture'
        return send_file(store.export(session_id), mimetype='application/zip', as_attachment=True,
                         download_name=f'{prefix}-{session_id}.zip')

    return app


def main():
    parser = argparse.ArgumentParser(description='MedLock development-only syringe photo collector')
    parser.add_argument('--rotation', type=int, choices=(0, 90, 180, 270), required=True,
                        help='Use the same counterclockwise rotation as the measuring station.')
    parser.add_argument('--port', type=int, default=8790)
    parser.add_argument('--data', type=Path, default=Path.home() / '.local/share/medlock-capture')
    parser.add_argument('--bundle', type=Path, help='Frozen Pi model bundle used to review saved held-out trials.')
    parser.add_argument('--replay', type=Path, help='Use saved images for a dry run. Replay bundles cannot be imported.')
    args = parser.parse_args()
    camera = ReplayCamera(args.replay) if args.replay else PiCamera()
    evaluator = Engine(args.bundle) if args.bundle else None
    print(f'MedLock Capture on http://127.0.0.1:{args.port} ({camera.mode})', flush=True)
    serve(create_app(args.data, camera, args.rotation, evaluator=evaluator), host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
