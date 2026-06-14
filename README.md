# HomeRepairManager

Flask app for tracking home repair properties, vendors, projects, and audit history.

## Local test suite

```bash
venv/bin/python -m pytest
```

## Supabase Google auth setup

This app uses Supabase Auth with Google as the identity provider.

### Google Cloud OAuth callback

In Google Cloud Console, configure the OAuth client redirect URI to Supabase's callback URL:

```text
https://vqxkmogkyazcllrddpym.supabase.co/auth/v1/callback
```

That URL is Google -> Supabase. It is not the Flask app callback.

### Supabase app redirect URL

In Supabase Auth URL configuration, allow the Flask app callback URL:

```text
https://app.diller.org/homerepair/auth/callback
```

For local development, also allow:

```text
http://localhost:5000/auth/callback
```

## Required environment variables

```text
SECRET_KEY=change-me
SUPABASE_URL=https://vqxkmogkyazcllrddpym.supabase.co
SUPABASE_ANON_KEY=your-supabase-anon-public-key
APPLICATION_ROOT=/homerepair
FLASK_INSTANCE_PATH=/path/to/instance
```

## Deployment

Run from a git clone:

```bash
./scripts/deploy.sh
```

The script prompts for install user, install root, gunicorn port, Supabase URL, and Supabase anon key. It generates systemd and nginx config files and asks before replacing existing files.
