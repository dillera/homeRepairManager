# Server setup

`setup.sh` installs HomeRepairManager on a Linux server from the checkout it is
run out of. The app is served in place — there is no copy step, so updating is
`git pull` followed by a service restart.

```bash
git clone https://github.com/dillera/homeRepairManager.git ~/homeRepairManager
cd ~/homeRepairManager
sudo ./deploy/setup.sh
```

Clone as your normal user. Only the setup script itself needs root.

## What it does

1. Scans the enabled nginx configuration (`sites-enabled`, `conf.d`,
   `nginx.conf`), resolving symlinks so the real files are edited.
2. Picks the lowest free port in 8010-8099, avoiding both ports already used as
   nginx upstreams and ports with something listening on them.
3. Lists the server blocks it found and asks which one to mount the app under,
   defaulting to the first block with TLS.
4. Creates a virtualenv, installs dependencies, and runs the test suite. A
   failing suite aborts before anything is installed.
5. Writes `.env` in the checkout with a generated `SECRET_KEY` and your Supabase
   credentials, mode `600`. systemd reads it directly through `EnvironmentFile`,
   so it is the single place to change settings.
6. Installs and enables a systemd unit, so the app restarts on failure and comes
   back after a reboot.
7. Writes `/etc/nginx/snippets/homerepair.conf` and includes it in the chosen
   server block, then validates with `nginx -t` before reloading.

## Looking before you leap

`--inspect` needs no root and changes nothing. It prints the server blocks it
can see, the ports it considers taken, and the port it would choose:

```bash
./deploy/setup.sh --inspect
```

## Re-running

Safe to re-run. An installed service keeps its port, existing Supabase
credentials and `SECRET_KEY` are read back from `.env` rather than re-prompted,
and every file that gets replaced is copied to `<file>.bak.<timestamp>` first.
If `nginx -t` rejects the result, the vhost is restored from that backup and the
script stops.

`APPLICATION_ROOT`, `FLASK_INSTANCE_PATH` and `SESSION_COOKIE_SECURE` are always
rewritten to match what the run configured. Copying `.env.example` onto a server
otherwise leaves `FLASK_INSTANCE_PATH` pointing at a directory that does not
exist there, quietly putting the database somewhere unexpected.

## Changing settings later

Edit `.env` in the checkout and restart:

```bash
nano ~/homeRepairManager/.env
sudo systemctl restart homerepair
```

Nothing loads `.env` automatically — Flask does not read it, and gunicorn does
not either. It works because the systemd unit names it in `EnvironmentFile`, so
a restart is what applies a change.

## Running from a home directory

This is the expected layout, and the reason the clone should not be done with
`sudo`. The service runs as the account that owns the checkout, so a home
directory with the common `700` mode still works — the app is reading its
owner's own files.

nginx never reads the checkout. It proxies every request, static files
included, so it needs no access to your home directory at all.

If the checkout ends up root-owned, the script warns and offers a service user,
defaulting to the owner of the enclosing home directory. It then verifies that
the chosen account can actually read `app.py` and stops with the fix if it
cannot, rather than leaving systemd to fail with a bare permission error.

On SELinux systems, files under `/home` carry a label that a systemd service may
not be permitted to execute. If the service fails to start while SELinux is
enforcing, the script points you at `ausearch -m avc -ts recent`.

## Tunables

Set these in the environment to override the defaults:

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_NAME` | `homerepair` | Names the systemd unit and nginx snippet |
| `PORT_RANGE_START` / `PORT_RANGE_END` | `8010` / `8099` | Port search range |
| `GUNICORN_WORKERS` | `3` | Worker processes |
| `NGINX_ROOT` | `/etc/nginx` | Config tree to scan |
| `SYSTEMD_DIR` | `/etc/systemd/system` | Where the unit is written |

## After the first run

The script prints the exact Supabase redirect URL to allowlist. It ends in `**`
because the app appends a `?next=` parameter, which an exact-match entry will
not accept.

## Afterwards

```bash
systemctl status homerepair
journalctl -u homerepair -f
```

To update:

```bash
cd ~/homeRepairManager && git pull && sudo systemctl restart homerepair
```

Re-run `sudo ./deploy/setup.sh` only when the port, subpath, or vhost needs to
change.
