import base64
import hashlib
import json
import os
import secrets
import urllib.error
import urllib.request
from urllib.parse import urlencode


class AuthConfigError(RuntimeError):
    pass


class AuthExchangeError(RuntimeError):
    pass


def generate_code_verifier():
    return secrets.token_urlsafe(64)


def code_challenge_for(verifier):
    digest = hashlib.sha256(verifier.encode('ascii')).digest()
    return base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')


class SupabaseAuthService:
    """Supabase Google sign-in using the PKCE flow.

    PKCE is what makes Supabase return the authorization code as a query
    parameter. Without a code challenge it falls back to the implicit flow and
    puts the token in the URL fragment, which a browser never sends to the
    server, leaving the callback with nothing to exchange.
    """

    def __init__(self, supabase_url=None, supabase_anon_key=None):
        self.supabase_url = (supabase_url or os.environ.get('SUPABASE_URL', '')).rstrip('/')
        self.supabase_anon_key = supabase_anon_key or os.environ.get('SUPABASE_ANON_KEY', '')

    def build_google_login_url(self, redirect_url, code_verifier):
        self._require_config()
        params = urlencode({
            'provider': 'google',
            'redirect_to': redirect_url,
            'code_challenge': code_challenge_for(code_verifier),
            'code_challenge_method': 's256',
        })
        return f'{self.supabase_url}/auth/v1/authorize?{params}'

    def exchange_code_for_user(self, code, code_verifier):
        self._require_config()
        body = self._post_json(
            f'{self.supabase_url}/auth/v1/token?grant_type=pkce',
            {'auth_code': code, 'code_verifier': code_verifier},
        )
        user = body.get('user') or {}
        if not user.get('id'):
            raise AuthExchangeError('Supabase returned no user for this sign-in.')
        metadata = user.get('user_metadata') or {}
        return {
            'id': user['id'],
            'email': user.get('email'),
            'name': (metadata.get('full_name') or metadata.get('name')
                     or user.get('email')),
        }

    def _post_json(self, url, payload):
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers={
                'apikey': self.supabase_anon_key,
                'Authorization': f'Bearer {self.supabase_anon_key}',
                'Content-Type': 'application/json',
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode('utf-8', 'replace').strip()[:300]
            raise AuthExchangeError(
                f'Supabase rejected the sign-in ({exc.code}): {detail}'
            ) from exc
        except urllib.error.URLError as exc:
            raise AuthExchangeError(f'Could not reach Supabase: {exc.reason}') from exc
        except json.JSONDecodeError as exc:
            raise AuthExchangeError('Supabase returned a malformed response.') from exc

    def _require_config(self):
        if not self.supabase_url or not self.supabase_anon_key:
            raise AuthConfigError('Supabase auth requires SUPABASE_URL and SUPABASE_ANON_KEY.')
