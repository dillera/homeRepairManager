# HomeRepairManager

Flask app for tracking home repair properties, vendors, projects, and audit history.

## Multi-tenancy

Every signed-in Google account is its own tenant. Properties, vendors, projects, and audit entries carry a `user_id` that points at the `app_user` row for the account that created them, and every query in `app.py` filters on the signed-in user. A record belonging to another account is not merely hidden from lists — requesting it directly returns 404, and a project can only reference a property or vendor the same account owns.

The session cookie is what identifies the tenant, so `SECRET_KEY` must be a real random value in production. With the built-in development key, a forged cookie would grant access to any account; the app logs a warning at startup if the default is still in use.

### Claiming pre-multi-user data

Rows created before this change have no owner. They are invisible to every account until claimed. Set `LEGACY_OWNER_EMAIL` to the address that should inherit them — the next login by that account assigns every unowned row to it and flashes how many records moved. Leave the variable blank to keep the old data permanently unowned.

The schema migration is automatic: on startup the app adds any missing `user_id` columns and indexes to an existing `instance/homerepair.db`. No manual SQL is required, but back the file up before the first run of the new code.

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
LEGACY_OWNER_EMAIL=dillera@dillernet.com
```

`LEGACY_OWNER_EMAIL` is optional and only matters once, for the accounts described under [Claiming pre-multi-user data](#claiming-pre-multi-user-data).

## Deployment

Run from a git clone:

```bash
./scripts/deploy.sh
```

The script prompts for install user, install root, gunicorn port, Supabase URL, Supabase anon key, and the legacy owner email. It generates systemd and nginx config files and asks before replacing existing files.
