"""Run with Flask stopped, especially when restoring."""
import sqlite3
from datetime import datetime
from pathlib import Path
from erp.database import DATABASE_PATH, engine


def backup():
    folder = DATABASE_PATH.parent / 'backups'
    folder.mkdir(exist_ok=True)
    target = folder / (datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.db')
    if not DATABASE_PATH.exists():
        raise ValueError('Database does not exist')
    with sqlite3.connect(DATABASE_PATH) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    return target


def restore(path):
    path = Path(path).resolve()
    if not path.is_file() or path == DATABASE_PATH.resolve():
        raise ValueError('Select an existing backup file')
    engine.dispose()
    with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as src:
        if src.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Invalid backup')
        tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'products','batches','transactions','recipes','product_aliases'} <= tables:
            raise ValueError('Not a compatible HomERP backup')
        safety = backup()
        with sqlite3.connect(DATABASE_PATH) as dst:
            src.backup(dst)
    return safety
