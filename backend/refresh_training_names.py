"""Refresh known training display fields without changing transaction snapshots."""
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import sqlite3

from backup_manager import database_identity, financial_reconciliation
from branding import ALIASES
from database import DEMO_APPLICATION_ID, LIVE_DB_PATH, SCHEMA_VERSION
from migrate import backup_live_database

RECEIVING_LABELS = {key: value for key, value in ALIASES.items() if key in {
    'Demo Cash Register','Demo JazzCash','Demo EasyPaisa','Demo Bank Account'}}
EMPLOYEE_LABELS = {key: value for key, value in ALIASES.items() if key.startswith('Demo ') and key not in RECEIVING_LABELS}
PRODUCT_LABELS = {'Loose Tea Variety 1': ('Loose Black Tea','کھلی کالی چائے'),
                  'Loose Tea Variety 2': ('Strong Loose Black Tea','تیز کھلی کالی چائے'),
                  'methi': ('Methi','میتھی')}
EDITABLE = {'employees':{'full_name'},'receiving_accounts':{'name'},'products':{'name','name_urdu'}}


def refresh(path):
    path = path.resolve(strict=True)
    if LIVE_DB_PATH.exists() and path.samefile(LIVE_DB_PATH):
        raise ValueError('Select a marked training database.')
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True)) as db:
        if db.execute('PRAGMA application_id').fetchone()[0] != DEMO_APPLICATION_ID:
            raise ValueError('Select a marked training database.')
        if db.execute('PRAGMA user_version').fetchone()[0] != SCHEMA_VERSION:
            raise ValueError('The training database schema does not match this application.')
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        backup = backup_live_database(path,'training_branding')
        changed = Counter()
        baseline = financial_reconciliation(path,database_identity(path))
        with db, closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as before:
            before.execute('BEGIN')
            before.execute('SELECT count(*) FROM sqlite_master').fetchone()
            for old,new in EMPLOYEE_LABELS.items():
                changed['employees'] += db.execute('UPDATE employees SET full_name=? WHERE full_name=?',(new,old)).rowcount
            for old,new in RECEIVING_LABELS.items():
                changed['receiving_accounts'] += db.execute('UPDATE receiving_accounts SET name=? WHERE name=?',(new,old)).rowcount
            changed['receiving_accounts'] += db.execute("UPDATE receiving_accounts SET name='JazzCash Counter Wallet' WHERE method='JAZZCASH' AND name GLOB '03[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]'").rowcount
            for old,(english,urdu) in PRODUCT_LABELS.items():
                changed['products'] += db.execute('UPDATE products SET name=?,name_urdu=? WHERE name=?',(english,urdu,old)).rowcount
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or db.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('SQLite integrity verification failed; update rolled back.')
            for table, in before.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                columns = [column[1] for column in before.execute(f'PRAGMA table_info("{table}")')
                           if column[1] not in EDITABLE.get(table,())]
                query = 'SELECT '+','.join(f'"{column}"' for column in columns)+f' FROM "{table}"'
                if Counter(db.execute(query)) != Counter(before.execute(query)):
                    raise ValueError(f'Unexpected change in {table}; update rolled back.')
            # Verify the before/after financial projection while the working transaction can still roll back.
            with TemporaryDirectory() as directory:
                candidate = Path(directory)/'training-check.db'
                candidate.write_bytes(db.serialize())
                result = financial_reconciliation(candidate,database_identity(candidate))
                if result != baseline or not result.get('matches'):
                    raise ValueError('Financial reconciliation failed; update rolled back.')
    return backup,dict(changed),result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    args=parser.parse_args()
    backup,changed,result=refresh(args.database)
    print('Verified backup:',backup)
    print('Display updates:',changed)
    print('Financial reconciliation matched:',result['matches'],'branches:',result['branches_checked'])
