"""Correcting a row in place, rather than deleting and re-entering it.

Deleting a work entry or a visit to fix a typo also destroys the files hanging
off it, so every repeatable row is editable.
"""

from conftest import OWNER
from test_attachments import upload
from test_maintenance import create_maintenance
from test_maintenance import seed as seed_maintenance
from test_project_work import log_work
from test_project_work import seed as seed_project
from test_routes import create_vendor


# --- Project work entries -------------------------------------------------

def edit_work(client, project_id, work_id, **fields):
    data = {'date_performed': '2026-04-02', 'vendor_id': '', 'amount': '100.00',
            'description': 'Unit and install', 'notes': ''}
    data.update(fields)
    return client.post(f'/projects/{project_id}/work/{work_id}/edit', data=data)


def test_correcting_an_amount_updates_the_project_total(client, db):
    _, _, project = seed_project(client, db)
    log_work(client, project['id'], amount='1290.00')
    entry = db.execute('SELECT * FROM project_work').fetchone()

    response = edit_work(client, project['id'], entry['id'], amount='12900.00')
    updated = db.execute('SELECT * FROM project_work WHERE id = ?', (entry['id'],)).fetchone()
    detail = client.get(f'/projects/{project["id"]}')

    assert response.status_code == 302
    assert updated['amount'] == 12900.00
    assert b'$12,900.00' in detail.data


def test_editing_keeps_the_entrys_attachments(client, db):
    """The reason editing exists: deleting to fix a number took the invoice."""
    _, _, project = seed_project(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()
    upload(client, 'project_work', entry['id'], filename='invoice.pdf')

    edit_work(client, project['id'], entry['id'], amount='99.00')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 1
    assert b'invoice.pdf' in client.get(f'/projects/{project["id"]}').data


def test_editing_can_change_the_contractor_and_date(client, db):
    _, _, project = seed_project(client, db)
    log_work(client, project['id'])
    entry = db.execute('SELECT * FROM project_work').fetchone()
    create_vendor(client, name='Sparks Electric')
    other = db.execute('SELECT * FROM vendor WHERE name = ?', ('Sparks Electric',)).fetchone()

    edit_work(client, project['id'], entry['id'], vendor_id=str(other['id']),
              date_performed='2026-05-20', description='Circuit run')
    updated = db.execute('SELECT * FROM project_work WHERE id = ?', (entry['id'],)).fetchone()

    assert updated['vendor_id'] == other['id']
    assert updated['date_performed'] == '2026-05-20'
    assert updated['description'] == 'Circuit run'


def test_a_bad_amount_leaves_the_entry_alone(client, db):
    _, _, project = seed_project(client, db)
    log_work(client, project['id'], amount='500.00')
    entry = db.execute('SELECT * FROM project_work').fetchone()

    edit_work(client, project['id'], entry['id'], amount='lots')
    unchanged = db.execute('SELECT * FROM project_work WHERE id = ?', (entry['id'],)).fetchone()

    assert unchanged['amount'] == 500.00


def test_an_edit_is_recorded_in_the_projects_history(client, db):
    _, _, project = seed_project(client, db)
    log_work(client, project['id'], amount='500.00')
    entry = db.execute('SELECT * FROM project_work').fetchone()

    edit_work(client, project['id'], entry['id'], amount='650.00')
    changes = db.execute(
        "SELECT * FROM audit_log WHERE action = 'updated' AND field_name = 'amount'"
    ).fetchall()

    assert len(changes) == 1
    assert changes[0]['old_value'] == '500.0'
    assert changes[0]['new_value'] == '650.0'
    assert changes[0]['user_id'] == OWNER['id']


def test_another_tenant_cannot_edit_your_work(client, other_client, db):
    _, _, project = seed_project(client, db)
    log_work(client, project['id'], amount='500.00')
    entry = db.execute('SELECT * FROM project_work').fetchone()

    response = edit_work(other_client, project['id'], entry['id'], amount='1.00')
    unchanged = db.execute('SELECT * FROM project_work WHERE id = ?', (entry['id'],)).fetchone()

    assert response.status_code == 404
    assert unchanged['amount'] == 500.00


# --- Maintenance visits ---------------------------------------------------

def edit_visit(client, item_id, visit_id, **fields):
    data = {'date_performed': '2026-03-12', 'vendor_id': '', 'cost': '189.50',
            'notes': ''}
    data.update(fields)
    return client.post(f'/maintenance/{item_id}/visits/{visit_id}/edit', data=data)


def test_correcting_a_visit_cost(client, db):
    _, _, item = seed_maintenance(client, db)
    client.post(f'/maintenance/{item["id"]}/visits',
                data={'date_performed': '2026-03-12', 'cost': '18.95'})
    visit = db.execute('SELECT * FROM maintenance_visit').fetchone()

    edit_visit(client, item['id'], visit['id'], cost='189.50')
    updated = db.execute('SELECT * FROM maintenance_visit WHERE id = ?', (visit['id'],)).fetchone()

    assert updated['cost'] == 189.50


def test_correcting_a_visit_date_moves_the_schedule(client, db):
    """next_due is derived from the latest visit, so it has to follow an edit."""
    _, _, item = seed_maintenance(client, db)
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})
    visit = db.execute('SELECT * FROM maintenance_visit').fetchone()
    assert db.execute('SELECT next_due FROM maintenance WHERE id = ?',
                      (item['id'],)).fetchone()[0] == '2026-09-12'

    edit_visit(client, item['id'], visit['id'], date_performed='2026-04-20')
    next_due = db.execute('SELECT next_due FROM maintenance WHERE id = ?',
                          (item['id'],)).fetchone()[0]

    assert next_due == '2026-10-20'


def test_editing_an_older_visit_does_not_move_the_schedule(client, db):
    _, _, item = seed_maintenance(client, db)
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2025-09-08'})
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})
    older = db.execute(
        'SELECT * FROM maintenance_visit ORDER BY date_performed').fetchone()

    edit_visit(client, item['id'], older['id'], date_performed='2025-10-01')
    next_due = db.execute('SELECT next_due FROM maintenance WHERE id = ?',
                          (item['id'],)).fetchone()[0]

    assert next_due == '2026-09-12'


def test_another_tenant_cannot_edit_your_visit(client, other_client, db):
    _, _, item = seed_maintenance(client, db)
    client.post(f'/maintenance/{item["id"]}/visits',
                data={'date_performed': '2026-03-12', 'cost': '100'})
    visit = db.execute('SELECT * FROM maintenance_visit').fetchone()

    response = edit_visit(other_client, item['id'], visit['id'], cost='1')
    unchanged = db.execute('SELECT * FROM maintenance_visit WHERE id = ?',
                           (visit['id'],)).fetchone()

    assert response.status_code == 404
    assert unchanged['cost'] == 100.0


# --- Attachments ----------------------------------------------------------

def test_a_mislabelled_file_can_be_relabelled(client, db):
    _, _, project = seed_project(client, db)
    upload(client, 'project', project['id'], filename='scan001.pdf', kind='other')
    row = db.execute('SELECT * FROM attachment').fetchone()

    client.post(f'/attachments/{row["id"]}/edit',
                data={'kind': 'invoice', 'filename': 'Furnace invoice.pdf'})
    updated = db.execute('SELECT * FROM attachment WHERE id = ?', (row['id'],)).fetchone()

    assert updated['kind'] == 'invoice'
    assert updated['filename'] == 'Furnace invoice.pdf'
    # The bytes and their location on disk are untouched.
    assert updated['stored_name'] == row['stored_name']


def test_relabelling_cannot_move_the_file_on_disk(client, db):
    _, _, project = seed_project(client, db)
    upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()

    client.post(f'/attachments/{row["id"]}/edit',
                data={'kind': 'quote', 'filename': '../../etc/passwd'})
    updated = db.execute('SELECT * FROM attachment WHERE id = ?', (row['id'],)).fetchone()

    assert '/' not in updated['filename']
    assert updated['stored_name'] == row['stored_name']


def test_an_unknown_kind_is_ignored(client, db):
    _, _, project = seed_project(client, db)
    upload(client, 'project', project['id'], kind='quote')
    row = db.execute('SELECT * FROM attachment').fetchone()

    client.post(f'/attachments/{row["id"]}/edit', data={'kind': 'nonsense'})
    updated = db.execute('SELECT * FROM attachment WHERE id = ?', (row['id'],)).fetchone()

    assert updated['kind'] == 'quote'


def test_another_tenant_cannot_relabel_your_file(client, other_client, db):
    _, _, project = seed_project(client, db)
    upload(client, 'project', project['id'], kind='quote')
    row = db.execute('SELECT * FROM attachment').fetchone()

    response = other_client.post(f'/attachments/{row["id"]}/edit',
                                 data={'kind': 'invoice'})
    unchanged = db.execute('SELECT * FROM attachment WHERE id = ?', (row['id'],)).fetchone()

    assert response.status_code == 404
    assert unchanged['kind'] == 'quote'


# --- The audit log stays put ----------------------------------------------

def test_the_audit_log_has_no_edit_route(client, db):
    """It records what changed. A version you can rewrite is worth nothing."""
    seed_project(client, db)
    entry = db.execute('SELECT * FROM audit_log').fetchone()

    for path in (f'/audit/{entry["id"]}/edit', f'/audit/{entry["id"]}/delete'):
        assert client.post(path).status_code == 404
