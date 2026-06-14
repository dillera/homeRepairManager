from models import log_audit, log_changes


def test_log_audit_records_an_audit_entry(db):
    log_audit(
        'property',
        1,
        'created',
        field_name='name',
        old_value=None,
        new_value='Lake House',
        summary='Property created',
    )

    entry = db.execute('SELECT * FROM audit_log').fetchone()

    assert entry['entity_type'] == 'property'
    assert entry['entity_id'] == 1
    assert entry['action'] == 'created'
    assert entry['field_name'] == 'name'
    assert entry['old_value'] is None
    assert entry['new_value'] == 'Lake House'
    assert entry['summary'] == 'Property created'


def test_log_changes_records_only_changed_fields(db):
    db.execute(
        'INSERT INTO property (name, address, city) VALUES (?, ?, ?)',
        ('Old Name', '1 Main St', 'Boston'),
    )
    db.commit()
    old_row = db.execute('SELECT * FROM property').fetchone()

    log_changes(
        'property',
        old_row['id'],
        old_row,
        {'name': 'New Name', 'address': '1 Main St', 'city': 'Cambridge'},
        ['name', 'address', 'city'],
    )

    entries = db.execute(
        'SELECT field_name, old_value, new_value FROM audit_log ORDER BY id'
    ).fetchall()

    assert [entry['field_name'] for entry in entries] == ['name', 'city']
    assert entries[0]['old_value'] == 'Old Name'
    assert entries[0]['new_value'] == 'New Name'
    assert entries[1]['old_value'] == 'Boston'
    assert entries[1]['new_value'] == 'Cambridge'
