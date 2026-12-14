"""Back up and upgrade an existing v0.3 SQLite database using Alembic operations."""
from datetime import datetime
import sqlite3
from sqlalchemy import inspect, Column, Boolean, Date, Float, JSON
from alembic.migration import MigrationContext
from alembic.operations import Operations
from erp.database import engine, DATABASE_PATH


def main():
    if not DATABASE_PATH.is_file():
        raise RuntimeError('Existing database not found.')
    backup = DATABASE_PATH.with_name('homerp_pre_v031_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.db')
    source = sqlite3.connect(DATABASE_PATH)
    dest = sqlite3.connect(backup)
    try:
        source.backup(dest)
    finally:
        source.close()
        dest.close()
    with engine.begin() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        ops = Operations(MigrationContext.configure(conn))
        for table, columns in {
            'batches': [Column('is_opened', Boolean), Column('opened_on', Date)],
            'products': [Column('opened_shelf_life_days', Float)],
            'transactions': [Column('state_before', JSON), Column('state_after', JSON)],
        }.items():
            existing = {c['name'] for c in inspect(conn).get_columns(table)}
            for column in columns:
                if column.name not in existing:
                    ops.add_column(table, column)
    print(f'Migration complete. Backup: {backup}')

if __name__ == '__main__':
    main()
