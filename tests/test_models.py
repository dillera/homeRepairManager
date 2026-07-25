from conftest import OTHER_OWNER, OWNER

from models import claim_unowned_rows, log_audit, log_changes, record_login


def test_log_audit_records_an_audit_entry(db):
    log_audit(
        OWNER['id'],
        'property',
        1,
        'created',
        field_name='name',
        old_value=None,
        new_value='Lake House',
        summary='Property created',
    )

    entry = db.execute('SELECT * FROM audit_log').fetchone()

    assert entry['user_id'] == OWNER['id']
    assert entry['entity_type'] == 'property'
    assert entry['entity_id'] == 1
    assert entry['action'] == 'created'
    assert entry['field_name'] == 'name'
    assert entry['old_value'] is None
    assert entry['new_value'] == 'Lake House'
    assert entry['summary'] == 'Property created'


def test_log_changes_records_only_changed_fields(db):
    db.execute(
        'INSERT INTO property (user_id, name, address, city) VALUES (?, ?, ?, ?)',
        (OWNER['id'], 'Old Name', '1 Main St', 'Boston'),
    )
    db.commit()
    old_row = db.execute('SELECT * FROM property').fetchone()

    log_changes(
        OWNER['id'],
        'property',
        old_row['id'],
        old_row,
        {'name': 'New Name', 'address': '1 Main St', 'city': 'Cambridge'},
        ['name', 'address', 'city'],
    )

    entries = db.execute(
        'SELECT user_id, field_name, old_value, new_value FROM audit_log ORDER BY id'
    ).fetchall()

    assert [entry['field_name'] for entry in entries] == ['name', 'city']
    assert entries[0]['old_value'] == 'Old Name'
    assert entries[0]['new_value'] == 'New Name'
    assert entries[1]['old_value'] == 'Boston'
    assert entries[1]['new_value'] == 'Cambridge'
    assert all(entry['user_id'] == OWNER['id'] for entry in entries)


def test_claim_unowned_rows_assigns_only_legacy_rows(db):
    db.execute('INSERT INTO property (name, address) VALUES (?, ?)',
               ('Legacy House', '1 Old Rd'))
    db.execute('INSERT INTO vendor (name) VALUES (?)', ('Legacy Vendor',))
    db.execute(
        'INSERT INTO property (user_id, name, address) VALUES (?, ?, ?)',
        (OTHER_OWNER['id'], 'Other House', '2 New Rd'),
    )
    db.commit()

    claimed = claim_unowned_rows(OWNER['id'])

    owners = {row['name']: row['user_id']
              for row in db.execute('SELECT name, user_id FROM property')}

    assert claimed == 2
    assert owners['Legacy House'] == OWNER['id']
    assert owners['Other House'] == OTHER_OWNER['id']
    assert db.execute('SELECT user_id FROM vendor').fetchone()[0] == OWNER['id']


def test_record_login_upserts_profile_details(db):
    record_login({'id': OWNER['id'], 'email': 'new@example.com', 'name': 'Renamed'})

    row = db.execute('SELECT * FROM app_user WHERE id = ?', (OWNER['id'],)).fetchone()
    count = db.execute('SELECT COUNT(*) FROM app_user WHERE id = ?',
                       (OWNER['id'],)).fetchone()[0]

    assert count == 1
    assert row['email'] == 'new@example.com'
    assert row['name'] == 'Renamed'
    assert row['last_login_at'] is not None
