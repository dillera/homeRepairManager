#!/usr/bin/env bash
#
# In-place server setup for HomeRepairManager.
#
# Clone as your normal user, then run this as root from inside the checkout:
#
#     git clone https://github.com/dillera/homeRepairManager.git ~/homeRepairManager
#     cd ~/homeRepairManager
#     sudo ./deploy/setup.sh
#
# Cloning as yourself matters: the service runs as the account that owns the
# checkout, which is what lets it read a home directory that is not
# world-readable. Do not clone with sudo.
#
# The app is served from the checkout it finds itself in. The script picks a
# free localhost port, proxies a subpath of an existing nginx vhost to it, and
# installs a systemd unit so the app comes back after a reboot.
#
# Re-running is safe: an already-installed instance keeps its port, and every
# file the script would replace is backed up first.

set -euo pipefail

# Paths are overridable so the discovery logic can be exercised against
# fixtures without touching a real system.
NGINX_ROOT="${NGINX_ROOT:-/etc/nginx}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
PORT_RANGE_START="${PORT_RANGE_START:-8010}"
PORT_RANGE_END="${PORT_RANGE_END:-8099}"
APP_NAME="${APP_NAME:-homerepair}"
GUNICORN_WORKERS="${GUNICORN_WORKERS:-3}"

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SNIPPET_PATH="$NGINX_ROOT/snippets/$APP_NAME.conf"
SERVICE_NAME="$APP_NAME.service"
SERVICE_PATH="$SYSTEMD_DIR/$SERVICE_NAME"
INSTANCE_DIR="$REPO_DIR/instance"
VENV_DIR="$REPO_DIR/venv"
# The .env name people expect, and the one .env.example documents. systemd
# reads it directly via EnvironmentFile, so there is one place to edit.
ENVIRONMENT_FILE="$REPO_DIR/.env"
LEGACY_ENVIRONMENT_FILE="$INSTANCE_DIR/environment"
BACKUP_SUFFIX=".bak.$(date +%Y%m%d%H%M%S)"

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

prompt() {
    local label="$1" default_value="${2:-}" value
    if [[ ! -t 0 ]]; then
        [[ -n "$default_value" ]] || die "No terminal to ask for: $label"
        printf '%s\n' "$default_value"
        return
    fi
    read -r -p "$label${default_value:+ [$default_value]}: " value </dev/tty
    printf '%s\n' "${value:-$default_value}"
}

# Same, but an empty answer is a legitimate one.
prompt_optional() {
    local label="$1" value
    [[ -t 0 ]] || return 0
    read -r -p "$label [none]: " value </dev/tty
    printf '%s\n' "$value"
}

confirm() {
    local label="$1" value
    [[ -t 0 ]] || return 1
    read -r -p "$label [y/N]: " value </dev/tty
    [[ "$value" == y || "$value" == Y ]]
}

backup_file() {
    local path="$1"
    [[ -e "$path" ]] || return 0
    cp -a "$path" "$path$BACKUP_SUFFIX"
    info "Backed up $path -> $path$BACKUP_SUFFIX"
}

# --- nginx inspection ------------------------------------------------------

# Enabled configs only, resolved through symlinks so sites-enabled entries are
# edited at their real location in sites-available rather than being replaced.
nginx_config_files() {
    local dir
    {
        for dir in "$NGINX_ROOT/sites-enabled" "$NGINX_ROOT/conf.d"; do
            [[ -d "$dir" ]] && find -L "$dir" -type f 2>/dev/null
        done
        [[ -f "$NGINX_ROOT/nginx.conf" ]] && printf '%s\n' "$NGINX_ROOT/nginx.conf"
    } | while read -r path; do
        readlink -f "$path" 2>/dev/null || printf '%s\n' "$path"
    done | awk '!seen[$0]++'
    return 0
}

# Every localhost port already spoken for, whether by an nginx upstream or by
# a process currently listening.
used_ports() {
    nginx_config_files | while read -r file; do
        sed 's/#.*//' "$file" 2>/dev/null \
            | grep -oE '(127\.0\.0\.1|localhost):[0-9]{2,5}' \
            | grep -oE '[0-9]+$' || true
    done

    if command -v ss >/dev/null 2>&1; then
        ss -ltnH 2>/dev/null | awk '{print $4}' | grep -oE ':[0-9]{2,5}$' | tr -d ':' || true
    elif command -v netstat >/dev/null 2>&1; then
        netstat -ltn 2>/dev/null | awk '{print $4}' \
            | grep -oE '[:.][0-9]{2,5}$' | tr -d ':.' || true
    fi
}

pick_port() {
    local taken port
    taken="$(used_ports | sort -un)"
    for ((port = PORT_RANGE_START; port <= PORT_RANGE_END; port++)); do
        if ! grep -qx "$port" <<<"$taken"; then
            printf '%s\n' "$port"
            return 0
        fi
    done
    die "No free port in range $PORT_RANGE_START-$PORT_RANGE_END."
}

# Emits one record per server block: file|start|end|has_tls|server_names
list_server_blocks() {
    local file
    nginx_config_files | while read -r file; do
        awk -v file="$file" '
            {
                line = $0
                sub(/#.*/, "", line)

                # A server block may sit at the top level of a vhost file or be
                # nested inside http { } in nginx.conf, so track its own depth
                # rather than assuming zero.
                if (!in_server && line ~ /(^|[[:space:]])server[[:space:]]*\{/) {
                    in_server = 1; start = NR; tls = 0; names = ""
                    server_depth = depth
                }
                if (in_server) {
                    if (line ~ /ssl/ || line ~ /listen[^;]*443/) tls = 1
                    if (line ~ /server_name/) {
                        copy = line
                        sub(/.*server_name[[:space:]]+/, "", copy)
                        sub(/;.*/, "", copy)
                        names = (names == "" ? copy : names " " copy)
                    }
                }

                depth += gsub(/\{/, "{", line) - gsub(/\}/, "}", line)

                if (in_server && depth <= server_depth) {
                    if (names == "") names = "(no server_name)"
                    print file "|" start "|" NR "|" tls "|" names
                    in_server = 0
                }
            }
        ' "$file" 2>/dev/null
    done
}

# --- Inspection mode -------------------------------------------------------

# Shows what the script would find without needing root or changing anything.
if [[ "${1:-}" == "--inspect" ]]; then
    printf 'nginx root: %s\n\nserver blocks:\n' "$NGINX_ROOT"
    list_server_blocks | while IFS='|' read -r f s e tls names; do
        printf '  %-34s %s (lines %s-%s%s)\n' "$names" "$f" "$s" "$e" \
            "$([[ "$tls" == 1 ]] && echo ', TLS')"
    done
    printf '\nports in use: %s\n' "$(used_ports | sort -un | tr '\n' ' ')"
    printf 'next free port: %s\n' "$(pick_port)"
    exit 0
fi

# --- Preflight -------------------------------------------------------------

[[ "$(id -u)" -eq 0 ]] || die "Run as root: sudo ./deploy/setup.sh"

(( BASH_VERSINFO[0] >= 4 )) || die "Bash 4 or newer is required."

for cmd in python3 nginx systemctl awk grep sed useradd; do
    command -v "$cmd" >/dev/null 2>&1 || die "Missing required command: $cmd"
done

[[ -f "$REPO_DIR/app.py" && -f "$REPO_DIR/requirements.txt" ]] \
    || die "$REPO_DIR does not look like a HomeRepairManager checkout."

# The test suite imports app.py from the working directory, so run everything
# from the checkout no matter where the script was invoked.
cd "$REPO_DIR"

info "Deploying from $REPO_DIR"

# --- Gather settings -------------------------------------------------------

# An existing install keeps its port so the vhost stays pointed at the app.
EXISTING_PORT=""
if [[ -f "$SERVICE_PATH" ]]; then
    EXISTING_PORT="$(grep -oE '127\.0\.0\.1:[0-9]+' "$SERVICE_PATH" | head -1 | grep -oE '[0-9]+$' || true)"
fi

if [[ -n "$EXISTING_PORT" ]]; then
    APP_PORT="$EXISTING_PORT"
    info "Reusing port $APP_PORT from the installed service."
else
    APP_PORT="$(pick_port)"
    info "Selected free port $APP_PORT (range $PORT_RANGE_START-$PORT_RANGE_END)."
fi

URL_PREFIX="$(prompt 'URL subpath to serve the app under' "/$APP_NAME")"
URL_PREFIX="/${URL_PREFIX#/}"
URL_PREFIX="${URL_PREFIX%/}"
[[ -n "$URL_PREFIX" ]] || die "A subpath is required, for example /$APP_NAME."

# Walk up from the checkout for the first non-root owner. For a clone under
# /home/alice this finds alice even when the checkout itself ended up
# root-owned, which is the right service account either way.
enclosing_owner() {
    local dir="$REPO_DIR" owner
    while [[ "$dir" != / ]]; do
        owner="$(stat -c '%U' "$dir" 2>/dev/null || echo root)"
        if [[ "$owner" != root ]]; then
            printf '%s\n' "$owner"
            return
        fi
        dir="$(dirname "$dir")"
    done
    printf '%s\n' "$APP_NAME"
}

as_user() {
    local user="$1"; shift
    if command -v runuser >/dev/null 2>&1; then
        runuser -u "$user" -- "$@"
    else
        sudo -u "$user" -- "$@"
    fi
}

# The account that owns the checkout runs the service.
SERVICE_USER="$(stat -c '%U' "$REPO_DIR" 2>/dev/null || echo root)"
if [[ "$SERVICE_USER" == root ]]; then
    CANDIDATE="$(enclosing_owner)"
    if [[ "$CANDIDATE" != "$APP_NAME" ]]; then
        warn "The checkout is owned by root."
        SERVICE_USER="$(prompt 'Run the service as which user' "$CANDIDATE")"
    else
        # /root is mode 700, so a checkout below it is unreadable to any
        # unprivileged account no matter who owns the files. Running as root is
        # then the only option that works from this location.
        warn "$REPO_DIR sits under a directory only root can traverse."
        warn "An unprivileged service account could not read it from here."
        SERVICE_USER="$(prompt 'Run the service as which user (root to accept)' root)"
    fi
    if [[ "$SERVICE_USER" != root ]] && ! id "$SERVICE_USER" >/dev/null 2>&1; then
        NOLOGIN="$(command -v nologin || echo /usr/sbin/nologin)"
        info "Creating system user $SERVICE_USER"
        useradd --system --no-create-home --shell "$NOLOGIN" "$SERVICE_USER"
    fi
else
    info "Service will run as $SERVICE_USER (owner of the checkout)."
fi

if [[ "$SERVICE_USER" == root ]]; then
    warn "Running as root. Whatever the app can be induced to do, it does with"
    warn "full privileges. Move the checkout outside /root to avoid that."
elif ! as_user "$SERVICE_USER" test -r "$REPO_DIR/app.py" 2>/dev/null; then
    # Fail here with the fix rather than leaving systemd to report a bare
    # permission error after everything else is installed.
    die "$SERVICE_USER cannot read $REPO_DIR/app.py.
  Either re-clone it as $SERVICE_USER, or hand it over:
      chown -R $SERVICE_USER $REPO_DIR
  and make sure every parent directory is traversable by $SERVICE_USER."
fi

# --- Choose the vhost to mount under ---------------------------------------

mapfile -t BLOCKS < <(list_server_blocks)
[[ ${#BLOCKS[@]} -gt 0 ]] || die "Found no nginx server blocks under $NGINX_ROOT."

info "nginx server blocks found:"
for i in "${!BLOCKS[@]}"; do
    IFS='|' read -r f s e tls names <<<"${BLOCKS[$i]}"
    printf '  [%d] %s  (%s, lines %s-%s%s)\n' \
        "$((i + 1))" "$names" "$f" "$s" "$e" "$([[ "$tls" == 1 ]] && echo ', TLS')"
done

DEFAULT_CHOICE=1
for i in "${!BLOCKS[@]}"; do
    IFS='|' read -r _ _ _ tls _ <<<"${BLOCKS[$i]}"
    if [[ "$tls" == 1 ]]; then DEFAULT_CHOICE=$((i + 1)); break; fi
done

CHOICE="$(prompt 'Mount the app under which server block (number)' "$DEFAULT_CHOICE")"
[[ "$CHOICE" =~ ^[0-9]+$ ]] && (( CHOICE >= 1 && CHOICE <= ${#BLOCKS[@]} )) \
    || die "Invalid selection: $CHOICE"

IFS='|' read -r VHOST_FILE VHOST_START VHOST_END VHOST_TLS VHOST_NAMES \
    <<<"${BLOCKS[$((CHOICE - 1))]}"
PUBLIC_HOST="$(awk '{print $1}' <<<"$VHOST_NAMES")"
[[ "$VHOST_TLS" == 1 ]] || warn "Selected block has no TLS; sessions would travel in cleartext."

# --- Application setup -----------------------------------------------------

info "Installing Python dependencies"
[[ -x "$VENV_DIR/bin/python" ]] || python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
"$VENV_DIR/bin/python" -m pip install --quiet -r "$REPO_DIR/requirements.txt"

info "Running the test suite"
"$VENV_DIR/bin/python" -m pytest -q "$REPO_DIR/tests" \
    || die "Tests failed. Nothing has been installed."

mkdir -p "$INSTANCE_DIR"

# Earlier installs kept settings under instance/. Adopt them so an upgrade
# does not silently fall back to prompting for credentials again.
if [[ ! -f "$ENVIRONMENT_FILE" && -f "$LEGACY_ENVIRONMENT_FILE" ]]; then
    info "Moving $LEGACY_ENVIRONMENT_FILE to $ENVIRONMENT_FILE"
    mv "$LEGACY_ENVIRONMENT_FILE" "$ENVIRONMENT_FILE"
fi

if [[ -f "$ENVIRONMENT_FILE" ]]; then
    info "Keeping existing $ENVIRONMENT_FILE"
    SECRET_KEY="$(grep -E '^SECRET_KEY=' "$ENVIRONMENT_FILE" | cut -d= -f2- || true)"
    SUPABASE_URL="$(grep -E '^SUPABASE_URL=' "$ENVIRONMENT_FILE" | cut -d= -f2- || true)"
    SUPABASE_ANON_KEY="$(grep -E '^SUPABASE_ANON_KEY=' "$ENVIRONMENT_FILE" | cut -d= -f2- || true)"
    LEGACY_OWNER_EMAIL="$(grep -E '^LEGACY_OWNER_EMAIL=' "$ENVIRONMENT_FILE" | cut -d= -f2- || true)"
else
    SECRET_KEY=""
    SUPABASE_URL="$(prompt 'Supabase project URL')"
    SUPABASE_ANON_KEY="$(prompt 'Supabase anon public key')"
    LEGACY_OWNER_EMAIL="$(prompt_optional 'Email that claims pre-multi-user data')"
fi

# Also covers a hand-written file that never had one.
if [[ -z "$SECRET_KEY" ]]; then
    SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
    info "Generated a new SECRET_KEY."
fi

[[ -n "$SUPABASE_ANON_KEY" ]] \
    || warn "SUPABASE_ANON_KEY is empty. Google sign-in will fail until it is set."

# APPLICATION_ROOT, FLASK_INSTANCE_PATH and SESSION_COOKIE_SECURE are always
# rewritten from what this run actually configured. A file copied from
# .env.example otherwise keeps pointing the database somewhere that does not
# exist on this host.
cat >"$ENVIRONMENT_FILE" <<EOF
# Managed by deploy/setup.sh. Read by systemd via EnvironmentFile.
SECRET_KEY=$SECRET_KEY
SUPABASE_URL=$SUPABASE_URL
SUPABASE_ANON_KEY=$SUPABASE_ANON_KEY
LEGACY_OWNER_EMAIL=$LEGACY_OWNER_EMAIL
APPLICATION_ROOT=$URL_PREFIX
FLASK_INSTANCE_PATH=$INSTANCE_DIR
SESSION_COOKIE_SECURE=$([[ "$VHOST_TLS" == 1 ]] && echo 1 || echo 0)
EOF
chmod 600 "$ENVIRONMENT_FILE"
chown -R "$SERVICE_USER" "$INSTANCE_DIR" "$VENV_DIR"

# --- systemd ---------------------------------------------------------------

info "Installing $SERVICE_PATH"
backup_file "$SERVICE_PATH"
cat >"$SERVICE_PATH" <<EOF
[Unit]
Description=HomeRepairManager
After=network.target

[Service]
User=$SERVICE_USER
WorkingDirectory=$REPO_DIR
EnvironmentFile=$ENVIRONMENT_FILE
ExecStart=$VENV_DIR/bin/gunicorn --workers $GUNICORN_WORKERS --bind 127.0.0.1:$APP_PORT app:app
Restart=always
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ReadWritePaths=$INSTANCE_DIR

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
systemctl restart "$SERVICE_NAME"
sleep 2
if ! systemctl is-active --quiet "$SERVICE_NAME"; then
    # Running out of a home directory is the usual trigger for this.
    if [[ "$(getenforce 2>/dev/null || true)" == Enforcing ]]; then
        warn "SELinux is enforcing and the checkout is at $REPO_DIR."
        warn "Home directories carry a label systemd services may not execute."
        warn "Check with: ausearch -m avc -ts recent"
    fi
    die "Service failed to start. Check: journalctl -u $SERVICE_NAME -n 50"
fi
info "Service is running and enabled at boot."

# --- nginx -----------------------------------------------------------------

info "Writing $SNIPPET_PATH"
mkdir -p "$NGINX_ROOT/snippets"
backup_file "$SNIPPET_PATH"
cat >"$SNIPPET_PATH" <<EOF
# Managed by deploy/setup.sh for $APP_NAME. Regenerated on each run.
location = $URL_PREFIX {
    return 301 $URL_PREFIX/;
}

location $URL_PREFIX/ {
    proxy_pass http://127.0.0.1:$APP_PORT$URL_PREFIX/;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
}
EOF

INCLUDE_LINE="    include $SNIPPET_PATH;"

# A previous run may have mounted the app under a different vhost.
nginx_config_files | while read -r other; do
    [[ "$other" == "$VHOST_FILE" ]] && continue
    grep -qF "include $SNIPPET_PATH;" "$other" 2>/dev/null \
        && warn "$other also includes this snippet. Remove it if the app moved."
done || true

if grep -qF "include $SNIPPET_PATH;" "$VHOST_FILE"; then
    info "Include already present in $VHOST_FILE"
else
    info "Adding the include to $VHOST_FILE"
    backup_file "$VHOST_FILE"
    # Insert just inside the chosen block, after its opening brace.
    sed -i "${VHOST_START}a\\${INCLUDE_LINE}" "$VHOST_FILE"
fi

if nginx -t 2>/dev/null; then
    systemctl reload nginx
    info "nginx configuration valid and reloaded."
else
    warn "nginx rejected the new configuration. Rolling back."
    nginx -t || true
    [[ -e "$VHOST_FILE$BACKUP_SUFFIX" ]] && mv "$VHOST_FILE$BACKUP_SUFFIX" "$VHOST_FILE"
    die "Restored $VHOST_FILE. The app is running on port $APP_PORT but is not proxied."
fi

# --- Report ----------------------------------------------------------------

APP_URL="https://$PUBLIC_HOST$URL_PREFIX/"
[[ "$VHOST_TLS" == 1 ]] || APP_URL="http://$PUBLIC_HOST$URL_PREFIX/"

if command -v curl >/dev/null 2>&1; then
    CODE="$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$APP_PORT$URL_PREFIX/" || true)"
    info "Local health check returned HTTP $CODE (302 to /login is expected)."
fi

cat <<EOF

Done.

  App URL      $APP_URL
  Port         127.0.0.1:$APP_PORT
  Service      $SERVICE_NAME (enabled at boot)
  Checkout     $REPO_DIR
  Environment  $ENVIRONMENT_FILE
  nginx        $SNIPPET_PATH, included from $VHOST_FILE

Add this redirect URL to the Supabase Auth allowlist. The trailing wildcard
matters, because the app appends a ?next= parameter:

  ${APP_URL%/}/auth/callback**

To update later:

  cd $REPO_DIR && git pull && sudo ./deploy/setup.sh

Logs:

  journalctl -u $SERVICE_NAME -f
EOF
