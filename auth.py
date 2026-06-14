import os
from urllib.parse import urlencode


class AuthConfigError(RuntimeError):
    pass


class SupabaseAuthService:
    def __init__(self, supabase_url=None, supabase_anon_key=None):
        self.supabase_url = (supabase_url or os.environ.get('SUPABASE_URL', '')).rstrip('/')
        self.supabase_anon_key = supabase_anon_key or os.environ.get('SUPABASE_ANON_KEY', '')

    def build_google_login_url(self, redirect_url):
        self._require_config()
        params = urlencode({
            'provider': 'google',
            'redirect_to': redirect_url,
        })
        return f'{self.supabase_url}/auth/v1/authorize?{params}'

    def exchange_code_for_user(self, code):
        self._require_config()
        from supabase import create_client

        client = create_client(self.supabase_url, self.supabase_anon_key)
        auth_response = client.auth.exchange_code_for_session({'auth_code': code})
        user = auth_response.user
        metadata = getattr(user, 'user_metadata', {}) or {}
        return {
            'id': user.id,
            'email': user.email,
            'name': metadata.get('full_name') or metadata.get('name') or user.email,
        }

    def _require_config(self):
        if not self.supabase_url or not self.supabase_anon_key:
            raise AuthConfigError('Supabase auth requires SUPABASE_URL and SUPABASE_ANON_KEY.')
