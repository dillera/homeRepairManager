"""A project's cost is the sum of its contractors' work, and each entry can
carry its own quote or invoice."""

import os
import sqlite3
from io import BytesIO

from conftest import OWNER
from test_attachments import PDF_BYTES, upload
from test_routes import create_project, create_property, create_vendor

from models import init_schema, migrate_project_cost_to_work


def log_work(client, project_id, date='2026-04-02', amount='12897.00',
             vendor_id=None, description='Unit and install'):
    return client.post(f'/projects/{project_id}/work', data={
        'date_performed': date,
        'vendor_id': str(vendor_id or ''),
        'amount': amount,
        'description': description,
        'notes': '',
    })


def seed(client, db):
    create_property(client)
    create_vendor(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    vendor = db.execute('SELECT * FROM vendor').fetchone()
    create_project(client, prop['id'], vendor['id'])
    return prop, vendor, db.execute('SELECT * FROM project').fetchone()


# --- Cost is derived -------------------------------------------------------

def test_a_project_with_no_work_has_no_cost(client, db):
    _, _, project = seed(client, db)

    response = client.get(f'/projects/{project["id"]}')

    assert response.status_code == 200
    assert b'Work log' in response.data


def test_project_cost_is_the_sum_of_its_work(client, db):
    _, vendor, project = seed(client, db)

    log_work(client, project['id'], amount='12897.00', vendor_id=vendor['id'])
    log_work(client, project['id'], date='2026-04-18', amount='1822.00',
             description='Circuit run')

    entries = db.execute('SELECT * FROM project_work ORDER BY id').fetchall()
    detail = client.get(f'/projects/{project["id"]}')

    assert len(entries) == 2
    assert entries[0]['amount'] == 12897.00
    assert entries[0]['user_id'] == OWNER['id']
    assert b'$14,719.00' in detail.data


def test_deleting_an_entry_lowers_the_total(client, db):
    _, _, project = seed(client, db)
    log_work(client, project['id'], amount='100')
    log_work(client, project['id'], amount='250', date='2026-05-01')
    entry = db.execute(
        'SELECT * FROM project_work ORDER BY amount').fetchone()

    client.post(f'/projects/{project["id"]}/work/{entry["id"]}/delete')
    detail = client.get(f'/projects/{project["id"]}')

    assert db.execute('SELECT COUNT(*) FROM project_work').fetchone()[0] == 1
    assert b'$250.00' in detail.data


def test_work_falls_back_to_the_projects_main_contractor(client, db):
    _, vendor, project = seed(client, db)

    log_work(client, project['id'], vendor_id=None)
    entry = db.execute('SELECT * FROM project_work').fetchone()

    assert entry['vendor_id'] == vendor['id']


def test_a_different_contractor_can_be_named_per_entry(client, db):
    _, vendor, project = seed(client, db)
    create_vendor(client, name='Sparks Electric')
    other = db.execute('SELECT * FROM vendor WHERE name = ?', ('Sparks Electric',)).fetchone()

    log_work(client, project['id'], vendor_id=other['id'], description='Circuit run')
    entry = db.execute('SELECT * FROM project_work').fetchone()

    assert entry['vendor_id'] == other['id']
    assert entry['vendor_id'] != vendor['id']


def test_work_requires_a_date_and_a_numeric_amount(client, db):
    _, _, project = seed(client, db)

    client.post(f'/projects/{project["id"]}/work', data={'date_performed': ''})
    client.post(f'/projects/{project["id"]}/work',
                data={'date_performed': '2026-04-02', 'amount': 'lots'})

    assert db.execute('SELECT COUNT(*) FROM project_work').fetchone()[0] == 0


def test_dashboard_and_property_totals_follow_the_work_log(client, db):
    prop, _, project = seed(client, db)
    log_work(client, project['id'], amount='1500.00')

    dashboard = client.get('/')
    property_page = client.get(f'/properties/{prop["id"]}')

    assert b'$1,500.00' in dashboard.data
    assert b'$1,500.00' in property_page.data


def test_cancelled_projects_are_left_out_of_the_dashboard_total(client, db):
    _, _, project = seed(client, db)
    log_work(client, project['id'], amount='999.00')
    client.post(f'/projects/{project["id"]}/status', data={'status': 'cancelled'})

    dashboard = client.get('/')

    assert b'$999.00' not in dashboard.data


# --- Attachments on an entry ----------------------------------------------

def test_an_invoice_can_be_attached_to_one_contractors_work(client, db):
    _, _, project = seed(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()

    response = upload(client, 'project_work', entry['id'],
                      filename='invoice.pdf', kind='invoice')
    row = db.execute('SELECT * FROM attachment').fetchone()

    assert response.status_code == 302
    assert row['entity_type'] == 'project_work'
    assert row['entity_id'] == entry['id']
    assert row['kind'] == 'invoice'
    # Sends the browser back to the project the entry belongs to.
    assert f'/projects/{project["id"]}' in response.headers['Location']


def test_entry_files_show_on_the_project_page(client, db):
    _, _, project = seed(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()
    upload(client, 'project_work', entry['id'], filename='invoice.pdf')

    response = client.get(f'/projects/{project["id"]}')

    assert b'invoice.pdf' in response.data


def test_deleting_an_entry_takes_its_files(client, db, app):
    _, _, project = seed(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()
    upload(client, 'project_work', entry['id'], filename='invoice.pdf')
    stored = db.execute('SELECT stored_name FROM attachment').fetchone()['stored_name']
    path = os.path.join(app.instance_path, 'uploads', OWNER['id'], stored)

    client.post(f'/projects/{project["id"]}/work/{entry["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0
    assert not os.path.exists(path)


def test_deleting_the_project_takes_entry_files_too(client, db, app):
    _, _, project = seed(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()
    upload(client, 'project_work', entry['id'], filename='invoice.pdf')
    upload(client, 'project', project['id'], filename='permit.pdf')
    paths = [os.path.join(app.instance_path, 'uploads', OWNER['id'], r['stored_name'])
             for r in db.execute('SELECT stored_name FROM attachment')]

    client.post(f'/projects/{project["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0
    assert db.execute('SELECT COUNT(*) FROM project_work').fetchone()[0] == 0
    assert not any(os.path.exists(p) for p in paths)


def test_deleting_the_property_reaches_work_entry_files(client, db, app):
    prop, _, project = seed(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()
    upload(client, 'project_work', entry['id'], filename='invoice.pdf')
    path = os.path.join(app.instance_path, 'uploads', OWNER['id'],
                        db.execute('SELECT stored_name FROM attachment').fetchone()['stored_name'])

    client.post(f'/properties/{prop["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0
    assert not os.path.exists(path)


# --- Tenant isolation ------------------------------------------------------

def test_another_tenant_cannot_touch_your_work_log(client, other_client, db):
    _, _, project = seed(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()

    assert other_client.post(f'/projects/{project["id"]}/work',
                             data={'date_performed': '2026-01-01',
                                   'amount': '5'}).status_code == 404
    assert other_client.post(
        f'/projects/{project["id"]}/work/{entry["id"]}/delete').status_code == 404
    assert upload(other_client, 'project_work', entry['id']).status_code == 404
    assert db.execute('SELECT COUNT(*) FROM project_work').fetchone()[0] == 1


# --- Migration of the old cost column --------------------------------------

def test_existing_costs_become_work_entries(tmp_path):
    """The column is dropped, so the figure has to survive as an entry or every
    existing project would read as nothing having been spent."""
    path = tmp_path / 'legacy.db'
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript('''
        CREATE TABLE app_user (id TEXT PRIMARY KEY, email TEXT, name TEXT,
            created_at TEXT, last_login_at TEXT);
        CREATE TABLE property (id INTEGER PRIMARY KEY, user_id TEXT, name TEXT,
            address TEXT);
        CREATE TABLE vendor (id INTEGER PRIMARY KEY, user_id TEXT, name TEXT);
        CREATE TABLE project (
            id INTEGER PRIMARY KEY, user_id TEXT, property_id INTEGER,
            vendor_id INTEGER, title TEXT, cost REAL, status TEXT,
            date_start TEXT, date_end TEXT, created_at TEXT);
        CREATE TABLE audit_log (id INTEGER PRIMARY KEY, user_id TEXT,
            entity_type TEXT, entity_id INTEGER, action TEXT, timestamp TEXT);
    ''')
    db.execute("INSERT INTO app_user (id, email) VALUES ('u1', 'a@b.c')")
    db.execute('''INSERT INTO project (id, user_id, property_id, vendor_id, title,
                  cost, status, date_end, created_at)
                  VALUES (1, 'u1', 1, 2, 'HVAC 2026', 20000.0, 'planned',
                          '2026-04-30', '2026-01-05 10:00:00')''')
    db.execute('''INSERT INTO project (id, user_id, property_id, title, cost,
                  status, created_at) VALUES (2, 'u1', 1, 'No cost', NULL,
                  'planned', '2026-02-01 10:00:00')''')
    db.commit()

    init_schema(db)

    entries = db.execute('SELECT * FROM project_work').fetchall()
    columns = {r['name'] for r in db.execute('PRAGMA table_info(project)')}

    assert 'cost' not in columns
    assert len(entries) == 1
    assert entries[0]['project_id'] == 1
    assert entries[0]['amount'] == 20000.0
    assert entries[0]['user_id'] == 'u1'
    assert entries[0]['vendor_id'] == 2
    assert entries[0]['date_performed'] == '2026-04-30'
    # The project with no cost gains nothing.
    assert db.execute(
        'SELECT COUNT(*) FROM project_work WHERE project_id = 2').fetchone()[0] == 0

    # Running again is a no-op rather than a second entry.
    assert migrate_project_cost_to_work(db) == 0
    assert db.execute('SELECT COUNT(*) FROM project_work').fetchone()[0] == 1
    db.close()
