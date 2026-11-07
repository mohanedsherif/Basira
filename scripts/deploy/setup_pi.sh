#!/usr/bin/env bash
# Run ON the Raspberry Pi, from the deployed app directory. Safe to run again.
#
#   bash scripts/deploy/setup_pi.sh              # packages, venv, Python dependencies, audio cache
#   bash scripts/deploy/setup_pi.sh --service    # also install and enable the systemd service
#
# Layout (nothing outside ~/basira is changed except apt packages and the service file):
#   ~/basira/app      code, replaced on every deploy
#   ~/basira/models   model files
#   ~/basira/data     faces, SOS database, audio cache: never touched by a deploy
#   ~/basira/venv     native aarch64 Python environment
#   ~/basira/.env     secrets and per-device settings (mode 600)
set -euo pipefail

BASE="$HOME/basira"
APP="$BASE/app"
VENV="$BASE/venv"
INSTALL_SERVICE=false
[ "${1:-}" = "--service" ] && INSTALL_SERVICE=true

say()  { printf '\n== %s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ -f "$APP/requirements-pi.txt" ] || fail "run scripts/deploy/deploy_pi.sh first: $APP/requirements-pi.txt is missing"

say "Checking the device"
ARCH=$(uname -m)
[ "$ARCH" = "aarch64" ] || fail "need 64-bit Raspberry Pi OS (uname -m says $ARCH)"
MODEL=$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)
echo "Device: $MODEL"
case "$MODEL" in *"Raspberry Pi"*) ;; *) echo "WARNING: this does not report as a Raspberry Pi" ;; esac
. /etc/os-release
echo "OS: $PRETTY_NAME   Python: $(python3 --version)"
FREE_GB=$(df -BG --output=avail "$HOME" | tail -1 | tr -dc '0-9')
[ "$FREE_GB" -ge 4 ] || fail "only ${FREE_GB} GB free; need at least 4 GB"

say "Installing system packages"
sudo apt-get update -qq
# Picamera2 is packaged for apt only: it must match the system libcamera.
sudo apt-get install -y --no-install-recommends \
    python3-venv python3-dev python3-picamera2 python3-libcamera python3-gpiozero python3-lgpio \
    libgl1 libglib2.0-0 libsdl2-mixer-2.0-0 espeak-ng alsa-utils sqlite3 rsync

say "Creating the Python environment"
# --system-site-packages exposes the apt Picamera2, libcamera and gpiozero to the venv.
if [ ! -x "$VENV/bin/python" ]; then
    python3 -m venv --system-site-packages "$VENV"
fi
# Slow or dropping Wi-Fi: wait longer and resume large wheels (torch, OpenCV) instead of failing.
# Downloads that finished stay in pip's cache, so rerunning this script continues.
export PIP_TIMEOUT=60 PIP_RETRIES=10 PIP_RESUME_RETRIES=20
"$VENV/bin/python" -m pip install --quiet --upgrade pip

# Picamera2's compiled parts are built against the system NumPy; a different pip NumPy in
# the venv breaks them with "numpy.dtype size changed". Pin the venv to the system version.
SYSTEM_NUMPY=$(/usr/bin/python3 -c 'import numpy; print(numpy.__version__)' 2>/dev/null || true)
CONSTRAINTS="$BASE/constraints.txt"
: >"$CONSTRAINTS"
[ -n "$SYSTEM_NUMPY" ] && echo "numpy==$SYSTEM_NUMPY" >>"$CONSTRAINTS"
# OpenCV 4.12 and newer need NumPy 2, which Bookworm does not have.
case "$SYSTEM_NUMPY" in 1.*) echo "opencv-python<4.12" >>"$CONSTRAINTS" ;; esac
echo "Constraints: $(tr '\n' ' ' <"$CONSTRAINTS")"
LOCK="$APP/deployment/requirements-pi-${VERSION_CODENAME:-none}.lock"
if [ -f "$LOCK" ]; then
    echo "Using $LOCK"
    "$VENV/bin/python" -m pip install --extra-index-url https://download.pytorch.org/whl/cpu \
        --constraint "$CONSTRAINTS" -r "$LOCK"
else
    echo "No lock file for ${VERSION_CODENAME:-this OS}; resolving requirements-pi.txt"
    "$VENV/bin/python" -m pip install --constraint "$CONSTRAINTS" -r "$APP/requirements-pi.txt"
fi

"$VENV/bin/python" -m pip install --no-deps "easyocr==1.7.2"

say "Preparing data directories"
mkdir -p "$BASE/data" "$BASE/models" "$BASE/backups"
chmod 700 "$BASE/data"
if [ ! -f "$BASE/.env" ]; then
    install -m 600 "$APP/.env.example" "$BASE/.env"
    TOKEN=$("$VENV/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))')
    sed -i "s|^BASIRA_API_TOKEN=.*|BASIRA_API_TOKEN=$TOKEN|" "$BASE/.env"
    echo "Created $BASE/.env with a new API token. Telegram stays off until you edit it."
fi
chmod 600 "$BASE/.env"

say "Checking group membership"
for group in video audio gpio render; do
    if getent group "$group" >/dev/null && ! id -nG "$USER" | tr ' ' '\n' | grep -qx "$group"; then
        sudo usermod -aG "$group" "$USER"
        echo "Added $USER to $group (takes effect at next login)"
    fi
done

say "Synthesising the fixed voice phrases"
BASIRA_PROFILE=pi BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" BASIRA_ENV_FILE="$BASE/.env" \
    PYTHONPATH="$APP/src" "$VENV/bin/python" -m basira.speech.voice --prewarm \
    || echo "WARNING: prewarm failed; phrases will be synthesised on first use"

if $INSTALL_SERVICE; then
    say "Installing the systemd service"
    sudo loginctl enable-linger "$USER"     # audio session without anyone logged in
    sed -e "s|__USER__|$USER|g" -e "s|__UID__|$(id -u)|g" -e "s|__HOME__|$HOME|g" \
        "$APP/deployment/basira.service" \
        | sudo tee /etc/systemd/system/basira.service >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl enable basira.service
    echo "Enabled. Start it with: sudo systemctl start basira"
fi

say "Done. Next: bash scripts/deploy/verify_pi.sh"
