"""Scheduled maintenance: due dates follow the visit history, and nothing
crosses between tenants."""

from datetime import date, timedelta

from conftest import OTHER_OWNER, OWNER
from test_routes import create_property, create_vendor

from models import add_months


def create_maintenance(client, property_id, vendor_id=None, title='HVAC Service',
                       interval_months='6', start_date=''):
    return client.post('/maintenance/new', data={
        'property_id': str(property_id),
        'vendor_id': str(vendor_id or ''),
        'title': title,
        'category': 'hvac',
        'description': 'Twice-yearly service',
        'interval_months': interval_months,
        'start_date': start_date,
        'active': '1',
        'notes': '',
    })


def seed(client, db, prefix='Alpha'):
    create_property(client, name=f'{prefix} House', address=f'1 {prefix} Rd')
    create_vendor(client, name=f'{prefix} HVAC')
    prop = db.execute('SELECT * FROM property WHERE name = ?', (f'{prefix} House',)).fetchone()
    vendor = db.execute('SELECT * FROM vendor WHERE name = ?', (f'{prefix} HVAC',)).fetchone()
    create_maintenance(client, prop['id'], vendor['id'], title=f'{prefix} Service')
    item = db.execute('SELECT * FROM maintenance WHERE title = ?',
                      (f'{prefix} Service',)).fetchone()
    return prop, vendor, item


def test_add_months_clamps_to_the_end_of_the_month():
    assert add_months('2026-01-31', 1) == '2026-02-28'
    assert add_months('2026-03-31', 1) == '2026-04-30'
    assert add_months('2024-02-29', 12) == '2025-02-28'
    assert add_months('2026-03-12', 6) == '2026-09-12'
    assert add_months('2026-12-15', 3) == '2027-03-15'
    assert add_months('', 6) is None
    assert add_months('2026-01-01', None) is None


def test_new_scheduled_item_falls_due_from_the_given_start(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()

    create_maintenance(client, prop['id'], start_date='2026-08-01')
    item = db.execute('SELECT * FROM maintenance').fetchone()

    assert item['next_due'] == '2026-08-01'
    assert item['interval_months'] == 6
    assert item['user_id'] == OWNER['id']


def test_new_scheduled_item_defaults_to_due_today(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()

    create_maintenance(client, prop['id'])
    item = db.execute('SELECT * FROM maintenance').fetchone()

    assert item['next_due'] == date.today().isoformat()


def test_as_needed_item_never_falls_due(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()

    create_maintenance(client, prop['id'], interval_months='')
    item = db.execute('SELECT * FROM maintenance').fetchone()

    assert item['interval_months'] is None
    assert item['next_due'] is None


def test_logging_a_visit_moves_the_due_date_on(client, db):
    _, vendor, item = seed(client, db)

    response = client.post(f'/maintenance/{item["id"]}/visits', data={
        'date_performed': '2026-03-12',
        'vendor_id': str(vendor['id']),
        'cost': '189.50',
        'notes': 'Filter replaced',
    })
    visit = db.execute('SELECT * FROM maintenance_visit').fetchone()
    updated = db.execute('SELECT * FROM maintenance WHERE id = ?', (item['id'],)).fetchone()

    assert response.status_code == 302
    assert visit['cost'] == 189.50
    assert visit['user_id'] == OWNER['id']
    assert updated['next_due'] == '2026-09-12'


def test_due_date_follows_the_latest_visit_not_the_last_logged(client, db):
    """Back-filling an older visit must not drag the due date backwards."""
    _, _, item = seed(client, db)

    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2025-09-08'})
    updated = db.execute('SELECT * FROM maintenance WHERE id = ?', (item['id'],)).fetchone()

    assert updated['next_due'] == '2026-09-12'


def test_deleting_the_latest_visit_rolls_the_due_date_back(client, db):
    _, _, item = seed(client, db)
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2025-09-08'})
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})
    latest = db.execute(
        'SELECT * FROM maintenance_visit ORDER BY date_performed DESC').fetchone()

    client.post(f'/maintenance/{item["id"]}/visits/{latest["id"]}/delete')
    updated = db.execute('SELECT * FROM maintenance WHERE id = ?', (item['id'],)).fetchone()

    assert updated['next_due'] == '2026-03-08'


def test_visit_falls_back_to_the_items_usual_vendor(client, db):
    _, vendor, item = seed(client, db)

    client.post(f'/maintenance/{item["id"]}/visits',
                data={'date_performed': '2026-03-12', 'vendor_id': ''})
    visit = db.execute('SELECT * FROM maintenance_visit').fetchone()

    assert visit['vendor_id'] == vendor['id']


def test_changing_the_cadence_moves_the_due_date(client, db):
    prop, vendor, item = seed(client, db)
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})

    client.post(f'/maintenance/{item["id"]}/edit', data={
        'property_id': str(prop['id']), 'vendor_id': str(vendor['id']),
        'title': 'Alpha Service', 'category': 'hvac', 'description': '',
        'interval_months': '12', 'active': '1', 'notes': '',
    })
    updated = db.execute('SELECT * FROM maintenance WHERE id = ?', (item['id'],)).fetchone()

    assert updated['interval_months'] == 12
    assert updated['next_due'] == '2027-03-12'


def test_dashboard_surfaces_overdue_items(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    overdue = (date.today() - timedelta(days=10)).isoformat()
    create_maintenance(client, prop['id'], title='Gutter Clearing', start_date=overdue)

    response = client.get('/')

    assert b'Maintenance due' in response.data
    assert b'Gutter Clearing' in response.data
    assert b'Overdue' in response.data


def test_distant_due_dates_stay_off_the_dashboard(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    later = (date.today() + timedelta(days=120)).isoformat()
    create_maintenance(client, prop['id'], title='Far Off Service', start_date=later)

    response = client.get('/')

    # The title still shows in the audit feed, so check the panel itself: it is
    # only rendered when something is actually due.
    assert b'Maintenance due' not in response.data


def test_maintenance_cannot_reference_another_tenants_property(client, other_client, db):
    prop, vendor, _ = seed(client, db)

    response = create_maintenance(other_client, prop['id'], title='Cross Tenant')
    count = db.execute('SELECT COUNT(*) FROM maintenance').fetchone()[0]

    assert response.status_code == 200
    assert b'Select a valid property.' in response.data
    assert count == 1


def test_another_tenants_maintenance_is_unreachable(client, other_client, db):
    _, _, item = seed(client, db)
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})
    visit = db.execute('SELECT * FROM maintenance_visit').fetchone()

    assert other_client.get(f'/maintenance/{item["id"]}').status_code == 404
    assert other_client.get(f'/maintenance/{item["id"]}/edit').status_code == 404
    assert other_client.post(f'/maintenance/{item["id"]}/delete').status_code == 404
    assert other_client.post(f'/maintenance/{item["id"]}/visits',
                             data={'date_performed': '2026-01-01'}).status_code == 404
    assert other_client.post(
        f'/maintenance/{item["id"]}/visits/{visit["id"]}/delete').status_code == 404
    assert db.execute('SELECT COUNT(*) FROM maintenance').fetchone()[0] == 1
    assert db.execute('SELECT COUNT(*) FROM maintenance_visit').fetchone()[0] == 1


def test_lists_only_show_the_signed_in_tenants_maintenance(client, other_client, db):
    seed(client, db, 'Alpha')
    seed(other_client, db, 'Beta')

    mine = client.get('/maintenance')
    theirs = other_client.get('/maintenance')

    assert b'Alpha Service' in mine.data and b'Beta Service' not in mine.data
    assert b'Beta Service' in theirs.data and b'Alpha Service' not in theirs.data
    owners = {r['user_id'] for r in db.execute('SELECT user_id FROM maintenance')}
    assert owners == {OWNER['id'], OTHER_OWNER['id']}


def test_deleting_a_property_takes_its_maintenance_with_it(client, db):
    prop, _, _ = seed(client, db)
    item = db.execute('SELECT * FROM maintenance').fetchone()
    client.post(f'/maintenance/{item["id"]}/visits', data={'date_performed': '2026-03-12'})

    client.post(f'/properties/{prop["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM maintenance').fetchone()[0] == 0
    assert db.execute('SELECT COUNT(*) FROM maintenance_visit').fetchone()[0] == 0


def test_every_maintenance_page_renders(client, db):
    """Cheap guard against a template error reaching a page no test opens."""
    prop, _, item = seed(client, db)
    client.post(f'/maintenance/{item["id"]}/visits',
                data={'date_performed': '2026-03-12', 'cost': '99'})

    for page in ['/maintenance', '/maintenance/new', f'/maintenance/{item["id"]}',
                 f'/maintenance/{item["id"]}/edit', f'/properties/{prop["id"]}', '/']:
        assert client.get(page).status_code == 200, page

    detail = client.get(f'/maintenance/{item["id"]}')
    assert b'Visit history' in detail.data
    assert b'Attachments' in detail.data
    assert b'Maintenance (1)' in client.get(f'/properties/{prop["id"]}').data
