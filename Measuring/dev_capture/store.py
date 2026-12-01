"""Persistent bench collection sessions and original camera frames."""
from __future__ import annotations

import hashlib
import io
import itertools
import json
import random
import sqlite3
import sys
import uuid
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryFile

from medlock_lab.imaging import SOFT_FOCUS_WARNING, ImageProblem, clean, decode, pixel_hash
from medlock_lab.store import now

from .plans import QUICK_TEST, QUICK_TEST_SLOT, STUDY_SESSIONS, matches_air_band, remaining_by_condition, study_plan

BUNDLE_FORMAT = 'medlock-capture-v1'
LABELS = ('air', 'no_air')
ACCEPTED = (*LABELS, 'edge')


class Conflict(ValueError):
    pass


def required_text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
        raise ValueError(f'{name} must be between 1 and 80 characters.')
    return value.strip()


def fill_volume(value):
    if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max:
        raise ValueError('Fill volumes must be finite, non-negative numbers.')
    return float(value)


def photo_bytes(image, format):
    buffer = io.BytesIO()
    image.save(buffer, format=format)
    return buffer.getvalue()


class CaptureStore:
    def __init__(self, folder: Path, rotation: int, source: str):
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / 'capture.sqlite3'
        self.rotation = rotation
        self.source = source
        with self.db() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, syringe TEXT NOT NULL,
                    dock TEXT NOT NULL, split TEXT NOT NULL, created TEXT NOT NULL,
                    rotation INTEGER NOT NULL, source TEXT NOT NULL, plan TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS photos (
                    id TEXT PRIMARY KEY, session TEXT NOT NULL REFERENCES sessions(id),
                    slot INTEGER NOT NULL, captured TEXT NOT NULL, label TEXT,
                    reference_fill_ml REAL, digest TEXT NOT NULL, pixel_hash TEXT NOT NULL,
                    original BLOB NOT NULL, suffix TEXT NOT NULL, preview BLOB NOT NULL, crop BLOB,
                    messages TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS photos_session_slot ON photos(session, slot);
                CREATE UNIQUE INDEX IF NOT EXISTS one_pending_frame
                    ON photos(session) WHERE label IS NULL;
                CREATE TRIGGER IF NOT EXISTS retain_capture_photos
                    BEFORE DELETE ON photos
                    BEGIN
                        SELECT RAISE(ABORT, 'Capture photos are retained');
                    END;
                CREATE TRIGGER IF NOT EXISTS retain_capture_originals
                    BEFORE UPDATE OF original, digest, pixel_hash ON photos
                    BEGIN
                        SELECT RAISE(ABORT, 'Original camera bytes are immutable');
                    END;
            """)
        with self.db(write=True) as db:
            if 'study_slot' not in {row['name'] for row in db.execute('PRAGMA table_info(sessions)')}:
                db.execute('ALTER TABLE sessions ADD COLUMN study_slot TEXT')
            photo_columns = {row['name'] for row in db.execute('PRAGMA table_info(photos)')}
            if 'reference_air_ml' not in photo_columns:
                db.execute('ALTER TABLE photos ADD COLUMN reference_air_ml REAL')
            if 'focus_override' not in photo_columns:
                db.execute('ALTER TABLE photos ADD COLUMN focus_override INTEGER NOT NULL DEFAULT 0')
            if 'review_observed_label' not in photo_columns:
                db.execute('ALTER TABLE photos ADD COLUMN review_observed_label TEXT')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS one_study_slot ON sessions(source, study_slot)')
            db.execute("""
                CREATE TABLE IF NOT EXISTS failures (
                    session TEXT NOT NULL REFERENCES sessions(id), slot INTEGER NOT NULL,
                    recorded TEXT NOT NULL, reason TEXT NOT NULL,
                    reference_fill_ml REAL, reference_air_ml REAL,
                    photo_id TEXT REFERENCES photos(id), PRIMARY KEY (session, slot)
                )
            """)

    @contextmanager
    def db(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=25)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db

    def create(self, body):
        name = required_text(body.get('name'), 'Session name')
        syringe = required_text(body.get('syringe'), 'Syringe ID')
        dock = required_text(body.get('dock'), 'Dock ID')
        split = body.get('split')
        if split not in ('train', 'evaluate'):
            raise ValueError('Choose training or held-out evaluation.')
        fills = body.get('fills')
        repeats = body.get('repeats')
        if not isinstance(fills, list) or not 1 <= len(fills) <= 10:
            raise ValueError('Enter between 1 and 10 fill volumes.')
        fills = [fill_volume(value) for value in fills]
        if len(set(fills)) != len(fills):
            raise ValueError('Enter each fill level once.')
        if type(repeats) is not int or not 1 <= repeats <= 25:
            raise ValueError('Choose 1 to 25 preparations per combination.')
        plan = [
            {'fill_ml': fill, 'label': label, 'replicate': replicate}
            for fill, label, replicate in itertools.product(fills, LABELS, range(1, repeats + 1))
        ]
        with self.db(write=True) as db:
            return self._insert_session(db, name, syringe, dock, split, plan)

    def _insert_session(self, db, name, syringe, dock, split, plan, study_slot=None):
        random.SystemRandom().shuffle(plan)
        session_id = uuid.uuid4().hex
        db.execute(
            'INSERT INTO sessions (id, name, syringe, dock, split, created, rotation, source, plan, study_slot) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (session_id, name, syringe, dock, split, now(), self.rotation, self.source, json.dumps(plan), study_slot),
        )
        return session_id

    def start_study(self, body):
        syringe = required_text(body.get('syringe'), 'Syringe ID')
        dock = required_text(body.get('dock'), 'Dock ID')
        with self.db(write=True) as db:
            if db.execute('SELECT 1 FROM sessions WHERE source=? AND study_slot IS NOT NULL', (self.source,)).fetchone():
                raise Conflict('This study already exists. Open one of its sessions to continue.')
            for slot, (name, split, counts) in STUDY_SESSIONS.items():
                session_id = self._insert_session(db, name, syringe, dock, split, study_plan(split, counts), slot)
                if slot == 'train-1':
                    first = session_id
            return first

    def start_quick_test(self):
        with self.db(write=True) as db:
            saved = db.execute(
                'SELECT id FROM sessions WHERE source=? AND study_slot=?', (self.source, QUICK_TEST_SLOT),
            ).fetchone()
            if saved is not None:
                return saved['id']
            setup = db.execute(
                "SELECT syringe, dock FROM sessions WHERE source=? AND study_slot='train-1'", (self.source,),
            ).fetchone()
            if setup is None:
                raise ValueError('Start the study first so the quick test can use its syringe and dock.')
            name, split, counts = QUICK_TEST
            return self._insert_session(
                db, name, setup['syringe'], setup['dock'], split, study_plan(split, counts), QUICK_TEST_SLOT,
            )

    def sessions(self):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                'SELECT id, name, split, source, created, study_slot FROM sessions ORDER BY rowid DESC'
            )]

    def study(self):
        with self.db() as db:
            db.execute('BEGIN')
            session_ids = dict(db.execute(
                'SELECT study_slot, id FROM sessions WHERE source=? AND study_slot IS NOT NULL', (self.source,),
            ).fetchall())
            result = []
            for slot in STUDY_SESSIONS:
                if slot in session_ids:
                    status = self._status(db, session_ids[slot])
                    result.append({key: status[key] for key in ('id', 'name', 'split', 'total', 'completed', 'unable')})
            return result

    def _status(self, db, session_id):
        row = db.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
        if row is None:
            raise KeyError(session_id)
        session = dict(row)
        plan = json.loads(session.pop('plan'))
        rows = db.execute(
            'SELECT id, slot, label, reference_fill_ml, captured, messages, crop IS NOT NULL AS has_crop '
            'FROM photos WHERE session=? ORDER BY rowid', (session_id,),
        ).fetchall()
        accepted = {row['slot'] for row in rows if row['label'] in ACCEPTED}
        last_training_photo = next(
            (row['id'] for row in reversed(rows) if row['label'] in LABELS), None,
        ) if session['split'] == 'train' else None
        failures = {row[0] for row in db.execute('SELECT slot FROM failures WHERE session=?', (session_id,))}
        completed = accepted | failures
        index = next((i for i in range(len(plan)) if i not in completed), None)
        pending = next((dict(row) for row in rows if row['label'] is None), None)
        if pending:
            pending['messages'] = json.loads(pending['messages'])
            pending['focus_override_allowed'] = (
                session['split'] in ('train', 'evaluate') and bool(pending['has_crop'])
                and pending['messages'] == [SOFT_FOCUS_WARNING]
            )
        review = sum(row['label'] == 'review' for row in rows)
        return {
            **session, 'total': len(plan), 'accepted': len(accepted), 'review': review,
            'completed': len(completed), 'unable': len(failures),
            'remaining': remaining_by_condition(plan, completed),
            'next': None if index is None else {'slot': index, **plan[index]},
            'pending': pending, 'last_training_photo': last_training_photo,
            'capture_matches': session['rotation'] == self.rotation and session['source'] == self.source,
        }

    def status(self, session_id):
        with self.db() as db:
            db.execute('BEGIN')
            return self._status(db, session_id)

    def capture(self, session_id, slot, previous, camera):
        with self.db(write=True) as db:
            status = self._status(db, session_id)
            pending = status['pending']
            if not status['next'] or status['next']['slot'] != slot or previous != (pending and pending['id']):
                raise Conflict('The current preparation changed. Review it and try again.')
            if not status['capture_matches']:
                raise Conflict('Restart with this session’s camera mode and rotation to continue.')
            original, name = camera.capture()
            suffix = Path(name).suffix.lower()
            captured = now()
            image = decode(original).rotate(self.rotation, expand=True)
            crop = None
            try:
                processed, details = clean(image)
                crop = photo_bytes(processed, 'PNG')
                messages = details['warnings']
            except ImageProblem as exc:
                messages = [str(exc)]
            if pending:
                db.execute('UPDATE photos SET label=? WHERE id=?', ('superseded', previous))
            db.execute('INSERT INTO photos (id, session, slot, captured, digest, pixel_hash, original, suffix, '
                       'preview, crop, messages) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)', (
                uuid.uuid4().hex, session_id, slot, captured, hashlib.sha256(original).hexdigest(),
                pixel_hash(image), original, suffix, photo_bytes(image, 'JPEG'), crop, json.dumps(messages),
            ))
            return self._status(db, session_id)

    def label(self, session_id, photo_id, label, reference, reference_air=None, *,
              focus_override=False, observed_label=None):
        if label not in (*ACCEPTED, 'review') or observed_label not in (None, *LABELS):
            raise ValueError('Choose the observed label or save for review.')
        if type(focus_override) is not bool:
            raise ValueError('Confirm whether to accept soft focus.')
        if reference is not None:
            reference = fill_volume(reference)
        with self.db(write=True) as db:
            status = self._status(db, session_id)
            pending = status['pending']
            if not pending or pending['id'] != photo_id:
                raise Conflict('The frame changed. Review the current frame before saving.')
            if label == 'edge' and status['split'] != 'edge':
                raise ValueError('Edge-case photos belong in the edge-case session.')
            if status['split'] == 'edge' and label in LABELS:
                raise ValueError('Record the photo as edge-case evidence.')
            reference_air = self._check_reference_air(status, reference_air, enforce=label != 'review')
            if focus_override and (label not in LABELS or not pending['focus_override_allowed']):
                raise ValueError('Soft focus can be overridden when the photo has a usable crop.')
            if label in LABELS:
                if not pending['has_crop'] or (pending['messages'] and not focus_override):
                    raise ValueError('Retake this photo or save it for review. It failed the station’s image checks.')
                planned_label = status['next']['label']
                # A measured holdout reference can establish ground truth even when the operator cannot see air.
                measured_test = status['study_slot'] and status['split'] == 'evaluate' and reference_air is not None
                if label != planned_label and not measured_test:
                    raise ValueError('This label differs from the planned condition. Save it for review or redo the preparation.')
                duplicate = db.execute(
                    'SELECT 1 FROM photos JOIN sessions ON photos.session=sessions.id '
                    'WHERE sessions.source=? AND label IN (?, ?) AND '
                    'pixel_hash=(SELECT pixel_hash FROM photos WHERE id=?)',
                    (status['source'], *LABELS, photo_id),
                ).fetchone()
                if duplicate:
                    raise ValueError('This image is already accepted in another preparation. Capture a fresh preparation.')
            db.execute(
                'UPDATE photos SET label=?, reference_fill_ml=?, reference_air_ml=?, focus_override=?, '
                'review_observed_label=? WHERE id=?',
                (label, reference, reference_air, focus_override, observed_label if label == 'review' else None, photo_id),
            )
            return self._status(db, session_id)

    def reopen_last_training_photo(self, session_id, photo_id):
        with self.db(write=True) as db:
            status = self._status(db, session_id)
            if status['split'] != 'train':
                raise ValueError('Only training sessions can reopen an accepted photo.')
            if not photo_id or photo_id != status['last_training_photo']:
                raise Conflict('The last training photo changed. Check the session and try again.')
            pending = status['pending']
            if pending:
                db.execute("UPDATE photos SET label='superseded' WHERE id=?", (pending['id'],))
            db.execute("UPDATE photos SET review_observed_label=label, label='review' WHERE id=?", (photo_id,))
            return self._status(db, session_id)

    def _check_reference_air(self, status, value, *, enforce=True):
        if value is None:
            return None
        value = fill_volume(value)
        if (enforce and status['study_slot'] and status['split'] != 'edge'
                and not matches_air_band(status['next']['condition'], value)):
            raise ValueError('The measured air amount is outside the planned band. Check the entry or redo the preparation.')
        return value

    def record_unable(self, session_id, slot, photo_id, reason, reference=None, reference_air=None):
        reason = required_text(reason, 'Unable reason')
        if reference is not None:
            reference = fill_volume(reference)
        with self.db(write=True) as db:
            status = self._status(db, session_id)
            if not status['study_slot'] or status['split'] == 'train':
                raise ValueError('Only study test and edge-case sessions can record an unable trial.')
            pending = status['pending']
            if not status['next'] or status['next']['slot'] != slot or photo_id != (pending and pending['id']):
                raise Conflict('The current preparation changed. Review it and try again.')
            reference_air = self._check_reference_air(status, reference_air)
            if pending:
                db.execute('UPDATE photos SET label=?, reference_fill_ml=?, reference_air_ml=? WHERE id=?',
                           ('unable', reference, reference_air, photo_id))
            db.execute('INSERT INTO failures VALUES (?, ?, ?, ?, ?, ?, ?)',
                       (session_id, slot, now(), reason, reference, reference_air, photo_id))
            return self._status(db, session_id)

    def evaluation_trials(self, session_id):
        with self.db() as db:
            db.execute('BEGIN')
            session = db.execute('SELECT split, plan FROM sessions WHERE id=?', (session_id,)).fetchone()
            if session is None:
                raise KeyError(session_id)
            if session['split'] != 'evaluate':
                raise ValueError('Open a held-out session to review predictions.')
            plan = json.loads(session['plan'])
            rows = db.execute(
                'SELECT p.slot, p.id AS photo_id, p.label, p.reference_fill_ml, p.reference_air_ml, '
                'p.crop IS NOT NULL AS has_crop, NULL AS reason, p.focus_override FROM photos p '
                'WHERE p.session=? AND p.label IN (?, ?) '
                'UNION ALL '
                'SELECT f.slot, f.photo_id, NULL AS label, f.reference_fill_ml, f.reference_air_ml, '
                'p.crop IS NOT NULL AS has_crop, f.reason, 0 AS focus_override FROM failures f '
                'LEFT JOIN photos p ON f.photo_id=p.id WHERE f.session=? ORDER BY slot',
                (session_id, *LABELS, session_id),
            ).fetchall()
            return [
                {**dict(row), 'planned': plan[row['slot']],
                 'reference_label': self._reference_label(row, fallback=row['label'])}
                for row in rows
            ]

    def image(self, session_id, photo_id, kind):
        if kind not in ('preview', 'crop'):
            raise KeyError(kind)
        with self.db() as db:
            row = db.execute(f'SELECT {kind} FROM photos WHERE id=? AND session=?', (photo_id, session_id)).fetchone()
            if not row or row[0] is None:
                raise KeyError(photo_id)
            return row[0]

    def export(self, session_id):
        result = TemporaryFile()
        try:
            with self.db() as db, zipfile.ZipFile(result, 'w') as archive:
                db.execute('BEGIN')
                status = self._status(db, session_id)
                plan = json.loads(db.execute('SELECT plan FROM sessions WHERE id=?', (session_id,)).fetchone()[0])
                manifest = {
                    'format': BUNDLE_FORMAT,
                    'session': {key: status[key] for key in (
                        'id', 'name', 'syringe', 'dock', 'split', 'created', 'rotation', 'source', 'study_slot'
                    )},
                    'plan': plan,
                    'photos': [],
                }
                photo_paths = {}
                for row in db.execute(
                    'SELECT id, slot, label, captured, reference_fill_ml, reference_air_ml, digest, original, suffix, '
                    'focus_override, review_observed_label FROM photos '
                    'WHERE session=? AND label IS NOT NULL ORDER BY rowid', (session_id,),
                ):
                    path = f'photos/{row["id"]}{row["suffix"]}'
                    archive.writestr(path, row['original'])
                    photo_paths[row['id']] = path
                    manifest['photos'].append({
                        'path': path, 'preparation_id': f'{session_id}:{row["slot"] + 1}',
                        'slot': row['slot'], 'label': row['label'], 'captured': row['captured'],
                        'reference_fill_ml': row['reference_fill_ml'], 'reference_air_ml': row['reference_air_ml'],
                        'reference_label': self._reference_label(row, fallback=row['label']), 'sha256': row['digest'],
                        'observed_label': row['review_observed_label'] if row['label'] == 'review' else (
                            row['label'] if row['label'] in LABELS else None
                        ),
                        'focus_override': bool(row['focus_override']),
                    })
                manifest['failures'] = [
                    {'slot': row['slot'], 'preparation_id': f'{session_id}:{row["slot"] + 1}',
                     'recorded': row['recorded'], 'reason': row['reason'],
                     'reference_fill_ml': row['reference_fill_ml'], 'reference_air_ml': row['reference_air_ml'],
                     'reference_label': self._reference_label(row, fallback=None),
                     'path': photo_paths.get(row['photo_id'])}
                    for row in db.execute('SELECT * FROM failures WHERE session=? ORDER BY slot', (session_id,))
                ]
                archive.writestr('manifest.json', json.dumps(manifest, indent=2) + '\n')
            result.seek(0)
            return result
        except BaseException:
            result.close()
            raise

    @staticmethod
    def _reference_label(row, *, fallback):
        air = row['reference_air_ml']
        if air is not None:
            return 'air' if air > 0 else 'no_air'
        return fallback if fallback in LABELS else None
