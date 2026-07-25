"""Cross-tenant isolation: nothing one user creates may reach another user."""

from conftest import OTHER_OWNER, OWNER
from test_routes import create_project, create_property, create_vendor


def seed_tenant(client, db, prefix):
    create_property(client, name=f'{prefix} House', address=f'1 {prefix} Rd')
    create_vendor(client, name=f'{prefix} HVAC')
    prop = db.execute('SELECT * FROM property WHERE name = ?',
                      (f'{prefix} House',)).fetchone()
    vendor = db.execute('SELECT * FROM vendor WHERE name = ?',
                        (f'{prefix} HVAC',)).fetchone()
    create_project(client, prop['id'], vendor['id'], title=f'{prefix} Furnace')
    project = db.execute('SELECT * FROM project WHERE title = ?',
                         (f'{prefix} Furnace',)).fetchone()
    return prop, vendor, project


def test_created_rows_are_stamped_with_the_signed_in_user(client, db):
    prop, vendor, project = seed_tenant(client, db, 'Alpha')

    assert prop['user_id'] == OWNER['id']
    assert vendor['user_id'] == OWNER['id']
    assert project['user_id'] == OWNER['id']
    assert db.execute(
        'SELECT COUNT(*) FROM audit_log WHERE user_id IS NOT ?', (OWNER['id'],)
    ).fetchone()[0] == 0


def test_list_views_only_show_the_signed_in_users_rows(client, other_client, db):
    seed_tenant(client, db, 'Alpha')
    seed_tenant(other_client, db, 'Beta')

    for path in ('/', '/properties', '/vendors', '/projects', '/audit'):
        mine = client.get(path)
        theirs = other_client.get(path)

        assert mine.status_code == 200
        assert theirs.status_code == 200
        assert b'Alpha' in mine.data
        assert b'Beta' not in mine.data
        assert b'Alpha' not in theirs.data


def test_dashboard_totals_exclude_other_tenants(client, other_client, db):
    seed_tenant(client, db, 'Alpha')
    seed_tenant(other_client, db, 'Beta')

    response = other_client.get('/')

    # Each tenant seeded exactly one property; a leak would read as 2.
    assert response.status_code == 200
    assert db.execute('SELECT COUNT(*) FROM property').fetchone()[0] == 2
    assert b'Alpha' not in response.data


def test_detail_views_of_another_tenant_return_404(client, other_client, db):
    prop, vendor, project = seed_tenant(client, db, 'Alpha')

    assert other_client.get(f'/properties/{prop["id"]}').status_code == 404
    assert other_client.get(f'/properties/{prop["id"]}/edit').status_code == 404
    assert other_client.get(f'/projects/{project["id"]}').status_code == 404
    assert other_client.get(f'/projects/{project["id"]}/edit').status_code == 404
    assert other_client.get(f'/vendors/{vendor["id"]}/edit').status_code == 404


def test_writes_against_another_tenants_rows_are_rejected(client, other_client, db):
    prop, vendor, project = seed_tenant(client, db, 'Alpha')

    edit = other_client.post(f'/properties/{prop["id"]}/edit',
                             data={'name': 'Hijacked', 'address': 'x'})
    status = other_client.post(f'/projects/{project["id"]}/status',
                               data={'status': 'cancelled'})
    delete_property = other_client.post(f'/properties/{prop["id"]}/delete')
    delete_project = other_client.post(f'/projects/{project["id"]}/delete')
    delete_vendor = other_client.post(f'/vendors/{vendor["id"]}/delete')

    unchanged_property = db.execute('SELECT * FROM property WHERE id = ?',
                                    (prop['id'],)).fetchone()
    unchanged_project = db.execute('SELECT * FROM project WHERE id = ?',
                                   (project['id'],)).fetchone()

    assert edit.status_code == 404
    assert status.status_code == 404
    assert delete_property.status_code == 404
    assert delete_project.status_code == 404
    assert delete_vendor.status_code == 404
    assert unchanged_property['name'] == 'Alpha House'
    assert unchanged_project['status'] == 'planned'
    assert db.execute('SELECT COUNT(*) FROM vendor').fetchone()[0] == 1


def test_project_cannot_be_attached_to_another_tenants_property(client, other_client, db):
    prop, vendor, _ = seed_tenant(client, db, 'Alpha')

    response = create_project(other_client, prop['id'], title='Cross Tenant')
    vendor_response = other_client.post(
        '/projects/new',
        data={'property_id': '', 'vendor_id': str(vendor['id']),
              'title': 'Cross Tenant Vendor', 'category': 'hvac',
              'status': 'planned', 'priority': 'medium'},
    )
    count = db.execute('SELECT COUNT(*) FROM project').fetchone()[0]

    assert response.status_code == 200
    assert b'Select a valid property.' in response.data
    assert vendor_response.status_code == 200
    assert count == 1


def test_project_edit_cannot_move_a_project_to_another_tenants_property(
        client, other_client, db):
    other_prop, _, _ = seed_tenant(other_client, db, 'Beta')
    prop, vendor, project = seed_tenant(client, db, 'Alpha')

    response = client.post(
        f'/projects/{project["id"]}/edit',
        data={'property_id': str(other_prop['id']), 'vendor_id': '',
              'title': 'Moved', 'category': 'hvac', 'status': 'planned',
              'priority': 'medium', 'cost': '', 'date_start': '',
              'date_end': '', 'description': '', 'notes': ''},
    )
    unchanged = db.execute('SELECT * FROM project WHERE id = ?',
                           (project['id'],)).fetchone()

    assert response.status_code == 200
    assert b'Select a valid property.' in response.data
    assert unchanged['property_id'] == prop['id']


def test_audit_entries_stay_within_the_tenant(client, other_client, db):
    seed_tenant(client, db, 'Alpha')
    seed_tenant(other_client, db, 'Beta')

    response = other_client.get('/audit')
    owners = {row['user_id'] for row in db.execute('SELECT user_id FROM audit_log')}

    assert response.status_code == 200
    assert b'Alpha' not in response.data
    assert b'Beta' in response.data
    assert owners == {OWNER['id'], OTHER_OWNER['id']}


def test_legacy_rows_are_invisible_until_claimed(client, db, monkeypatch):
    db.execute('INSERT INTO property (name, address) VALUES (?, ?)',
               ('Unowned House', '1 Old Rd'))
    db.commit()

    before = client.get('/properties')

    monkeypatch.setitem(client.application.config,
                        'LEGACY_OWNER_EMAIL', OWNER['email'])
    from test_auth import FakeAuthService, start_login
    fake_auth = FakeAuthService(dict(OWNER))
    monkeypatch.setattr('app.auth_service', fake_auth)
    start_login(client, fake_auth)
    client.get('/auth/callback?code=oauth-code')

    after = client.get('/properties')

    assert b'Unowned House' not in before.data
    assert b'Unowned House' in after.data
