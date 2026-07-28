# HomeRepairManager

Flask app for tracking home repair properties, vendors, projects, and audit
history. Multi-tenant: users sign in with Google and each account sees only its
own records.

Installing it? See **[INSTALL.md](INSTALL.md)**.

## What it does

Properties hold projects and maintenance items.

A project carries status, category, priority, and dates, and a **work log** of
what each contractor did: date, vendor, amount, and description. The project's
cost is the sum of those entries rather than a figure kept by hand, so it cannot
drift from what was actually paid.

A maintenance item is recurring upkeep that is not a project — an HVAC service,
gutter clearing — with a cadence and a history of visits. Its next due date is
derived from the latest visit, and the dashboard surfaces anything overdue or
due within thirty days.

Files attach to a project, to a single work entry within it, or to a maintenance
item, so a contractor's invoice can sit against that contractor's work rather
than in one undifferentiated pile.

Every create, edit, status change, and delete is recorded in a per-user audit
log, field by field.

## Multi-tenancy

Every signed-in Google account is its own tenant. Properties, vendors, projects,
and audit entries carry a `user_id` pointing at the `app_user` row for the
account that created them, and every query in `app.py` filters on the signed-in
user.

Isolation is enforced, not merely visual:

- A record belonging to another account returns **404**, not a redirect that
  would confirm it exists.
- `UPDATE` and `DELETE` carry the `user_id` predicate themselves, so a mistake
  in a lookup cannot become a cross-tenant write.
- A project can only reference a property or vendor the same account owns, which
  closes the gap where a crafted form post could attach a project to someone
  else's property.

`tests/test_tenancy.py` runs two tenants side by side and asserts that lists,
dashboard totals, detail views, writes, audit entries, and project links never
cross between them.

The session cookie identifies the tenant, so `SECRET_KEY` must be a real random
value in production — a forged cookie would otherwise reach any account. The app
warns at startup if the development default is still in use.

### Claiming pre-multi-user data

Rows created before multi-tenancy have no owner and are invisible to every
account. Set `LEGACY_OWNER_EMAIL` to the address that should inherit them; the
next sign-in by that account claims every unowned row and reports how many moved.
Leave it blank to keep that data permanently unowned.

The schema migration is automatic: on startup the app adds any missing `user_id`
columns and indexes to an existing `instance/homerepair.db`.

## Authentication

Supabase Auth with Google as the identity provider, using the **PKCE** flow. A
per-sign-in code verifier is held in the session, its SHA-256 challenge goes to
Supabase, and the returned authorization code is exchanged for a user. The
verifier is consumed on use, so a replayed callback fails.

PKCE is not optional here. Without a code challenge Supabase falls back to the
implicit grant and returns the token in the URL fragment, which a browser never
sends to the server — leaving the callback with nothing to exchange and the
browser looping between app and provider.

Sign-in failures render the login page with the reason rather than redirecting
back into the flow, so an error shows the error instead of looping.

## Running behind an nginx subpath proxy

The app mounts at `APPLICATION_ROOT` (for example `/homerepair`), served by
gunicorn on a localhost port with nginx proxying to it. Two pieces make that
work:

- `PrefixMiddleware` strips the prefix and sets `SCRIPT_NAME`, so `url_for()`
  emits prefixed links for every page, form, and static asset.
- `ProxyFix` reads `X-Forwarded-Proto` and `X-Forwarded-For` from nginx. Without
  it the app believes it is serving plain http and hands Supabase an `http://`
  callback URL, which fails the redirect allowlist.

`?next=` values are stored app-relative and re-prefixed on redirect, so a login
that interrupts a deep link returns to the right page under the prefix. Values
pointing at another site are discarded rather than followed.

## Deployment

```bash
git clone https://github.com/dillera/homeRepairManager.git ~/homeRepairManager
cd ~/homeRepairManager
sudo ./deploy/setup.sh
```

The installer finds a free localhost port, mounts the app under an existing
nginx vhost, and installs a systemd unit that survives reboots.
`./deploy/setup.sh --inspect` shows what it would do without root and without
changing anything. Full walkthrough in [INSTALL.md](INSTALL.md); mechanics in
[deploy/README.md](deploy/README.md).

## Configuration

All settings live in `.env` in the checkout, read by systemd through
`EnvironmentFile`. A restart applies changes. See the table in
[INSTALL.md](INSTALL.md#configuration).

## Tests

```bash
venv/bin/python -m pytest
```

Covers tenant isolation, the subpath and proxy behaviour, the PKCE flow and its
loop guard, route behaviour, and the audit log.
