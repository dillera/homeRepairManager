import pytest
from flask import g

from app import app as flask_app
from models import close_db, get_db, init_schema

OWNER = {
    'id': 'test-user-id',
    'email': 'owner@example.com',
    'name': 'Test Owner',
}

OTHER_OWNER = {
    'id': 'other-user-id',
    'email': 'other@example.com',
    'name': 'Other Owner',
}


@pytest.fixture()
def app(tmp_path):
    original_instance_path = flask_app.instance_path
    flask_app.instance_path = str(tmp_path)
    flask_app.config.update(TESTING=True, SECRET_KEY='test-secret',
                            LEGACY_OWNER_EMAIL='')

    with flask_app.app_context():
        g.app_instance_path = flask_app.instance_path
        database = get_db()
        init_schema(database)
        for user in (OWNER, OTHER_OWNER):
            database.execute(
                'INSERT OR IGNORE INTO app_user (id, email, name) VALUES (?, ?, ?)',
                (user['id'], user['email'], user['name'])
            )
        database.commit()
        close_db()

    yield flask_app

    with flask_app.app_context():
        close_db()
    flask_app.instance_path = original_instance_path


def signed_in_client(app, user):
    test_client = app.test_client()
    with test_client.session_transaction() as session:
        session['user'] = dict(user)
    return test_client


@pytest.fixture()
def client(app):
    return signed_in_client(app, OWNER)


@pytest.fixture()
def other_client(app):
    """A second tenant, used to prove data never crosses between users."""
    return signed_in_client(app, OTHER_OWNER)


@pytest.fixture()
def anonymous_client(app):
    return app.test_client()


@pytest.fixture()
def db(app):
    with app.app_context():
        g.app_instance_path = app.instance_path
        database = get_db()
        yield database
        close_db()
