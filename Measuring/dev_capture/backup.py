"""Create an online SQLite snapshot, including WAL and pending camera originals."""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory


def snapshot(source: Path):
    with TemporaryDirectory(prefix='medlock-backup-') as temp:
        target = Path(temp) / 'capture.sqlite3'
        with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as live:
            with closing(sqlite3.connect(target)) as backup:
                live.backup(backup)
                if backup.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                    raise ValueError('Capture backup failed its SQLite integrity check.')
        # On Pi and Mac the open file stays readable after the temporary path is removed.
        return target.open('rb')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=Path.home() / '.local/share/medlock-capture')
    args = parser.parse_args()
    with snapshot(args.data / 'capture.sqlite3') as source:
        shutil.copyfileobj(source, sys.stdout.buffer)


if __name__ == '__main__':
    main()
