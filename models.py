import calendar
import datetime
import sqlite3
import os
from flask import g


# Every table that holds tenant-owned rows. Each carries a user_id column that
# scopes the row to a single signed-in user.
TENANT_TABLES = ('property', 'vendor', 'project', 'project_work', 'audit_log',
                 'maintenance', 'maintenance_visit', 'attachment')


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
    """Create tables, bring older databases up to date, then index them."""
    db.executescript(SCHEMA_SQL)
    migrate_tenant_columns(db)
    migrate_project_cost_to_work(db)
    db.executescript(INDEX_SQL)
    db.commit()


def migrate_project_cost_to_work(db):
    """Turn each project's single cost figure into the first work entry.

    A project's cost is now the sum of what its contractors were paid. Dropping
    the old column without moving the number would make every existing project
    read as nothing having been spent, so the figure becomes an entry first.

    Idempotent: once the column is gone there is nothing left to move.
    """
    columns = {row['name'] for row in db.execute('PRAGMA table_info(project)')}
    if 'cost' not in columns:
        return 0

    rows = db.execute(
        '''SELECT id, user_id, vendor_id, cost, date_start, date_end, created_at
           FROM project WHERE cost IS NOT NULL AND cost != 0'''
    ).fetchall()

    for row in rows:
        # Best available date for work that was never dated individually.
        performed = (row['date_end'] or row['date_start']
                     or str(row['created_at'] or '')[:10] or '')
        db.execute(
            '''INSERT INTO project_work (user_id, project_id, vendor_id,
               date_performed, amount, description)
               VALUES (?, ?, ?, ?, ?, ?)''',
            (row['user_id'], row['id'], row['vendor_id'], performed, row['cost'],
             'Recorded before the work log existed')
        )

    db.execute('ALTER TABLE project DROP COLUMN cost')
    db.commit()
    if rows:
        print(f'Moved {len(rows)} project cost(s) into the work log.')
    return len(rows)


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


def add_months(iso_date, months):
    """Advance an ISO date by whole months, clamping to the end of the month.

    Servicing on the 31st and repeating monthly lands on the 30th, the 28th,
    and so on, rather than overflowing into the following month.
    """
    if not iso_date or not months:
        return None
    try:
        moment = datetime.date.fromisoformat(str(iso_date)[:10])
    except ValueError:
        return None

    total = moment.month - 1 + int(months)
    year = moment.year + total // 12
    month = total % 12 + 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day).isoformat()


def recompute_next_due(user_id, maintenance_id):
    """Set next_due from the most recent visit, or clear it for as-needed items."""
    db = get_db()
    item = db.execute(
        'SELECT interval_months FROM maintenance WHERE id = ? AND user_id = ?',
        (maintenance_id, user_id)
    ).fetchone()
    if not item:
        return None

    latest = db.execute(
        '''SELECT date_performed FROM maintenance_visit
           WHERE maintenance_id = ? AND user_id = ?
           ORDER BY date_performed DESC LIMIT 1''',
        (maintenance_id, user_id)
    ).fetchone()

    next_due = None
    if item['interval_months'] and latest:
        next_due = add_months(latest['date_performed'], item['interval_months'])

    db.execute(
        '''UPDATE maintenance SET next_due = ?, updated_at = CURRENT_TIMESTAMP
           WHERE id = ? AND user_id = ?''',
        (next_due, maintenance_id, user_id)
    )
    db.commit()
    return next_due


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

-- One contractor's contribution to a project: who, when, how much. A project's
-- cost is the sum of these rather than a figure kept by hand.
CREATE TABLE IF NOT EXISTS project_work (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT REFERENCES app_user(id),
    project_id INTEGER NOT NULL,
    vendor_id INTEGER,
    date_performed TEXT NOT NULL,
    amount REAL,
    description TEXT,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (project_id) REFERENCES project(id) ON DELETE CASCADE,
    FOREIGN KEY (vendor_id) REFERENCES vendor(id) ON DELETE SET NULL
);

-- Recurring upkeep that is not a project: an HVAC service, yard work, gutter
-- clearing. Carries a cadence and accumulates visits.
CREATE TABLE IF NOT EXISTS maintenance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT REFERENCES app_user(id),
    property_id INTEGER NOT NULL,
    vendor_id INTEGER,
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'general',
    description TEXT,
    -- NULL means as-needed: tracked, but never falls due.
    interval_months INTEGER,
    next_due TEXT,
    active INTEGER NOT NULL DEFAULT 1,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (property_id) REFERENCES property(id) ON DELETE CASCADE,
    FOREIGN KEY (vendor_id) REFERENCES vendor(id) ON DELETE SET NULL
);

-- One completed visit against a maintenance item.
CREATE TABLE IF NOT EXISTS maintenance_visit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT REFERENCES app_user(id),
    maintenance_id INTEGER NOT NULL,
    vendor_id INTEGER,
    date_performed TEXT NOT NULL,
    cost REAL,
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (maintenance_id) REFERENCES maintenance(id) ON DELETE CASCADE,
    FOREIGN KEY (vendor_id) REFERENCES vendor(id) ON DELETE SET NULL
);

-- Files kept against a project or a maintenance item. Keyed the way audit_log
-- is, so a further record type costs a string rather than a table.
CREATE TABLE IF NOT EXISTS attachment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT REFERENCES app_user(id),
    entity_type TEXT NOT NULL,
    entity_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'other',
    filename TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    content_type TEXT,
    size_bytes INTEGER,
    uploaded_at TEXT DEFAULT CURRENT_TIMESTAMP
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
CREATE INDEX IF NOT EXISTS idx_work_project ON project_work(user_id, project_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_user ON maintenance(user_id);
CREATE INDEX IF NOT EXISTS idx_maintenance_due ON maintenance(user_id, active, next_due);
CREATE INDEX IF NOT EXISTS idx_visit_maintenance ON maintenance_visit(user_id, maintenance_id);
CREATE INDEX IF NOT EXISTS idx_attachment_entity
    ON attachment(user_id, entity_type, entity_id);
'''
