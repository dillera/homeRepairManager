import pytest

from app import PrefixMiddleware
from test_auth import FakeAuthService

# What nginx sends when proxying https://apps.diller.org/homerepair to gunicorn.
PROXY_ENV = {
    'SCRIPT_NAME': '/homerepair',
    'HTTP_HOST': 'apps.diller.org',
    'HTTP_X_FORWARDED_PROTO': 'https',
    'HTTP_X_FORWARDED_FOR': '203.0.113.9',
}


@pytest.fixture()
def fake_auth(monkeypatch):
    service = FakeAuthService()
    monkeypatch.setattr('app.auth_service', service)
    return service


def callback_after_login(client, next_value, env=PROXY_ENV):
    """Complete a sign-in the way a browser does: /login first, then back.

    /login is what puts the PKCE verifier in the session, so calling the
    callback on its own would be rejected before any redirect is built.
    """
    client.get('/login', environ_overrides=env)
    return client.get(f'/auth/callback?code=abc&next={next_value}',
                      environ_overrides=env)


class EchoPathApp:
    def __call__(self, environ, start_response):
        body = (
            f"SCRIPT_NAME={environ.get('SCRIPT_NAME', '')};"
            f"PATH_INFO={environ.get('PATH_INFO', '')}"
        ).encode()
        start_response('200 OK', [('Content-Type', 'text/plain')])
        return [body]


def call_wsgi(app, path):
    response = {}

    def start_response(status, headers):
        response['status'] = status
        response['headers'] = headers

    body = b''.join(app({'PATH_INFO': path, 'SCRIPT_NAME': ''}, start_response))
    return response['status'], body.decode()


def test_prefix_middleware_strips_prefix_and_sets_script_name():
    wrapped = PrefixMiddleware(EchoPathApp(), '/homerepair')

    status, body = call_wsgi(wrapped, '/homerepair/properties')

    assert status == '200 OK'
    assert body == 'SCRIPT_NAME=/homerepair;PATH_INFO=/properties'


def test_prefix_middleware_maps_prefix_root_to_app_root():
    wrapped = PrefixMiddleware(EchoPathApp(), '/homerepair')

    status, body = call_wsgi(wrapped, '/homerepair')

    assert status == '200 OK'
    assert body == 'SCRIPT_NAME=/homerepair;PATH_INFO=/'


def test_prefix_middleware_rejects_paths_outside_prefix():
    wrapped = PrefixMiddleware(EchoPathApp(), '/homerepair')

    status, body = call_wsgi(wrapped, '/projects')

    assert status == '404 Not Found'
    assert body == 'Not Found'


def test_url_generation_uses_script_name_prefix(client):
    response = client.get('/', environ_overrides={'SCRIPT_NAME': '/homerepair'})

    assert response.status_code == 200
    assert b'href="/homerepair/properties"' in response.data
    assert b'href="/homerepair/static/css/style.css"' in response.data


def test_supabase_callback_url_uses_forwarded_https_scheme(anonymous_client, fake_auth):
    """nginx terminates TLS, so the app must not hand Supabase an http:// URL."""
    anonymous_client.get('/login?next=/properties', environ_overrides=PROXY_ENV)

    assert fake_auth.login_redirect_url == (
        'https://apps.diller.org/homerepair/auth/callback?next=/properties'
    )


def test_post_login_redirect_keeps_the_mount_prefix(anonymous_client, fake_auth):
    response = callback_after_login(anonymous_client, '/properties')

    assert response.headers['Location'] == '/homerepair/properties'


def test_login_redirect_for_anonymous_users_keeps_the_mount_prefix(anonymous_client):
    response = anonymous_client.get('/properties', environ_overrides=PROXY_ENV)

    assert response.headers['Location'] == '/homerepair/login?next=/properties'


def test_already_prefixed_next_is_not_doubled(anonymous_client, fake_auth):
    response = callback_after_login(anonymous_client, '/homerepair/vendors')

    assert response.headers['Location'] == '/homerepair/vendors'


@pytest.mark.parametrize('hostile_next', [
    'https://evil.example.com/steal',
    '//evil.example.com/steal',
    'http://evil.example.com',
    '/\\evil.example.com',
])
def test_offsite_next_targets_fall_back_to_the_dashboard(
        anonymous_client, fake_auth, hostile_next):
    """A crafted login link must not bounce an authenticated user off-site."""
    response = callback_after_login(anonymous_client, hostile_next)

    assert response.headers['Location'] == '/homerepair/'


def test_status_update_returns_to_a_local_referrer_only(client, db):
    from test_routes import create_project, create_property

    create_property(client)
    prop = db.execute('SELECT * FROM property').fetchone()
    create_project(client, prop['id'])
    project = db.execute('SELECT * FROM project').fetchone()

    # The signed-in cookie belongs to localhost, so keep the host consistent
    # and vary only the referring site.
    mounted = {'SCRIPT_NAME': '/homerepair'}
    offsite = client.post(
        f'/projects/{project["id"]}/status', data={'status': 'in_progress'},
        environ_overrides=mounted, headers={'Referer': 'https://evil.example.com/x'},
    )
    local = client.post(
        f'/projects/{project["id"]}/status', data={'status': 'completed'},
        environ_overrides=mounted,
        headers={'Referer': 'http://localhost/homerepair/projects'},
    )

    assert offsite.headers['Location'] == f'/homerepair/projects/{project["id"]}'
    assert local.headers['Location'] == '/homerepair/projects'
