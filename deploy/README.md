# Server setup

`setup.sh` installs HomeRepairManager on a Linux server from the checkout it is
run out of. The app is served in place — there is no copy step, so updating is
`git pull` followed by a service restart.

```bash
sudo git clone https://github.com/dillera/homeRepairManager.git /opt/homeRepairManager
cd /opt/homeRepairManager
sudo ./deploy/setup.sh
```

## What it does

1. Scans the enabled nginx configuration (`sites-enabled`, `conf.d`,
   `nginx.conf`), resolving symlinks so the real files are edited.
2. Picks the lowest free port in 8010-8099, avoiding both ports already used as
   nginx upstreams and ports with something listening on them.
3. Lists the server blocks it found and asks which one to mount the app under,
   defaulting to the first block with TLS.
4. Creates a virtualenv, installs dependencies, and runs the test suite. A
   failing suite aborts before anything is installed.
5. Writes `instance/environment` with a generated `SECRET_KEY` and your Supabase
   credentials, readable only by the service user.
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
credentials and `SECRET_KEY` are read back from `instance/environment` rather
than re-prompted, and every file that gets replaced is copied to
`<file>.bak.<timestamp>` first. If `nginx -t` rejects the result, the vhost is
restored from that backup and the script stops.

## Service user

The service runs as the account that owns the checkout. If that is root, the
script offers to create a dedicated `homerepair` system user instead — the app
should never run as root.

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
cd /opt/homeRepairManager && sudo git pull && sudo systemctl restart homerepair
```

Re-run `sudo ./deploy/setup.sh` only when the port, subpath, or vhost needs to
change.
