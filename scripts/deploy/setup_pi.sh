#!/usr/bin/env bash
# Run ON the Raspberry Pi, from the deployed app directory. Safe to run again.
#
#   bash scripts/deploy/setup_pi.sh                        # basira-core: packages, venv, dependencies
#   bash scripts/deploy/setup_pi.sh --edition full         # basira-full: also OCR and depth runtimes
#   bash scripts/deploy/setup_pi.sh --edition core --service   # also install and enable systemd
#   bash scripts/deploy/setup_pi.sh --edition full --service-only  # only (re)install the boot service
#                                                          # and the health timer, nothing else
#   bash scripts/deploy/setup_pi.sh --fresh-venv           # first run over an older install
#   bash scripts/deploy/setup_pi.sh --keep-system-torch    # Debian python3-torch stays for other software
#
# Editions (see config/profiles/basira-*.env):
#   core  CSI camera, YOLO detection, obstacle alerts, offline voice, API, SOS (dry run)
#   full  core + OCR (EasyOCR), face recognition, depth runtime (off until validated)
#
# Layout (nothing outside ~/basira is changed except apt packages and the service file):
#   ~/basira/app      code, replaced on every deploy
#   ~/basira/models   model files
#   ~/basira/data     faces, SOS database, audio cache: never touched by a deploy
#   ~/basira/venv     native aarch64 Python environment
#   ~/basira/.env     secrets and per-device settings (mode 600)
#   ~/basira/edition  the installed edition (core or full), read by verify_pi.sh
#
# Package policy: only exact pins from deployment/requirements-pi-<os>[-core].lock, wheels only,
# no dependency resolution on the Pi (--no-deps), torch/torchvision as one matched +cpu pair from
# the PyTorch CPU index. Setup stops if the result is not consistent (pip check, check_torch.py).
set -euo pipefail

BASE="$HOME/basira"
USER=${USER:-$(id -un)}     # unset in some non-login shells (containers, some sudo/cron contexts)
APP="$BASE/app"
VENV="$BASE/venv"
INSTALL_SERVICE=false
SERVICE_ONLY=false
EDITION=core
FRESH_VENV=false
KEEP_SYSTEM_TORCH=false
while [ $# -gt 0 ]; do
    case "$1" in
        --service) INSTALL_SERVICE=true ;;
        --service-only) INSTALL_SERVICE=true; SERVICE_ONLY=true ;;
        # Move an existing venv aside (never deleted) and build a clean one. Use it the first
        # time over an older installation, whose leftover packages pip would otherwise keep.
        --fresh-venv) FRESH_VENV=true ;;
        # Leave Debian's python3-torch/python3-torchvision installed (other software uses them)
        # and let the venv's pinned +cpu pair shadow them. check_torch.py then proves the venv
        # pair is the one imported and that torchvision.ops.nms runs.
        --keep-system-torch) KEEP_SYSTEM_TORCH=true ;;
        --edition) EDITION=${2:-}; shift ;;
        --edition=*) EDITION=${1#--edition=} ;;
        *) echo "Unknown option $1"; sed -n '2,9p' "$0"; exit 2 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

install_service() {
    say "Installing the systemd service ($PROFILE)"
    sudo loginctl enable-linger "$USER"     # audio session without anyone logged in
    sed -e "s|__USER__|$USER|g" -e "s|__UID__|$(id -u)|g" -e "s|__HOME__|$HOME|g" \
        -e "s|__PROFILE__|$PROFILE|g" \
        "$APP/deployment/basira.service" \
        | sudo tee /etc/systemd/system/basira.service >/dev/null
    # Health probe: a root-owned copy of the script (the app user must not edit what root runs),
    # run every 30 s by a timer; restarts basira.service when its API stops answering.
    API_PORT=$([ -f "$BASE/.env" ] && sed -n 's/^BASIRA_API_PORT=\([0-9]\{1,5\}\)[[:space:]]*$/\1/p' "$BASE/.env" | tail -n 1 || true)
    sudo install -d -o root -g root -m 755 /usr/local/lib/basira
    sudo install -o root -g root -m 755 "$APP/deployment/health_probe.sh" /usr/local/lib/basira/health_probe.sh
    sed -e "s|__PORT__|${API_PORT:-8765}|g" "$APP/deployment/basira-health.service" \
        | sudo tee /etc/systemd/system/basira-health.service >/dev/null
    sudo install -o root -g root -m 644 "$APP/deployment/basira-health.timer" /etc/systemd/system/basira-health.timer
    sudo systemctl daemon-reload
    sudo systemctl enable basira.service
    sudo systemctl enable --now basira-health.timer
    echo "Enabled at boot: basira.service and basira-health.timer. Start it now with: sudo systemctl start basira"
}

case "$EDITION" in core|full) ;; *) fail "--edition must be core or full (got '$EDITION')" ;; esac
PROFILE="basira-$EDITION"
[ -f "$APP/requirements-pi.txt" ] || fail "run scripts/deploy/deploy_pi.sh first: $APP/requirements-pi.txt is missing"
[ -f "$APP/config/profiles/$PROFILE.env" ] || fail "profile $APP/config/profiles/$PROFILE.env is missing"
if $SERVICE_ONLY; then
    [ -x "$VENV/bin/python" ] && [ -f "$BASE/.env" ] || fail "--service-only needs a completed setup (venv and ~/basira/.env)"
    install_service
    exit 0
fi

say "Checking the device (edition: $EDITION)"
ARCH=$(uname -m)
[ "$ARCH" = "aarch64" ] || fail "need 64-bit Raspberry Pi OS (uname -m says $ARCH)"
MODEL=$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)
echo "Device: $MODEL"
case "$MODEL" in *"Raspberry Pi"*) ;; *) echo "WARNING: this does not report as a Raspberry Pi" ;; esac
# BASIRA_OS_RELEASE: tests point this at a fake file; on the Pi it is always /etc/os-release.
. "${BASIRA_OS_RELEASE:-/etc/os-release}"
echo "OS: $PRETTY_NAME   Python: $(python3 --version)"
FREE_GB=$(df -BG --output=avail "$HOME" | tail -1 | tr -dc '0-9')
[ "$FREE_GB" -ge 4 ] || fail "only ${FREE_GB} GB free; need at least 4 GB"
SUFFIX=""; [ "$EDITION" = core ] && SUFFIX="-core"
LOCK="$APP/deployment/requirements-pi-${VERSION_CODENAME:-none}${SUFFIX}.lock"
# No unpinned fallback: resolving on the device is how torch and torchvision ended up mismatched.
[ -f "$LOCK" ] || fail "no lock file for ${VERSION_CODENAME:-this OS} ($LOCK). Supported: bookworm, trixie.
       Create one on the PC with scripts/deploy/pi_locks.py rather than installing unpinned packages."

say "Checking for system PyTorch packages"
# The venv sees system site-packages (needed for Picamera2). A torch or torchvision from apt
# would sit next to the pip ones and can be picked up if a pip install fails half-way.
CONFLICTS=$(dpkg-query -W -f='${Package} ${Status}\n' 'python3-torch*' 2>/dev/null | awk '/ installed$/{print $1}' || true)
if [ -z "$CONFLICTS" ]; then
    echo "None installed."
elif $KEEP_SYSTEM_TORCH; then
    echo "Keeping $(echo $CONFLICTS) for other software. The venv installs its own pinned torch and"
    echo "torchvision, which come first on the venv's path; check_torch.py verifies that below."
else
    fail "apt packages that could mix with the venv's PyTorch are installed: $(echo $CONFLICTS)
       Either rerun with --keep-system-torch (they stay; the venv's pinned pair shadows them and is
       verified), or remove them yourself if nothing else needs them. This script removes nothing."
fi

say "Installing missing system packages"
# Picamera2 is packaged for apt only: it must match the system libcamera.
APT_PACKAGES="python3-venv python3-dev python3-picamera2 python3-libcamera python3-gpiozero python3-lgpio
    libgl1 libglib2.0-0 libsdl2-mixer-2.0-0 espeak-ng alsa-utils sqlite3 rsync"
installed() {   # Trixie renamed some libraries with a t64 suffix (libglib2.0-0 -> libglib2.0-0t64)
    local p
    for p in "$1" "${1}t64"; do
        dpkg-query -W -f='${db:Status-Abbrev}' "$p" 2>/dev/null | grep -q '^ii' && return 0
    done
    return 1
}
MISSING=""
for pkg in $APT_PACKAGES; do installed "$pkg" || MISSING="$MISSING $pkg"; done
if [ -z "$MISSING" ]; then
    echo "All present; apt is not run."
else
    echo "Missing:$MISSING"
    sudo apt-get update -qq
    # --no-upgrade only protects the packages NAMED here. To satisfy a dependency apt may still
    # upgrade an installed package (libcamera, Picamera2, ...) or remove a conflicting one, and
    # -y would accept that. So simulate first, as this user (no root needed), and stop unless
    # the plan only ADDS packages.
    # shellcheck disable=SC2086
    PLAN=$(LC_ALL=C apt-get -s install --no-install-recommends --no-upgrade $MISSING 2>&1) \
        || fail "the apt simulation failed, so nothing was installed:
$PLAN"
    echo "apt plan (simulation):"
    printf '%s\n' "$PLAN" | grep -E '^(Inst|Remv|Purg) ' | sed 's/^/    /' || true
    REMOVALS=$(printf '%s\n' "$PLAN" | grep -E '^(Remv|Purg) ' || true)
    # "Inst pkg [installed version] (new version ...)": the bracket means it is already installed.
    UPGRADES=$(printf '%s\n' "$PLAN" | grep -E '^Inst [^ ]+ \[' || true)
    [ -z "$REMOVALS" ] || fail "apt would remove installed packages; nothing was installed:
$REMOVALS
       Install the missing packages by hand after checking what depends on these."
    [ -z "$UPGRADES" ] || fail "apt would upgrade (or downgrade) installed packages; nothing was installed:
$UPGRADES
       Working versions of the camera stack must not change underneath Basira. Install by hand
       if the upgrade is intended."
    echo "The plan only adds packages. Installing:$MISSING"
    # --no-remove: if the real run ever differs from the simulation, apt aborts instead of removing.
    # shellcheck disable=SC2086
    sudo apt-get install -y --no-install-recommends --no-upgrade --no-remove $MISSING
fi

say "Creating the Python environment"
# --system-site-packages exposes the apt Picamera2, libcamera and gpiozero to the venv.
if $FRESH_VENV && [ -e "$VENV" ]; then
    OLD="$VENV.previous-$(date +%Y%m%d_%H%M%S)"
    mv "$VENV" "$OLD"
    echo "Moved the existing environment to $OLD (delete it yourself once the new one works)"
fi
if [ ! -x "$VENV/bin/python" ]; then
    python3 -m venv --system-site-packages "$VENV"
fi
# Slow or dropping Wi-Fi: wait longer and resume large wheels (torch, OpenCV) instead of failing.
# Downloads that finished stay in pip's cache, so rerunning this script continues.
export PIP_TIMEOUT=60 PIP_RETRIES=10 PIP_RESUME_RETRIES=20
# Ignore pip configuration files: Raspberry Pi OS's /etc/pip.conf adds piwheels as an extra
# index, and a user pip.conf could add others. Only PyPI and the PyTorch CPU index are used.
export PIP_CONFIG_FILE=/dev/null
"$VENV/bin/python" -m pip install --quiet --upgrade pip

# Picamera2's compiled parts are built against the system NumPy; a different pip NumPy in
# the venv breaks them with "numpy.dtype size changed". Pin the venv to the system version.
# BASIRA_SYSTEM_PYTHON: tests point this at a fake (an absolute path cannot be faked through PATH);
# on the Pi it is always /usr/bin/python3.
SYSTEM_PYTHON=${BASIRA_SYSTEM_PYTHON:-/usr/bin/python3}
SYSTEM_NUMPY=$("$SYSTEM_PYTHON" -c 'import numpy; print(numpy.__version__)' 2>/dev/null || true)
[ -n "$SYSTEM_NUMPY" ] || fail "python3-numpy is not importable by the system Python (Picamera2 needs it)"
echo "Using $LOCK with system NumPy $SYSTEM_NUMPY"
# --no-deps: the lock is complete (checked with pi_locks.py), so pip must not add anything.
# --only-binary: never compile on the Pi; a source build could link against the wrong torch.
"$VENV/bin/python" -m pip install --no-deps --only-binary=:all: \
    --extra-index-url https://download.pytorch.org/whl/cpu \
    -r "$LOCK" "numpy==$SYSTEM_NUMPY"
if [ "$EDITION" = full ]; then
    # EasyOCR wants opencv-python-headless, which would overwrite the main OpenCV.
    "$VENV/bin/python" -m pip install --no-deps --only-binary=:all: "easyocr==1.7.2"
fi

say "Checking the installed packages are consistent"
"$VENV/bin/python" -m pip check >"$BASE/pip-check.txt" 2>&1 || true
# Only problems in packages this script installed count. Known and harmless: EasyOCR's
# opencv-python-headless (opencv-python provides cv2) and ninja (build-time only).
"$VENV/bin/python" - "$LOCK" "$BASE/pip-check.txt" <<'PY' || fail "pip check found inconsistent packages (see $BASE/pip-check.txt)"
import re, sys
lock, report = sys.argv[1], sys.argv[2]
norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()
ours = {norm(l.split("==")[0]) for l in open(lock) if "==" in l and not l.startswith("#")}
ours |= {"easyocr", "numpy"}
ignored = re.compile(r"^easyocr \S+ requires (opencv-python-headless|ninja),")
bad = [l for l in open(report).read().splitlines()
       if l.split() and norm(l.split()[0]) in ours and not ignored.match(l)]
print("\n".join(bad) or "pip check: no problems in Basira's packages")
sys.exit(1 if bad else 0)
PY
# Two OpenCV distributions share the cv2 module and overwrite each other's files. EasyOCR and
# older installs pull opencv-python-headless; Basira's lock has opencv-python only.
EXTRA_CV=$("$VENV/bin/python" -m pip list --format=freeze 2>/dev/null \
    | grep -iE '^opencv-(python-headless|contrib-python|contrib-python-headless)==' || true)
[ -z "$EXTRA_CV" ] || fail "a second OpenCV is installed in $VENV: $(echo $EXTRA_CV)
       Rerun with --fresh-venv to rebuild the environment cleanly."
"$VENV/bin/python" "$APP/scripts/deploy/check_torch.py" --expect-cpu \
    || fail "PyTorch and torchvision are not a working CPU pair (see above). Nothing was started."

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
echo "$EDITION" >"$BASE/edition"

say "Checking group membership"
for group in video audio gpio render; do
    if getent group "$group" >/dev/null && ! id -nG "$USER" | tr ' ' '\n' | grep -qx "$group"; then
        sudo usermod -aG "$group" "$USER"
        echo "Added $USER to $group (takes effect at next login)"
    fi
done

say "Synthesising the fixed voice phrases"
BASIRA_PROFILE=$PROFILE BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" BASIRA_ENV_FILE="$BASE/.env" \
    PYTHONPATH="$APP/src" "$VENV/bin/python" -m basira.speech.voice --prewarm \
    || echo "WARNING: prewarm failed; phrases will be synthesised on first use"

if $INSTALL_SERVICE; then
    install_service
fi

say "Done ($PROFILE). Next: bash scripts/deploy/verify_pi.sh"
