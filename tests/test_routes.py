def create_property(client, name='Lake House', address='1 Lake Rd'):
    return client.post(
        '/properties/new',
        data={
            'name': name,
            'address': address,
            'city': 'Lakeville',
            'state': 'MA',
            'zip_code': '02101',
            'notes': 'Seasonal property',
        },
    )


def create_vendor(client, name='Reliable HVAC'):
    return client.post(
        '/vendors/new',
        data={
            'name': name,
            'phone': '555-0100',
            'email': 'service@example.com',
            'specialty': 'HVAC',
            'website': 'https://example.com',
            'notes': 'Preferred vendor',
        },
    )


def create_project(client, property_id, vendor_id=None, title='Replace Furnace'):
    return client.post(
        '/projects/new',
        data={
            'property_id': str(property_id),
            'vendor_id': str(vendor_id or ''),
            'title': title,
            'description': 'Install replacement furnace',
            'category': 'hvac',
            'status': 'planned',
            'date_start': '2026-06-01',
            'date_end': '',
            'priority': 'high',
            'notes': 'Schedule before winter',
        },
    )


def test_dashboard_renders_empty_database(client):
    response = client.get('/')

    assert response.status_code == 200


def test_property_create_validates_required_fields(client, db):
    response = client.post('/properties/new', data={'name': '', 'address': ''})

    count = db.execute('SELECT COUNT(*) FROM property').fetchone()[0]

    assert response.status_code == 200
    assert count == 0
    assert b'Name and address are required.' in response.data


def test_property_create_edit_detail_and_delete(client, db):
    response = create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()

    assert response.status_code == 302
    assert response.headers['Location'].endswith(f'/properties/{prop["id"]}')
    assert prop['name'] == 'Lake House'

    detail = client.get(f'/properties/{prop["id"]}')
    assert detail.status_code == 200
    assert b'Lake House' in detail.data

    edit_response = client.post(
        f'/properties/{prop["id"]}/edit',
        data={
            'name': 'Updated Lake House',
            'address': '2 Lake Rd',
            'city': 'Lakeville',
            'state': 'MA',
            'zip_code': '02102',
            'notes': 'Updated notes',
        },
    )
    updated = db.execute('SELECT * FROM property WHERE id = ?', (prop['id'],)).fetchone()
    audit_count = db.execute(
        "SELECT COUNT(*) FROM audit_log WHERE entity_type = 'property' AND action = 'updated'"
    ).fetchone()[0]

    assert edit_response.status_code == 302
    assert updated['name'] == 'Updated Lake House'
    assert audit_count > 0

    delete_response = client.post(f'/properties/{prop["id"]}/delete')
    count = db.execute('SELECT COUNT(*) FROM property').fetchone()[0]

    assert delete_response.status_code == 302
    assert count == 0


def test_vendor_create_edit_and_delete_nulls_project_vendor(client, db):
    create_property(client)
    create_vendor(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    vendor = db.execute('SELECT * FROM vendor').fetchone()
    create_project(client, prop['id'], vendor['id'])

    edit_response = client.post(
        f'/vendors/{vendor["id"]}/edit',
        data={
            'name': 'Updated HVAC',
            'phone': '555-0200',
            'email': 'updated@example.com',
            'specialty': 'HVAC',
            'website': 'https://updated.example.com',
            'notes': 'Updated vendor',
        },
    )
    updated = db.execute('SELECT * FROM vendor WHERE id = ?', (vendor['id'],)).fetchone()

    assert edit_response.status_code == 302
    assert updated['name'] == 'Updated HVAC'

    delete_response = client.post(f'/vendors/{vendor["id"]}/delete')
    project = db.execute('SELECT * FROM project').fetchone()
    vendor_count = db.execute('SELECT COUNT(*) FROM vendor').fetchone()[0]

    assert delete_response.status_code == 302
    assert vendor_count == 0
    assert project['vendor_id'] is None


def test_project_create_filter_detail_edit_status_and_delete(client, db):
    create_property(client)
    create_vendor(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    vendor = db.execute('SELECT * FROM vendor').fetchone()

    create_response = create_project(client, prop['id'], vendor['id'])
    project = db.execute('SELECT * FROM project').fetchone()

    assert create_response.status_code == 302
    assert project['title'] == 'Replace Furnace'
    # Cost is no longer a field on the project; it comes from the work log.
    assert 'cost' not in project.keys()

    list_response = client.get('/projects?status=planned&category=hvac')
    assert list_response.status_code == 200
    assert b'Replace Furnace' in list_response.data

    detail_response = client.get(f'/projects/{project["id"]}')
    assert detail_response.status_code == 200
    assert b'Replace Furnace' in detail_response.data

    edit_response = client.post(
        f'/projects/{project["id"]}/edit',
        data={
            'property_id': str(prop['id']),
            'vendor_id': str(vendor['id']),
            'title': 'Replace Furnace and Ducts',
            'description': 'Expanded scope',
            'category': 'hvac',
            'status': 'in_progress',
            'date_start': '2026-06-01',
            'date_end': '2026-06-03',
            'priority': 'urgent',
            'notes': 'Expedite',
        },
    )
    updated = db.execute('SELECT * FROM project WHERE id = ?', (project['id'],)).fetchone()

    assert edit_response.status_code == 302
    assert updated['title'] == 'Replace Furnace and Ducts'
    assert updated['status'] == 'in_progress'

    status_response = client.post(
        f'/projects/{project["id"]}/status',
        data={'status': 'completed'},
    )
    completed = db.execute('SELECT * FROM project WHERE id = ?', (project['id'],)).fetchone()

    assert status_response.status_code == 302
    assert completed['status'] == 'completed'

    invalid_status_response = client.post(
        f'/projects/{project["id"]}/status',
        data={'status': 'invalid'},
    )
    assert invalid_status_response.status_code == 400

    delete_response = client.post(f'/projects/{project["id"]}/delete')
    count = db.execute('SELECT COUNT(*) FROM project').fetchone()[0]

    assert delete_response.status_code == 302
    assert count == 0


def test_missing_records_return_404(client):
    assert client.get('/properties/999').status_code == 404
    assert client.get('/projects/999').status_code == 404
    assert client.post('/vendors/999/delete').status_code == 404


def test_audit_log_can_filter_by_entity_type(client):
    create_property(client)

    response = client.get('/audit?entity_type=property')

    assert response.status_code == 200
    assert b'property' in response.data
    assert b'created' in response.data
    assert b'Lake House' in response.data
