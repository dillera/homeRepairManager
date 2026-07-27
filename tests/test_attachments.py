"""Attachments: stored safely, reachable only by their owner, and cleaned up
when the record they belong to goes away."""

import os
from io import BytesIO

import pytest
from conftest import OWNER
from test_maintenance import create_maintenance
from test_routes import create_project, create_property, create_vendor

from attachments import (ALLOWED_TYPES, AttachmentError, content_type_for,
                         extension_of, human_size, stored_path)

PDF_BYTES = b'%PDF-1.4 fake quote'


def upload(client, entity_type, entity_id, filename='quote.pdf',
           data=PDF_BYTES, kind='quote'):
    return client.post(
        f'/attachments/{entity_type}/{entity_id}',
        data={'file': (BytesIO(data), filename), 'kind': kind},
        content_type='multipart/form-data',
    )


def seed_project(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    create_project(client, prop['id'])
    return prop, db.execute('SELECT * FROM project').fetchone()


# --- Storage rules --------------------------------------------------------

def test_only_known_types_are_accepted():
    assert content_type_for('quote.pdf') == 'application/pdf'
    assert content_type_for('photo.JPG') == 'image/jpeg'
    assert content_type_for('notes.txt') == 'text/plain'
    # Both execute script in the browser, so neither may be stored.
    assert content_type_for('payload.svg') is None
    assert content_type_for('payload.html') is None
    assert content_type_for('run.js') is None
    assert content_type_for('noextension') is None


def test_extension_parsing_handles_awkward_names():
    assert extension_of('a.b.c.pdf') == 'pdf'
    assert extension_of('QUOTE.PDF') == 'pdf'
    assert extension_of('') == ''


def test_stored_path_refuses_to_escape_the_upload_directory(tmp_path):
    for hostile in ['../../etc/passwd', '..', 'sub/../../escape']:
        with pytest.raises(AttachmentError):
            stored_path(str(tmp_path), OWNER['id'], hostile)


def test_human_size_reads_sensibly():
    assert human_size(512) == '512 B'
    assert human_size(2048) == '2.0 KB'
    assert human_size(5 * 1024 * 1024) == '5.0 MB'
    assert human_size(None) == ''


# --- Uploading ------------------------------------------------------------

def test_uploading_a_quote_to_a_project(client, db, app):
    _, project = seed_project(client, db)

    response = upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()
    path = os.path.join(app.instance_path, 'uploads', OWNER['id'], row['stored_name'])

    assert response.status_code == 302
    assert row['filename'] == 'quote.pdf'
    assert row['kind'] == 'quote'
    assert row['entity_type'] == 'project'
    assert row['entity_id'] == project['id']
    assert row['user_id'] == OWNER['id']
    assert row['content_type'] == 'application/pdf'
    assert row['size_bytes'] == len(PDF_BYTES)
    assert os.path.exists(path)


def test_the_name_on_disk_is_generated_not_the_uploaded_one(client, db):
    _, project = seed_project(client, db)

    upload(client, 'project', project['id'], filename='../../etc/passwd.pdf')
    row = db.execute('SELECT * FROM attachment').fetchone()

    assert '/' not in row['stored_name']
    assert '..' not in row['stored_name']
    assert row['stored_name'].endswith('.pdf')
    # The original is kept for display only.
    assert row['filename'] == 'passwd.pdf'


def test_rejected_file_types_are_not_stored(client, db):
    _, project = seed_project(client, db)

    response = upload(client, 'project', project['id'], filename='payload.svg',
                      data=b'<svg onload=alert(1)>')

    assert response.status_code == 302
    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0


def test_empty_files_are_rejected(client, db):
    _, project = seed_project(client, db)

    upload(client, 'project', project['id'], data=b'')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0


def test_attaching_to_an_unknown_record_type_is_not_found(client, db):
    _, project = seed_project(client, db)

    assert upload(client, 'property', project['id']).status_code == 404
    assert upload(client, 'app_user', project['id']).status_code == 404


def test_maintenance_accepts_attachments_too(client, db):
    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    create_maintenance(client, prop['id'])
    item = db.execute('SELECT * FROM maintenance').fetchone()

    upload(client, 'maintenance', item['id'], filename='invoice.pdf', kind='invoice')
    row = db.execute('SELECT * FROM attachment').fetchone()

    assert row['entity_type'] == 'maintenance'
    assert row['entity_id'] == item['id']
    assert row['kind'] == 'invoice'


# --- Downloading ----------------------------------------------------------

def test_owner_can_download_what_they_uploaded(client, db):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()

    response = client.get(f'/attachments/{row["id"]}/download')

    assert response.status_code == 200
    assert response.data == PDF_BYTES
    assert response.headers['X-Content-Type-Options'] == 'nosniff'


def test_unexpected_types_download_rather_than_render(client, db):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'], filename='sheet.csv', data=b'a,b\n1,2')
    row = db.execute('SELECT * FROM attachment').fetchone()

    response = client.get(f'/attachments/{row["id"]}/download')

    assert 'attachment' in response.headers['Content-Disposition']


def test_pdfs_and_images_may_render_inline(client, db):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()

    response = client.get(f'/attachments/{row["id"]}/download')

    assert 'inline' in response.headers['Content-Disposition']


# --- Tenant isolation -----------------------------------------------------

def test_another_tenant_cannot_reach_the_file(client, other_client, db):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()

    assert other_client.get(f'/attachments/{row["id"]}/download').status_code == 404
    assert other_client.post(f'/attachments/{row["id"]}/delete').status_code == 404
    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 1


def test_another_tenant_cannot_attach_to_your_records(client, other_client, db):
    _, project = seed_project(client, db)

    response = upload(other_client, 'project', project['id'])

    assert response.status_code == 404
    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0


def test_each_tenant_gets_its_own_directory(client, other_client, db, app):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])

    create_property(other_client, name='Beta House', address='2 Beta Rd')
    other_prop = db.execute('SELECT * FROM property WHERE name = ?', ('Beta House',)).fetchone()
    create_project(other_client, other_prop['id'], title='Beta Job')
    other_project = db.execute('SELECT * FROM project WHERE title = ?', ('Beta Job',)).fetchone()
    upload(other_client, 'project', other_project['id'])

    uploads = os.path.join(app.instance_path, 'uploads')

    assert sorted(os.listdir(uploads)) == sorted(['test-user-id', 'other-user-id'])


# --- Cleanup --------------------------------------------------------------

def test_deleting_an_attachment_removes_the_file(client, db, app):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()
    path = os.path.join(app.instance_path, 'uploads', OWNER['id'], row['stored_name'])

    client.post(f'/attachments/{row["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0
    assert not os.path.exists(path)


def test_deleting_a_project_takes_its_files(client, db, app):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])
    row = db.execute('SELECT * FROM attachment').fetchone()
    path = os.path.join(app.instance_path, 'uploads', OWNER['id'], row['stored_name'])

    client.post(f'/projects/{project["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0
    assert not os.path.exists(path)


def test_deleting_a_property_takes_files_from_everything_under_it(client, db, app):
    """Projects and maintenance cascade by foreign key, but attachments are
    keyed by type and id, so they have to be cleaned up deliberately."""
    prop, project = seed_project(client, db)
    create_maintenance(client, prop['id'])
    item = db.execute('SELECT * FROM maintenance').fetchone()
    upload(client, 'project', project['id'])
    upload(client, 'maintenance', item['id'], filename='invoice.pdf')

    paths = [
        os.path.join(app.instance_path, 'uploads', OWNER['id'], r['stored_name'])
        for r in db.execute('SELECT stored_name FROM attachment')
    ]
    assert len(paths) == 2 and all(os.path.exists(p) for p in paths)

    client.post(f'/properties/{prop["id"]}/delete')

    assert db.execute('SELECT COUNT(*) FROM attachment').fetchone()[0] == 0
    assert not any(os.path.exists(p) for p in paths)


def test_attachments_appear_on_the_records_page(client, db):
    _, project = seed_project(client, db)
    upload(client, 'project', project['id'])

    response = client.get(f'/projects/{project["id"]}')

    assert b'quote.pdf' in response.data
    assert b'Attachments' in response.data
