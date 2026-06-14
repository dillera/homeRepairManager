class FakeAuthService:
    def __init__(self, user=None):
        self.user = user or {
            'id': 'supabase-user-id',
            'email': 'owner@example.com',
            'name': 'Owner',
        }
        self.login_redirect_url = None
        self.exchanged_code = None

    def build_google_login_url(self, redirect_url):
        self.login_redirect_url = redirect_url
        return 'https://supabase.example.com/auth/v1/authorize?provider=google'

    def exchange_code_for_user(self, code):
        self.exchanged_code = code
        return self.user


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


def test_auth_callback_stores_user_and_redirects_to_next(app, anonymous_client, monkeypatch):
    fake_auth = FakeAuthService()
    monkeypatch.setattr('app.auth_service', fake_auth)

    response = anonymous_client.get('/auth/callback?code=oauth-code&next=/projects')

    with anonymous_client.session_transaction() as session:
        user = session['user']

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/projects')
    assert fake_auth.exchanged_code == 'oauth-code'
    assert user['email'] == 'owner@example.com'


def test_auth_callback_rejects_missing_code(anonymous_client):
    response = anonymous_client.get('/auth/callback')

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/login')


def test_logout_clears_user_session(client):
    response = client.post('/logout')

    with client.session_transaction() as session:
        assert 'user' not in session

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/login')
