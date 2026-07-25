import sqlite3
import os
from flask import g


# Every table that holds tenant-owned rows. Each carries a user_id column that
# scopes the row to a single signed-in user.
TENANT_TABLES = ('property', 'vendor', 'project', 'audit_log')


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


def init_schema(db):
    """Create tables, add tenant columns to older databases, then index them."""
    db.executescript(SCHEMA_SQL)
    migrate_tenant_columns(db)
    db.executescript(INDEX_SQL)
    db.commit()


def migrate_tenant_columns(db):
    """Add user_id to tables created before multi-user support.

    Rows that predate the migration keep user_id IS NULL. They stay invisible
    to every user until claim_unowned_rows() assigns them an owner.
    """
    for table in TENANT_TABLES:
        columns = {row['name'] for row in db.execute(f'PRAGMA table_info({table})')}
        if 'user_id' not in columns:
            db.execute(
                f'ALTER TABLE {table} ADD COLUMN user_id TEXT REFERENCES app_user(id)'
            )


def init_db(app):
    os.makedirs(app.instance_path, exist_ok=True)

    with app.app_context():
        g.app_instance_path = app.instance_path
        init_schema(get_db())
        close_db()

    @app.before_request
    def set_instance_path():
        g.app_instance_path = app.instance_path

    app.teardown_appcontext(close_db)


def ensure_user(user):
    """Make sure the signed-in user exists as a row so foreign keys resolve.

    Runs on every request, so the common path is a read and never opens a
    write transaction.
    """
    db = get_db()
    if db.execute('SELECT 1 FROM app_user WHERE id = ?', (user['id'],)).fetchone():
        return
    db.execute(
        'INSERT OR IGNORE INTO app_user (id, email, name) VALUES (?, ?, ?)',
        (user['id'], user.get('email'), user.get('name'))
    )
    db.commit()


def record_login(user):
    """Upsert profile details captured from the identity provider at login."""
    db = get_db()
    db.execute(
        '''INSERT INTO app_user (id, email, name, last_login_at)
           VALUES (?, ?, ?, CURRENT_TIMESTAMP)
           ON CONFLICT(id) DO UPDATE SET
               email = excluded.email,
               name = excluded.name,
               last_login_at = CURRENT_TIMESTAMP''',
        (user['id'], user.get('email'), user.get('name'))
    )
    db.commit()


def claim_unowned_rows(user_id):
    """Assign pre-migration rows to a user. Returns how many rows moved."""
    db = get_db()
    claimed = 0
    for table in TENANT_TABLES:
        cursor = db.execute(
            f'UPDATE {table} SET user_id = ? WHERE user_id IS NULL', (user_id,)
        )
        claimed += cursor.rowcount
    db.commit()
    return claimed


def log_audit(user_id, entity_type, entity_id, action, field_name=None,
              old_value=None, new_value=None, summary=None):
    db = get_db()
    db.execute(
        '''INSERT INTO audit_log (user_id, entity_type, entity_id, action,
           field_name, old_value, new_value, summary)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (user_id, entity_type, entity_id, action, field_name,
         str(old_value) if old_value is not None else None,
         str(new_value) if new_value is not None else None,
         summary)
    )
    db.commit()


def log_changes(user_id, entity_type, entity_id, old_row, new_data, fields):
    for field in fields:
        old_val = old_row[field]
        new_val = new_data.get(field)
        old_str = str(old_val) if old_val is not None else ''
        new_str = str(new_val) if new_val is not None else ''
        if old_str != new_str:
            summary = f'{field} changed from "{old_val}" to "{new_val}"'
            log_audit(user_id, entity_type, entity_id, 'updated',
                      field_name=field, old_value=old_val,
                      new_value=new_val, summary=summary)


SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS app_user (
    id TEXT PRIMARY KEY,
    email TEXT,
    name TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS property (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT REFERENCES app_user(id),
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
    user_id TEXT REFERENCES app_user(id),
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
    user_id TEXT REFERENCES app_user(id),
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
    user_id TEXT REFERENCES app_user(id),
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

INDEX_SQL = '''
CREATE INDEX IF NOT EXISTS idx_property_user ON property(user_id);
CREATE INDEX IF NOT EXISTS idx_vendor_user ON vendor(user_id);
CREATE INDEX IF NOT EXISTS idx_project_user ON project(user_id);
CREATE INDEX IF NOT EXISTS idx_project_property ON project(user_id, property_id);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id, timestamp);
'''
