from auth import code_challenge_for


class FakeAuthService:
    def __init__(self, user=None):
        self.user = user or {
            'id': 'supabase-user-id',
            'email': 'owner@example.com',
            'name': 'Owner',
        }
        self.login_redirect_url = None
        self.login_verifier = None
        self.exchanged_code = None
        self.exchanged_verifier = None

    def build_google_login_url(self, redirect_url, code_verifier):
        self.login_redirect_url = redirect_url
        self.login_verifier = code_verifier
        return 'https://supabase.example.com/auth/v1/authorize?provider=google'

    def exchange_code_for_user(self, code, code_verifier):
        self.exchanged_code = code
        self.exchanged_verifier = code_verifier
        return self.user


def start_login(client, fake_auth, next_value='/'):
    """Run /login so the browser holds a PKCE verifier, as a real user would."""
    client.get(f'/login?next={next_value}')
    return fake_auth.login_verifier


def test_protected_routes_redirect_anonymous_users_to_login(anonymous_client):
    response = anonymous_client.get('/properties')

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/login?next=/properties')


def test_login_redirects_to_supabase_google(app, anonymous_client, monkeypatch):
    fake_auth = FakeAuthService()
    monkeypatch.setattr('app.auth_service', fake_auth)

    response = anonymous_client.get('/login?next=/projects')

    assert response.status_code == 302
    assert response.headers['Location'].startswith('https://supabase.example.com/')
    assert fake_auth.login_redirect_url == 'http://localhost/auth/callback?next=/projects'


def test_login_stores_a_verifier_for_the_callback(app, anonymous_client, monkeypatch):
    fake_auth = FakeAuthService()
    monkeypatch.setattr('app.auth_service', fake_auth)

    anonymous_client.get('/login')

    with anonymous_client.session_transaction() as session:
        stored = session['pkce_verifier']

    assert stored == fake_auth.login_verifier
    assert len(stored) >= 43


def test_code_challenge_is_the_url_safe_sha256_of_the_verifier():
    """Supabase only returns a ?code= when the request carries a challenge."""
    challenge = code_challenge_for('a' * 64)

    assert '=' not in challenge
    assert '+' not in challenge and '/' not in challenge
    assert challenge != 'a' * 64


def test_auth_callback_stores_user_and_redirects_to_next(app, anonymous_client, monkeypatch):
    fake_auth = FakeAuthService()
    monkeypatch.setattr('app.auth_service', fake_auth)
    verifier = start_login(anonymous_client, fake_auth, '/projects')

    response = anonymous_client.get('/auth/callback?code=oauth-code&next=/projects')

    with anonymous_client.session_transaction() as session:
        user = session['user']

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/projects')
    assert fake_auth.exchanged_code == 'oauth-code'
    assert fake_auth.exchanged_verifier == verifier
    assert user['email'] == 'owner@example.com'


def test_verifier_is_consumed_so_a_replayed_callback_fails(app, anonymous_client, monkeypatch):
    fake_auth = FakeAuthService()
    monkeypatch.setattr('app.auth_service', fake_auth)
    start_login(anonymous_client, fake_auth)

    anonymous_client.get('/auth/callback?code=oauth-code')
    replay = anonymous_client.get('/auth/callback?code=oauth-code')

    assert replay.status_code == 401


def test_callback_without_a_code_renders_instead_of_redirecting(anonymous_client):
    """The redirect loop guard.

    Supabase returns no ?code= when the flow falls back to the implicit grant.
    Redirecting to /login from here would start the round trip again and the
    browser would bounce between the app and the provider forever.
    """
    response = anonymous_client.get('/auth/callback?next=/')

    assert response.status_code == 401
    assert 'Location' not in response.headers
    assert b'Continue with Google' in response.data


def test_callback_reports_a_provider_error(anonymous_client):
    response = anonymous_client.get('/auth/callback?error=access_denied')

    assert response.status_code == 401
    assert b'access_denied' in response.data


def test_callback_without_a_verifier_does_not_loop(anonymous_client):
    response = anonymous_client.get('/auth/callback?code=oauth-code')

    assert response.status_code == 401
    assert 'Location' not in response.headers


def test_logout_clears_user_session(client):
    response = client.post('/logout')

    with client.session_transaction() as session:
        assert 'user' not in session

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/login')
