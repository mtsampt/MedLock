"""Import accepted Pi training photos into the laptop Image Lab."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

from medlock_lab.imaging import SOFT_FOCUS_WARNING, clean, decode, pixel_hash
from medlock_lab.store import Store
from .store import BUNDLE_FORMAT, LABELS


def read_member(archive, path, limit):
    member = archive.getinfo(path)
    if member.file_size > limit:
        raise ValueError(f'{path} exceeds the size limit.')
    return archive.read(member)


def import_bundle(path, store):
    with zipfile.ZipFile(path) as archive:
        if len(set(archive.namelist())) != len(archive.namelist()):
            raise ValueError('The bundle contains duplicate file names.')
        manifest = json.loads(read_member(archive, 'manifest.json', 4 * 1024 * 1024))
        if manifest['format'] != BUNDLE_FORMAT:
            raise ValueError('Unknown capture bundle format.')
        session = manifest['session']
        if session['split'] != 'train' or session['source'] != 'pi-camera':
            raise ValueError('Only Pi camera sessions marked for training can be imported.')
        session_id = session['id']
        rotation = session['rotation']
        if not re.fullmatch(r'[a-f0-9]{32}', session_id) or type(rotation) is not int or rotation not in (0, 90, 180, 270):
            raise ValueError('Invalid session ID or rotation.')
        group = 'capture:' + session_id
        plan = manifest['plan']
        existing = {row['pixel_hash']: row for row in store.all()}
        accepted = []
        digests = set()
        slots = set()
        review = 0
        duplicates = 0
        for photo in manifest['photos']:
            label = photo['label']
            if label == 'superseded':
                continue
            if label == 'review':
                review += 1
                continue
            photo_path = photo['path']
            slot = photo['slot']
            if (label not in LABELS or not re.fullmatch(r'photos/[a-f0-9]{32}\.jpg', photo_path)
                    or type(slot) is not int or not 0 <= slot < len(plan) or slot in slots
                    or plan[slot]['label'] != label or photo['preparation_id'] != f'{session_id}:{slot + 1}'):
                raise ValueError('Invalid photo entry in the capture bundle.')
            slots.add(slot)
            original = read_member(archive, photo_path, 20 * 1024 * 1024)
            if hashlib.sha256(original).hexdigest() != photo['sha256']:
                raise ValueError(f'Checksum mismatch for {photo_path}.')
            image = decode(original).rotate(rotation, expand=True)
            digest = pixel_hash(image)
            if digest in digests:
                raise ValueError(f'Duplicate photo in the bundle: {photo_path}.')
            digests.add(digest)
            old = existing.get(digest)
            if old:
                if old['session'] != group or old['prep_group'] != photo['preparation_id'] or old['label'] != label:
                    raise ValueError(f'{photo_path} already exists with a different label or preparation. Review it in Image Lab.')
                duplicates += 1
                continue
            _, details = clean(image)
            if details['warnings'] and not (
                photo.get('focus_override') is True and details['warnings'] == [SOFT_FOCUS_WARNING]
            ):
                raise ValueError(f'{photo_path} failed the station’s image checks.')
            accepted.append(photo)

        for photo in accepted:
            photo_path = photo['path']
            basis = 'Operator confirmed during Pi capture'
            if photo.get('focus_override') is True:
                basis += ' and accepted soft focus'
            row, duplicate = store.add(
                read_member(archive, photo_path, 20 * 1024 * 1024),
                Path(photo_path).name, session=group, label=photo['label'], source='pi-capture',
                prep=photo['preparation_id'], eval_group=group, basis=basis,
                rotation=rotation,
            )
            if duplicate:
                if row['session'] != group or row['prep_group'] != photo['preparation_id'] or row['label'] != photo['label']:
                    raise ValueError(f'{photo_path} was inserted with a different label or preparation. Review it in Image Lab.')
                duplicates += 1
        store.export_labels()
        return {'added': len(slots) - duplicates, 'duplicates': duplicates, 'review_skipped': review}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path)
    parser.add_argument('--data', type=Path, default=Path(__file__).resolve().parents[1] / 'medlock_lab/data')
    args = parser.parse_args()
    try:
        report = import_bundle(args.bundle, Store(args.data))
    except (OSError, zipfile.BadZipFile, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'Import stopped: {exc}\n')
    print(json.dumps(report))


if __name__ == '__main__':
    main()
