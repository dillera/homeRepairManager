import sqlite3
import os
from flask import g


def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(
            os.path.join(g.app_instance_path, 'homerepair.db'),
            detect_types=sqlite3.PARSE_DECLTYPES
        )
        g.db.row_factory = sqlite3.Row
        g.db.execute('PRAGMA foreign_keys = ON')
        g.db.execute('PRAGMA journal_mode = WAL')
    return g.db


def close_db(e=None):
    db = g.pop('db', None)
    if db is not None:
        db.close()


def init_db(app):
    os.makedirs(app.instance_path, exist_ok=True)

    with app.app_context():
        g.app_instance_path = app.instance_path
        db = get_db()
        db.executescript(SCHEMA_SQL)
        db.commit()
        close_db()

    @app.before_request
    def set_instance_path():
        g.app_instance_path = app.instance_path

    app.teardown_appcontext(close_db)


def log_audit(entity_type, entity_id, action, field_name=None,
              old_value=None, new_value=None, summary=None):
    db = get_db()
    db.execute(
        '''INSERT INTO audit_log (entity_type, entity_id, action,
           field_name, old_value, new_value, summary)
           VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (entity_type, entity_id, action, field_name,
         str(old_value) if old_value is not None else None,
         str(new_value) if new_value is not None else None,
         summary)
    )
    db.commit()


def log_changes(entity_type, entity_id, old_row, new_data, fields):
    for field in fields:
        old_val = old_row[field]
        new_val = new_data.get(field)
        old_str = str(old_val) if old_val is not None else ''
        new_str = str(new_val) if new_val is not None else ''
        if old_str != new_str:
            summary = f'{field} changed from "{old_val}" to "{new_val}"'
            log_audit(entity_type, entity_id, 'updated',
                      field_name=field, old_value=old_val,
                      new_value=new_val, summary=summary)


SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS property (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    address TEXT NOT NULL,
    city TEXT,
    state TEXT,
    zip_code TEXT,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS vendor (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    phone TEXT,
    email TEXT,
    specialty TEXT,
    website TEXT,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS project (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id INTEGER NOT NULL,
    vendor_id INTEGER,
    title TEXT NOT NULL,
    description TEXT,
    category TEXT NOT NULL DEFAULT 'general',
    status TEXT NOT NULL DEFAULT 'planned',
    cost REAL,
    date_start TEXT,
    date_end TEXT,
    priority TEXT DEFAULT 'medium',
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (property_id) REFERENCES property(id) ON DELETE CASCADE,
    FOREIGN KEY (vendor_id) REFERENCES vendor(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    field_name TEXT,
    old_value TEXT,
    new_value TEXT,
    summary TEXT,
    timestamp TEXT DEFAULT CURRENT_TIMESTAMP
);
'''
