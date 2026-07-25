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

In Supabase Auth URL configuration, allow the Flask app callback URL. The app
appends a `?next=` parameter, so use the wildcard form:

```text
https://app.diller.org/homerepair/auth/callback**
```

For local development, also allow:

```text
http://localhost:5000/auth/callback**
```

Match the hostname to the one you actually serve. `scripts/deploy.sh` prompts
for it and prints the exact URL to paste into Supabase.

## Running behind an nginx subpath proxy

The app is mounted at `APPLICATION_ROOT` (for example `/homerepair`) and served
by gunicorn on a localhost port, with nginx proxying `https://host/homerepair/`
to it. Two pieces make that work:

- `PrefixMiddleware` strips the prefix and sets `SCRIPT_NAME`, so `url_for()`
  emits prefixed links for every page, form, and static asset.
- `ProxyFix` reads `X-Forwarded-Proto` and `X-Forwarded-For` from nginx. Without
  it the app believes it is serving plain http and hands Supabase an `http://`
  callback URL, which fails the redirect allowlist.

`?next=` values are stored app-relative and re-prefixed on redirect, so a login
that interrupts a deep link returns to the right page under the prefix. Values
pointing at another site are discarded rather than followed.

Set `SESSION_COOKIE_SECURE=1` wherever TLS is available. Both deployment
scripts write it into the generated environment file.

## Required environment variables

```text
SECRET_KEY=change-me
SUPABASE_URL=https://vqxkmogkyazcllrddpym.supabase.co
SUPABASE_ANON_KEY=your-supabase-anon-public-key
APPLICATION_ROOT=/homerepair
FLASK_INSTANCE_PATH=/path/to/instance
LEGACY_OWNER_EMAIL=dillera@dillernet.com
SESSION_COOKIE_SECURE=1
```

`LEGACY_OWNER_EMAIL` is optional and only matters once, for the accounts described under [Claiming pre-multi-user data](#claiming-pre-multi-user-data).

## Deployment

Clone onto the server and run the setup script as root from the checkout:

```bash
git clone https://github.com/dillera/homeRepairManager.git ~/homeRepairManager
cd ~/homeRepairManager
sudo ./deploy/setup.sh
```

Clone as your normal user, not with `sudo`. The service runs as whoever owns
the checkout, which is what lets it read a home directory that is not
world-readable.

It finds a free localhost port, mounts the app on a subpath of an existing nginx
vhost, and installs a systemd unit that survives reboots. `./deploy/setup.sh
--inspect` shows what it would do without root and without changing anything.
See [deploy/README.md](deploy/README.md) for details.

`scripts/deploy.sh` is the older variant. It copies the code to `/opt/apps`
rather than serving it from the checkout, and leaves you to wire the nginx
snippet into a vhost by hand.
