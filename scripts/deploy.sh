#!/usr/bin/env bash
#
# SUPERSEDED by deploy/setup.sh. See INSTALL.md.
#
# This copies the code to /opt/apps and leaves you to wire the nginx snippet
# into a vhost by hand. It also writes settings to instance/environment, which
# the app no longer reads -- .env is the file now -- so a deployment made with
# this script will not pick up its own configuration.
#
# Kept only for reference. Do not use it for a new install.
set -euo pipefail

APP_NAME="homerepair"
DEFAULT_HOST_NAME="app.diller.org"
URL_PREFIX="/homerepair"
DEFAULT_PORT="8010"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

prompt() {
    local label="$1"
    local default_value="$2"
    local value
    read -r -p "$label [$default_value]: " value
    printf '%s' "${value:-$default_value}"
}

confirm() {
    local label="$1"
    local value
    read -r -p "$label [y/N]: " value
    [[ "$value" == "y" || "$value" == "Y" ]]
}

require_command() {
    if ! command -v "$1" >/dev/null 2>&1; then
        echo "Missing required command: $1" >&2
        exit 1
    fi
}

write_file() {
    local path="$1"
    local content="$2"
    if [[ -e "$path" ]]; then
        if confirm "$path already exists. Replace it?"; then
            printf '%s\n' "$content" | sudo tee "$path" >/dev/null
        else
            echo "Skipped $path"
        fi
    else
        printf '%s\n' "$content" | sudo tee "$path" >/dev/null
    fi
}

require_command python3
require_command rsync
require_command sudo

HOST_NAME="$(prompt "Public hostname" "$DEFAULT_HOST_NAME")"
INSTALL_USER="$(prompt "Install as user" "$(id -un)")"
INSTALL_ROOT="$(prompt "Install root directory" "/opt/apps")"
APP_PORT="$(prompt "Gunicorn localhost port" "$DEFAULT_PORT")"
SUPABASE_URL="$(prompt "Supabase project URL" "")"
SUPABASE_ANON_KEY="$(prompt "Supabase anon public key" "")"
LEGACY_OWNER_EMAIL="$(prompt "Email that claims pre-multi-user data (blank to disable)" "")"
APP_DIR="$INSTALL_ROOT/$APP_NAME"
RELEASE_DIR="$APP_DIR/current"
INSTANCE_DIR="$APP_DIR/instance"
VENV_DIR="$APP_DIR/venv"
SERVICE_NAME="$APP_NAME.service"
SERVICE_PATH="/etc/systemd/system/$SERVICE_NAME"
NGINX_PATH="/etc/nginx/snippets/$APP_NAME.conf"

if ! id "$INSTALL_USER" >/dev/null 2>&1; then
    echo "User does not exist: $INSTALL_USER" >&2
    exit 1
fi

if [[ ! -f "$REPO_DIR/app.py" || ! -f "$REPO_DIR/requirements.txt" ]]; then
    echo "Run this script from a git clone of the HomeRepairManager repository." >&2
    exit 1
fi

sudo mkdir -p "$RELEASE_DIR" "$INSTANCE_DIR"
sudo chown -R "$INSTALL_USER":"$INSTALL_USER" "$APP_DIR"

rsync -a --delete \
    --exclude '.git/' \
    --exclude 'venv/' \
    --exclude 'instance/' \
    --exclude '__pycache__/' \
    --exclude '.pytest_cache/' \
    "$REPO_DIR/" "$RELEASE_DIR/"

sudo chown -R "$INSTALL_USER":"$INSTALL_USER" "$APP_DIR"

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    sudo -u "$INSTALL_USER" python3 -m venv "$VENV_DIR"
fi

sudo -u "$INSTALL_USER" "$VENV_DIR/bin/python" -m pip install --upgrade pip
sudo -u "$INSTALL_USER" "$VENV_DIR/bin/python" -m pip install -r "$RELEASE_DIR/requirements.txt"
sudo -u "$INSTALL_USER" "$VENV_DIR/bin/python" -m pytest "$RELEASE_DIR/tests"

SECRET_KEY_FILE="$APP_DIR/secret_key"
if [[ ! -f "$SECRET_KEY_FILE" ]]; then
    sudo -u "$INSTALL_USER" "$VENV_DIR/bin/python" - <<PY > /tmp/${APP_NAME}_secret_key
import secrets
print(secrets.token_hex(32))
PY
    sudo install -o "$INSTALL_USER" -g "$INSTALL_USER" -m 600 /tmp/${APP_NAME}_secret_key "$SECRET_KEY_FILE"
    rm -f /tmp/${APP_NAME}_secret_key
fi

ENVIRONMENT_FILE="$APP_DIR/environment"
ENVIRONMENT_CONTENT="SECRET_KEY=$(sudo cat "$SECRET_KEY_FILE")
SUPABASE_URL=$SUPABASE_URL
SUPABASE_ANON_KEY=$SUPABASE_ANON_KEY
LEGACY_OWNER_EMAIL=$LEGACY_OWNER_EMAIL
SESSION_COOKIE_SECURE=1"
if [[ -f "$ENVIRONMENT_FILE" ]]; then
    if confirm "$ENVIRONMENT_FILE already exists. Replace it with current deployment values?"; then
        printf '%s\n' "$ENVIRONMENT_CONTENT" | sudo tee "$ENVIRONMENT_FILE" >/dev/null
        sudo chown "$INSTALL_USER":"$INSTALL_USER" "$ENVIRONMENT_FILE"
        sudo chmod 600 "$ENVIRONMENT_FILE"
    else
        echo "Skipped $ENVIRONMENT_FILE"
    fi
else
    printf '%s\n' "$ENVIRONMENT_CONTENT" | sudo tee "$ENVIRONMENT_FILE" >/dev/null
    sudo chown "$INSTALL_USER":"$INSTALL_USER" "$ENVIRONMENT_FILE"
    sudo chmod 600 "$ENVIRONMENT_FILE"
fi

SERVICE_CONTENT="[Unit]
Description=HomeRepairManager
After=network.target

[Service]
User=$INSTALL_USER
Group=$INSTALL_USER
WorkingDirectory=$RELEASE_DIR
Environment=APPLICATION_ROOT=$URL_PREFIX
Environment=FLASK_INSTANCE_PATH=$INSTANCE_DIR
EnvironmentFile=-$ENVIRONMENT_FILE
ExecStart=$VENV_DIR/bin/gunicorn --workers 3 --bind 127.0.0.1:$APP_PORT app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target"

NGINX_CONTENT="location = $URL_PREFIX {
    return 301 $URL_PREFIX/;
}

location $URL_PREFIX/ {
    proxy_pass http://127.0.0.1:$APP_PORT$URL_PREFIX/;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_set_header X-Script-Name $URL_PREFIX;
}"

write_file "$SERVICE_PATH" "$SERVICE_CONTENT"
sudo mkdir -p /etc/nginx/snippets
write_file "$NGINX_PATH" "$NGINX_CONTENT"

echo "Deployment files installed."
echo "Allow this callback URL in Supabase Auth (wildcard covers the ?next= value):"
echo "    https://$HOST_NAME$URL_PREFIX/auth/callback**"
echo "Add this inside the server block for https://$HOST_NAME:"
echo "    include $NGINX_PATH;"
echo "Then run:"
echo "    sudo systemctl daemon-reload"
echo "    sudo systemctl enable --now $SERVICE_NAME"
echo "    sudo nginx -t"
echo "    sudo systemctl reload nginx"
