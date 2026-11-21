#!/usr/bin/env bash
# Run on the development machine (Git Bash, WSL or Linux). Copies a verified release to the Pi.
# Needs SSH key login (BatchMode). With password-only SSH from Windows use the archive route:
# build_release.py --archive, scp, install_release.sh on the Pi (BASIRA_PI_DEPLOYMENT_HANDOFF.md).
#
#   bash scripts/deploy/deploy_pi.sh <user>@<host>                 # back up, transfer, verify checksums
#   bash scripts/deploy/deploy_pi.sh <user>@<host> --edition full  # basira-full models (default: core)
#   bash scripts/deploy/deploy_pi.sh <user>@<host> --dry-run       # check access and show what would change
#   bash scripts/deploy/deploy_pi.sh <user>@<host> --migrate-data  # also copy approved data, see below
#   bash scripts/deploy/deploy_pi.sh <user>@<host> --with-eval-data  # COCO evaluation images for the
#                                                             # Windows-vs-Pi accuracy comparison
#
# What it never does: overwrite ~/basira/data or ~/basira/.env, or delete anything on the Pi
# that it has not backed up first. Use an SSH key; this script never asks for or stores a password.
#
# --migrate-data copies .runtime/basira.sqlite3 (SOS history) and .runtime/faces (biometric
# data: face embeddings) to the Pi, only when the Pi has no data of its own yet. Copy faces
# only with the consent of the people enrolled.
set -euo pipefail

TARGET=${1:-}
[ -n "$TARGET" ] || { sed -n '2,15p' "$0"; exit 2; }
shift
DRY_RUN=false; MIGRATE=false; EVAL_DATA=false; EDITION=core
while [ $# -gt 0 ]; do
    arg=$1
    case "$arg" in
        --dry-run) DRY_RUN=true ;;
        --migrate-data) MIGRATE=true ;;
        --with-eval-data) EVAL_DATA=true ;;
        --edition) EDITION=${2:-}; shift ;;
        --edition=*) EDITION=${arg#--edition=} ;;
        *) echo "Unknown option $arg"; exit 2 ;;
    esac
    shift
done
case "$EDITION" in core|full) ;; *) echo "--edition must be core or full (got '$EDITION')"; exit 2 ;; esac

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
RELEASE="$ROOT/dist/release"
SSH_OPTS=${SSH_OPTS:--o ConnectTimeout=10 -o BatchMode=yes}
PYTHON=${PYTHON:-}
if [ -z "$PYTHON" ]; then
    for candidate in "$ROOT/.venv/Scripts/python.exe" "$ROOT/.venv/bin/python" python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then PYTHON=$candidate; break; fi
    done
fi

say()    { printf '\n== %s\n' "$*"; }
remote() { # shellcheck disable=SC2086
    ssh $SSH_OPTS "$TARGET" "$@"; }

say "Checking access to $TARGET"
remote true || { echo "Cannot log in with an SSH key. Run: ssh-copy-id $TARGET"; exit 1; }
remote 'set -e
    echo "Device : $(tr -d "\0" </proc/device-tree/model 2>/dev/null || echo unknown)"
    echo "OS     : $(. /etc/os-release; echo "$PRETTY_NAME")  $(uname -m)"
    echo "Python : $(python3 --version)"
    echo "Disk   : $(df -h --output=avail "$HOME" | tail -1 | tr -d " ") free"
    echo "RAM    : $(free -h | awk "/Mem:/{print \$2}")"
    [ "$(uname -m)" = aarch64 ] || { echo "Need 64-bit Raspberry Pi OS"; exit 1; }'

say "Building the release"
"$PYTHON" "$ROOT/scripts/deploy/build_release.py" --edition "$EDITION" --out "$RELEASE"

if $DRY_RUN; then
    say "Dry run: nothing was changed. Release contents:"
    wc -l "$RELEASE/app/MANIFEST.sha256" "$RELEASE/models/MANIFEST.sha256"
    remote '[ -d ~/basira/app ] && echo "Existing app would be backed up" || echo "First install"
            [ -d ~/basira/data ] && du -sh ~/basira/data || echo "No data directory yet"'
    exit 0
fi

say "Backing up the existing installation"
BACKUP=$(remote 'set -e
    mkdir -p ~/basira/backups
    if [ -d ~/basira/app ]; then
        STAMP=$(date +%Y%m%d_%H%M%S)
        DEST=~/basira/backups/$STAMP
        mkdir -p "$DEST"
        tar -C ~/basira -czf "$DEST/app.tar.gz" app
        if [ -f ~/basira/data/basira.sqlite3 ]; then
            # The sqlite backup API gives a consistent copy even while the service is writing.
            sqlite3 ~/basira/data/basira.sqlite3 ".backup \"$DEST/basira.sqlite3\""
            [ "$(sqlite3 "$DEST/basira.sqlite3" "PRAGMA integrity_check")" = ok ]
        fi
        [ -d ~/basira/data/faces ] && tar -C ~/basira/data -czf "$DEST/faces.tar.gz" faces
        [ -f ~/basira/.env ] && install -m 600 ~/basira/.env "$DEST/env.backup"
        tar -tzf "$DEST/app.tar.gz" >/dev/null
        echo "$DEST"
    fi')
if [ -n "$BACKUP" ]; then echo "Verified backup: $BACKUP"; else echo "Nothing to back up (first install)"; fi

say "Transferring"
# Start from the live release, so a redeploy only moves what changed. A partial earlier
# transfer stays in incoming/ and is continued.
remote 'mkdir -p ~/basira/models ~/basira/data
    if [ ! -d ~/basira/incoming/app ]; then
        mkdir -p ~/basira/incoming
        if [ -d ~/basira/app ]; then cp -a ~/basira/app ~/basira/incoming/app; else mkdir ~/basira/incoming/app; fi
    fi'
if command -v rsync >/dev/null 2>&1; then
    # --partial resumes interrupted files; only changed files move on later deploys.
    # --checksum: an edit that keeps a file's size and modification second would otherwise be
    # skipped by rsync's size+time check, and the release would then fail verification.
    # shellcheck disable=SC2086
    rsync -az --checksum --partial --delete --info=stats1 -e "ssh $SSH_OPTS" "$RELEASE/app/" "$TARGET:basira/incoming/app/"
    # shellcheck disable=SC2086
    rsync -az --checksum --partial --info=stats1 -e "ssh $SSH_OPTS" "$RELEASE/models/" "$TARGET:basira/models/"
else
    # No rsync (plain Git Bash): send only the files whose checksum differs, so a rerun after
    # a dropped connection continues where it stopped.
    send_changed() {   # send_changed <local dir> <remote dir>
        local dir=$1 dest=$2 list
        list=$(mktemp)
        remote "cd $dest 2>/dev/null && find . -type f ! -name MANIFEST.sha256 -print0 | xargs -0 -r sha256sum" \
            | sed 's|  \./|  |' | sort >"$list.remote" || true
        sort "$dir/MANIFEST.sha256" | comm -23 - "$list.remote" | cut -c67- >"$list"
        echo "$(wc -l <"$list") files to send to $dest"
        if [ -s "$list" ]; then
            tar -C "$dir" -czf - -T "$list" | remote "tar -C $dest -xzf -"
        fi
        tar -C "$dir" -cf - MANIFEST.sha256 | remote "tar -C $dest -xf -"
        rm -f "$list" "$list.remote"
    }
    send_changed "$RELEASE/app" "basira/incoming/app"
    send_changed "$RELEASE/models" "basira/models"
fi

say "Verifying checksums on the Pi"
remote 'set -e
    cd ~/basira/incoming/app
    rm -rf models     # the link to ~/basira/models, inside the staging copy only
    # Anything not in the manifest was deleted locally and must not linger in the release.
    cut -c67- MANIFEST.sha256 | sort >/tmp/basira_expected.$$
    find . -type f ! -name MANIFEST.sha256 | sed "s|^\./||" | sort | comm -13 /tmp/basira_expected.$$ -         | while IFS= read -r stale; do rm -f -- "$stale"; done
    rm -f /tmp/basira_expected.$$
    sha256sum --quiet -c MANIFEST.sha256
    cd ~/basira/models && sha256sum --quiet -c MANIFEST.sha256'
echo "All files match."

say "Activating the release"
# If the service was running, the new release must pass health_gate.sh (active, no restarts,
# /health answering for a while). Otherwise it is set aside as app.failed and the previous
# app is restored and restarted. Exit status 3 from the remote side means "rolled back".
set +e
remote 'set -e
    WAS_ACTIVE=false
    if systemctl is-active --quiet basira 2>/dev/null; then sudo systemctl stop basira; WAS_ACTIVE=true; fi
    rm -rf ~/basira/app.previous
    [ -d ~/basira/app ] && mv ~/basira/app ~/basira/app.previous
    mv ~/basira/incoming/app ~/basira/app
    ln -sfn ~/basira/models ~/basira/app/models
    if [ -f ~/basira/app/scripts/deploy/health_gate.sh ]; then
        install -m 755 ~/basira/app/scripts/deploy/health_gate.sh ~/basira/health-gate.sh
    fi
    if ! $WAS_ACTIVE; then
        echo "The service was not running; it was left stopped."
        exit 0
    fi
    sudo systemctl start basira || true
    if bash ~/basira/health-gate.sh; then exit 0; fi
    echo "The new release is unhealthy: restoring the previous one."
    sudo systemctl stop basira || true
    if [ ! -d ~/basira/app.previous ]; then
        echo "No previous release to restore; the service stays stopped."
        exit 4
    fi
    rm -rf ~/basira/app.failed
    mv ~/basira/app ~/basira/app.failed
    mv ~/basira/app.previous ~/basira/app
    ln -sfn ~/basira/models ~/basira/app/models
    sudo systemctl start basira || true
    if bash ~/basira/health-gate.sh; then
        echo "Previous release restored and healthy. The failed one is in ~/basira/app.failed"
        exit 3
    fi
    sudo systemctl stop basira || true
    echo "The previous release is not healthy either; the service is stopped."
    exit 4'
ACTIVATED=$?
set -e
case $ACTIVATED in
    0) ;;
    3) echo "DEPLOY FAILED: the new release did not pass the health check and was rolled back."; exit 3 ;;
    *) echo "DEPLOY FAILED: the service is not running (status $ACTIVATED). Check: journalctl -u basira"; exit 1 ;;
esac

if $MIGRATE; then
    say "Migrating approved data"
    remote '[ ! -e ~/basira/data/basira.sqlite3 ] && [ ! -e ~/basira/data/faces ]' \
        || { echo "The Pi already has data. Not overwriting it. Merge by hand if you need to."; exit 1; }
    DATA="$ROOT/.runtime"
    PARTS=()
    [ -f "$DATA/basira.sqlite3" ] && PARTS+=(basira.sqlite3)
    [ -d "$DATA/faces" ] && PARTS+=(faces)
    if [ ${#PARTS[@]} -gt 0 ]; then
        tar -C "$DATA" -czf - "${PARTS[@]}" | remote 'umask 077; tar -C ~/basira/data -xzf -'
        remote 'chmod -R go-rwx ~/basira/data; [ ! -f ~/basira/data/basira.sqlite3 ] || sqlite3 ~/basira/data/basira.sqlite3 "PRAGMA integrity_check"'
    fi
fi

if $EVAL_DATA; then
    say "Sending the evaluation images"
    (cd "$ROOT/datasets/coco" && sed 's|^\./||' val_subset.txt >/tmp/basira_eval.$$ \
        && sed -e 's|images/val2017|labels/val2017|' -e 's|\.jpg$|.txt|' /tmp/basira_eval.$$ >>/tmp/basira_eval.$$.labels \
        && cat /tmp/basira_eval.$$.labels >>/tmp/basira_eval.$$ \
        && echo val_subset.txt >>/tmp/basira_eval.$$ \
        && tar -cf - -T /tmp/basira_eval.$$) \
        | remote 'mkdir -p ~/basira/eval/coco && tar -C ~/basira/eval/coco -xf -'
    rm -f /tmp/basira_eval.$$ /tmp/basira_eval.$$.labels
fi

say "Deployed. On the Pi:"
cat <<EOF
    cd ~/basira/app
    bash scripts/deploy/setup_pi.sh --edition $EDITION --service   # first time, or when requirements changed
    bash scripts/deploy/verify_pi.sh
    sudo systemctl start basira
EOF
