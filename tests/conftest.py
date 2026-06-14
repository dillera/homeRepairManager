import pytest
from flask import g

from app import app as flask_app
from models import SCHEMA_SQL, close_db, get_db


@pytest.fixture()
def app(tmp_path):
    original_instance_path = flask_app.instance_path
    flask_app.instance_path = str(tmp_path)
    flask_app.config.update(TESTING=True, SECRET_KEY='test-secret')

    with flask_app.app_context():
        g.app_instance_path = flask_app.instance_path
        db = get_db()
        db.executescript(SCHEMA_SQL)
        db.commit()

    yield flask_app

    with flask_app.app_context():
        close_db()
    flask_app.instance_path = original_instance_path


@pytest.fixture()
def client(app):
    test_client = app.test_client()
    with test_client.session_transaction() as session:
        session['user'] = {
            'id': 'test-user-id',
            'email': 'owner@example.com',
            'name': 'Test Owner',
        }
    return test_client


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
