# Installing HomeRepairManager

End state: the app served at `https://your-host/homerepair/`, behind your
existing nginx vhost, running under systemd and surviving reboots, with Google
sign-in and each user's data isolated from everyone else's.

Work through the parts in order. Part 1 is done in a browser and is where most
sign-in problems come from; part 2 is one command on the server.

## Prerequisites

- A Linux server with nginx already serving a TLS vhost
- `python3` with the `venv` module, `git`, and root access
- A Supabase project
- A Google Cloud project for OAuth credentials

## Part 1: Google and Supabase

Three URLs are involved and they are easy to confuse:

| URL | Who calls it | Where it is configured |
| --- | --- | --- |
| `https://<project>.supabase.co/auth/v1/callback` | Google → Supabase | Google Cloud |
| `https://your-host/homerepair/auth/callback` | Supabase → this app | Supabase |
| `https://your-host/homerepair/login` | Browser → this app | nothing to configure |

### 1. Create the Google OAuth client

In Google Cloud Console, under *APIs & Services → Credentials*, create an OAuth
2.0 Client ID of type **Web application**. Set the authorized redirect URI to
your Supabase callback:

```text
https://<your-project-ref>.supabase.co/auth/v1/callback
```

That is Google → Supabase. It is **not** this app's callback. Copy the Client
ID and Client Secret.

### 2. Enable Google in Supabase

In the Supabase dashboard, *Authentication → Providers → Google*: enable it and
paste in both the Client ID **and the Client Secret**.

Missing the secret is a common trap, because the sign-in still starts and only
fails at the handoff:

```json
{"code":400,"error_code":"validation_failed",
 "msg":"Unsupported provider: missing OAuth secret"}
```

### 3. Allowlist this app's callback

In *Authentication → URL Configuration*, add the app's callback as a redirect
URL. The app appends a `?next=` parameter so it can return you to the page you
were heading for, which means an exact-match entry will not match. Use the
wildcard form:

```text
https://your-host/homerepair/auth/callback**
```

Add a local entry too if you develop against the same project:

```text
http://localhost:5000/auth/callback**
```

`deploy/setup.sh` prints the exact line to paste when it finishes.

## Part 2: Install on the server

Clone as your normal user — **not** with `sudo`. The service runs as whoever
owns the checkout, and that ownership is what lets it read a home directory
that is not world-readable.

```bash
git clone https://github.com/dillera/homeRepairManager.git ~/homeRepairManager
cd ~/homeRepairManager
```

Look before you leap. This needs no root and changes nothing:

```bash
./deploy/setup.sh --inspect
```

It prints the nginx server blocks it can see, the ports it considers taken, and
the port it would choose. Then install:

```bash
sudo ./deploy/setup.sh
```

It asks for the subpath (default `/homerepair`), which server block to mount
under (defaulting to the first with TLS), and your Supabase URL and anon key.
Then it creates a virtualenv, runs the test suite, writes `.env`, installs and
starts the systemd unit, and adds an include to the chosen vhost — validating
with `nginx -t` and rolling back from a timestamped backup if nginx objects.

A failing test suite aborts before anything is installed.

### If the checkout lives under /root

`/root` is mode `700`, so no unprivileged account can traverse into it whoever
owns the files. The script detects this and offers to run the service as root,
which is the only thing that works from that location. To avoid it, put the
checkout somewhere an ordinary user owns and re-run.

## Part 3: Verify

```bash
systemctl status homerepair
curl -sI https://your-host/homerepair/ | head -1     # 302 to /homerepair/login
```

Then open `https://your-host/homerepair/` and sign in with Google. On success
you land on the dashboard.

## Configuration

Everything lives in `.env` in the checkout. systemd reads it through
`EnvironmentFile`, so **a restart is what applies a change** — nothing watches
the file:

```bash
nano ~/homeRepairManager/.env
sudo systemctl restart homerepair
```

Nothing loads `.env` implicitly. Flask does not read it on its own, and neither
does gunicorn; it works only because the unit names it.

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Signs the session cookie. Generated if absent. See below. |
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` |
| `SUPABASE_ANON_KEY` | The anon public key. Safe to expose; it is not a service key. |
| `APPLICATION_ROOT` | Subpath the app is mounted at, e.g. `/homerepair` |
| `FLASK_INSTANCE_PATH` | Directory holding `homerepair.db` |
| `SESSION_COOKIE_SECURE` | `1` wherever TLS is available |
| `LEGACY_OWNER_EMAIL` | Optional. Claims rows created before multi-user support. |

`SECRET_KEY` deserves care: the signed session cookie is the only thing
separating one tenant from another, so a guessable value means a forged cookie
can reach any account. The installer generates 256 bits of randomness. The app
logs a warning at startup if the built-in development default is still in use.

`deploy/setup.sh` always rewrites `APPLICATION_ROOT`, `FLASK_INSTANCE_PATH` and
`SESSION_COOKIE_SECURE` from what the run actually configured, because a `.env`
copied from `.env.example` carries `FLASK_INSTANCE_PATH=/opt/apps/homerepair/instance`
and would put the database somewhere that does not exist on your host.

## Updating

```bash
cd ~/homeRepairManager
git pull
sudo systemctl restart homerepair
```

Re-run `sudo ./deploy/setup.sh` only when the port, subpath, or vhost changes.
Re-running is safe: the installed service keeps its port, and credentials are
read back from `.env` rather than re-prompted.

## Troubleshooting

Start here:

```bash
journalctl -u homerepair -n 50
grep homerepair /var/log/nginx/access.log | tail -20
```

**Sign-in bounces between the app, Supabase and Google forever.** The callback
is arriving without a `?code=` parameter. Confirm in the nginx access log — you
will see `/auth/callback?next=/` repeating with no `code`. Supabase only returns
a code when the authorize request carries a PKCE challenge; without one it uses
the implicit grant and puts the token in the URL fragment, which a browser never
sends to the server. Current versions send the challenge. If you see this on an
older checkout, update.

**`Unsupported provider: missing OAuth secret`.** The Google Client Secret is
not set in Supabase. See part 1, step 2.

**Sign-in returns to an error page instead of the dashboard.** Read the message
on the page — it now carries the reason. `Supabase did not return an
authorization code` usually means the callback URL is not allowlisted; check
for the trailing `**`.

**The callback URL is `http://` instead of `https://`.** nginx must pass
`X-Forwarded-Proto`, and the app must be behind `ProxyFix` to read it. The
generated nginx snippet sets the header. Without this, Supabase rejects the
redirect as unlisted.

**Editing `.env` changes nothing.** Restart the service. Nothing reloads it.

**404 at the subpath.** Check that the include landed in the TLS server block
rather than a `listen 80` block that returns 404 before reaching it:

```bash
grep -n "include.*homerepair" /etc/nginx/sites-available/your-vhost
nginx -t
```

**Service will not start.** `journalctl -u homerepair -n 50`. If SELinux is
enforcing and the checkout is under a home directory, also check
`ausearch -m avc -ts recent`.

## Local development

```bash
python3 -m venv venv
venv/bin/python -m pip install -r requirements.txt
cp .env.example .env          # then edit it
venv/bin/python -m pytest
venv/bin/python app.py        # http://localhost:5000
```

`.env` is not read automatically outside systemd. Export the variables into
your shell, or run under a tool that loads dotenv files.
