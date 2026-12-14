"""One-time additive SQLite migration. Stop Flask and notebook writes first."""
from erp.database import engine, DATABASE_PATH
from sqlalchemy import inspect, text
import sqlite3
from datetime import datetime

def main():
    if not DATABASE_PATH.is_file():
        raise RuntimeError('Existing database not found.')
    backup = DATABASE_PATH.with_name('homerp_pre_v03_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.db')
    with sqlite3.connect(DATABASE_PATH) as source, sqlite3.connect(backup) as dest:
        source.backup(dest)
    with engine.begin() as conn:
        columns = {c['name'] for c in inspect(conn).get_columns('batches')}
        if 'is_opened' not in columns:
            conn.execute(text('ALTER TABLE batches ADD COLUMN is_opened BOOLEAN'))
        if 'opened_on' not in columns:
            conn.execute(text('ALTER TABLE batches ADD COLUMN opened_on DATE'))
    print(f'Migration complete. Backup: {backup}')

if __name__ == '__main__':
    main()
