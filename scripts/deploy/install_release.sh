#!/usr/bin/env bash
# Run ON the Raspberry Pi. Puts a release archive built by build_release.py --archive in place,
# without SSH keys, rsync or a second login: copy the archive with scp, extract it anywhere, and
# run this script from the extracted folder.
#
#   bash <release>/app/scripts/deploy/install_release.sh --check     # preflight only (default)
#   bash <release>/app/scripts/deploy/install_release.sh --install   # back up, then activate
#   bash ~/basira/release-tool.sh --rollback [<backup stamp>]          # put the previous app back
#   bash ~/basira/release-tool.sh --list-backups
#   bash ~/basira/release-tool.sh --start            # start the service; roll back if unhealthy
#
# It never deletes anything. Whatever it replaces is MOVED into ~/basira/backups/<stamp>/ first:
# the old app folder, every model file whose content changes, the edition marker, and a copy of
# .env (mode 600). ~/basira/data (faces, SOS database, caches) and ~/basira/venv are not touched.
# It does not install packages or run setup_pi.sh; it prints those steps. Only --start starts the
# service: if health_gate.sh then finds it unhealthy, it stops it, rolls back to the newest backup,
# starts that and checks again.
set -euo pipefail

BASE="$HOME/basira"
MODE=check
ROLLBACK_STAMP=""
while [ $# -gt 0 ]; do
    case "$1" in
        --check) MODE=check ;;
        --install) MODE=install ;;
        --rollback) MODE=rollback; ROLLBACK_STAMP=${2:-}; [ -n "$ROLLBACK_STAMP" ] && shift ;;
        --list-backups) MODE=list ;;
        --start) MODE=start ;;
        *) echo "Unknown option $1"; sed -n '2,17p' "$0"; exit 2 ;;
    esac
    shift
done

say()  { printf '\n== %s\n' "$*"; }
fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
ok()   { printf 'OK    %s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; }

service_active() { systemctl is-active --quiet basira.service 2>/dev/null; }

list_backups() {
    if [ ! -d "$BASE/backups" ]; then echo "No backups in $BASE/backups"; return; fi
    for dir in "$BASE"/backups/*/; do
        [ -d "$dir" ] || continue
        stamp=$(basename "$dir")
        rev=$(sed -n 's/^source_revision=//p' "$dir/app/RELEASE" 2>/dev/null || true)
        printf '%s  app:%s  models:%s  %s\n' "$stamp" \
            "$([ -d "$dir/app" ] && echo yes || echo no)" \
            "$([ -d "$dir/models" ] && echo yes || echo no)" "${rev:+release $rev}"
    done
}

newest_backup_with_app() {
    local dir stamp=""
    for dir in "$BASE"/backups/*/; do
        [ -d "$dir/app" ] && stamp=$(basename "$dir")
    done
    echo "$stamp"
}

# ── rollback ─────────────────────────────────────────────────────────────────
if [ "$MODE" = list ]; then list_backups; exit 0; fi

# ── start with a health gate ─────────────────────────────────────────────────
if [ "$MODE" = start ]; then
    GATE="$BASE/health-gate.sh"           # copied at install, so it survives a rollback
    [ -f "$GATE" ] || GATE="$BASE/app/scripts/deploy/health_gate.sh"
    [ -f "$GATE" ] || fail "no health_gate.sh in $BASE: install a release first"
    systemctl cat basira.service >/dev/null 2>&1         || fail "basira.service is not installed: run setup_pi.sh --service first"
    service_active && fail "basira.service is already running; stop it first (sudo systemctl stop basira)"
    say "Starting basira.service ($(sed -n 's/^source_revision=//p' "$BASE/app/RELEASE" 2>/dev/null))"
    sudo systemctl start basira.service || true
    if bash "$GATE"; then
        printf '%s start healthy
' "$(date -Is)" >>"$BASE/install-history.log"
        ok "the service is healthy"
        exit 0
    fi
    warn "the new release is unhealthy: stopping the service"
    sudo systemctl stop basira.service || true
    printf '%s start UNHEALTHY
' "$(date -Is)" >>"$BASE/install-history.log"
    LAST=$(newest_backup_with_app)
    if [ -z "$LAST" ]; then
        echo "First installation: there is no earlier release to roll back to. The service stays stopped."
        echo "Find the cause with: journalctl -u basira -n 100 --no-pager"
        exit 1
    fi
    say "Rolling back to $LAST and starting it"
    bash "$0" --rollback "$LAST" || fail "rollback failed; the service stays stopped"
    sudo systemctl start basira.service || true
    if bash "$GATE"; then
        echo "ROLLED BACK: the release from $LAST is running and healthy. The failed release is in"
        echo "the newest *-before-rollback backup; find its cause with: journalctl -u basira -n 100 --no-pager"
    else
        sudo systemctl stop basira.service || true
        echo "The release from $LAST is not healthy either: the service is stopped."
    fi
    exit 1
fi

if [ "$MODE" = rollback ]; then
    service_active && fail "stop the service first: sudo systemctl stop basira"
    if [ -z "$ROLLBACK_STAMP" ]; then
        # Newest backup that holds an app folder (stamps sort by time; the glob is sorted).
        ROLLBACK_STAMP=$(newest_backup_with_app)
    fi
    [ -n "$ROLLBACK_STAMP" ] || fail "no backup with an app folder in $BASE/backups.
       A first installation has nothing to roll back to: stop and disable the service instead."
    FROM="$BASE/backups/$ROLLBACK_STAMP"
    [ -d "$FROM/app" ] || fail "$FROM has no app folder"
    NOW="$BASE/backups/$(date +%Y%m%d_%H%M%S)-before-rollback"
    say "Rolling back to the app saved in $FROM"
    mkdir -p "$NOW"
    # The release being rolled back is kept too, so a rollback can itself be undone.
    [ -d "$BASE/app" ] && mv "$BASE/app" "$NOW/app"
    [ -f "$BASE/edition" ] && cp -p "$BASE/edition" "$NOW/edition"
    mv "$FROM/app" "$BASE/app"
    [ -f "$FROM/edition" ] && cp -p "$FROM/edition" "$BASE/edition"
    if [ -d "$FROM/models" ]; then
        # Model files the newer release changed, put back over the newer ones (which are kept).
        (cd "$FROM/models" && find . -type f -print) | while IFS= read -r f; do
            f=${f#./}
            if [ -e "$BASE/models/$f" ]; then
                mkdir -p "$NOW/models/$(dirname "$f")"
                mv "$BASE/models/$f" "$NOW/models/$f"
            fi
            mkdir -p "$BASE/models/$(dirname "$f")"
            cp -p "$FROM/models/$f" "$BASE/models/$f"
        done
    fi
    ln -sfn "$BASE/models" "$BASE/app/models"
    (cd "$BASE/app" && sha256sum --quiet -c MANIFEST.sha256) && ok "restored app matches its manifest" \
        || warn "restored app does not match its manifest; check $BASE/app"
    (cd "$BASE/models" && sha256sum --quiet -c MANIFEST.sha256) && ok "models match the restored manifest" \
        || warn "models do not match the restored manifest; check $BASE/models"
    echo "Rolled back. The release you left is in $NOW."
    echo "If setup_pi.sh --fresh-venv ran for the newer release, the old environment is in"
    echo "$BASE/venv.previous-<date>: swap it back with mv if the restored app needs it."
    echo "Then: bash $BASE/app/scripts/deploy/verify_pi.sh && sudo systemctl start basira"
    printf '%s rollback to %s\n' "$(date -Is)" "$ROLLBACK_STAMP" >>"$BASE/install-history.log"
    exit 0
fi

# ── check / install ──────────────────────────────────────────────────────────
REL=$(cd "$(dirname "$0")/../../.." && pwd)
[ -f "$REL/app/RELEASE" ] && [ -f "$REL/models/MANIFEST.sha256" ] \
    || fail "run this from an extracted release (expected app/RELEASE and models/ next to each other in $REL)"
case "$REL" in "$BASE"|"$BASE"/app*) fail "extract the archive outside $BASE (e.g. ~/basira-staging)";; esac
EDITION=$(sed -n 's/^edition=//p' "$REL/app/RELEASE")
REVISION=$(sed -n 's/^source_revision=//p' "$REL/app/RELEASE")
PROBLEMS=0
problem() { printf 'FAIL  %s\n' "$*"; PROBLEMS=$((PROBLEMS + 1)); }

say "Release $REL"
echo "edition: $EDITION   source revision: $REVISION"
case "$REVISION" in *dirty*|unknown|"") problem "release was not built from a committed revision ($REVISION)";; esac

say "Device"
ARCH=$(uname -m)
[ "$ARCH" = aarch64 ] && ok "64-bit userland ($ARCH)" || problem "need aarch64, got $ARCH"
MODEL=$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)
case "$MODEL" in *"Raspberry Pi"*) ok "$MODEL" ;; *) warn "not a Raspberry Pi: $MODEL" ;; esac
MEM_MB=$(awk '/^MemTotal/{print int($2/1024)}' /proc/meminfo)
[ "$MEM_MB" -ge 3500 ] && ok "RAM ${MEM_MB} MB" || warn "only ${MEM_MB} MB RAM; basira-core was planned for 8 GB"
. "${BASIRA_OS_RELEASE:-/etc/os-release}"
PYVER=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
SUFFIX=""; [ "$EDITION" = core ] && SUFFIX="-core"
LOCK="$REL/app/deployment/requirements-pi-${VERSION_CODENAME:-none}${SUFFIX}.lock"
case "${VERSION_CODENAME:-}:$PYVER" in
    trixie:3.13|bookworm:3.11) ok "$PRETTY_NAME, Python $PYVER" ;;
    *) problem "untested OS/Python pair: ${PRETTY_NAME:-unknown} with Python $PYVER (supported: trixie+3.13, bookworm+3.11)" ;;
esac
[ -f "$LOCK" ] && ok "lock file $(basename "$LOCK")" || problem "no lock file for ${VERSION_CODENAME:-this OS}: $LOCK"
APT_TORCH=$(dpkg-query -W -f='${Package} ${Status}\n' 'python3-torch*' 2>/dev/null | awk '/ installed$/{print $1}' || true)
[ -z "$APT_TORCH" ] && ok "no apt PyTorch packages" \
    || warn "apt PyTorch packages installed: $(echo $APT_TORCH). They are left alone; run setup_pi.sh with --keep-system-torch"

say "Integrity of the extracted release"
(cd "$REL/app" && sha256sum --quiet -c MANIFEST.sha256) && ok "app: $(wc -l <"$REL/app/MANIFEST.sha256") files match" \
    || problem "app files do not match app/MANIFEST.sha256"
(cd "$REL/models" && sha256sum --quiet -c MANIFEST.sha256) && ok "models: $(wc -l <"$REL/models/MANIFEST.sha256") files match" \
    || problem "model files do not match models/MANIFEST.sha256"

say "Disk space"
# Worst case for a first install: app + models copied in, the venv setup_pi.sh builds (about
# 1.3 GB for core, 2.3 GB for full), pip's download cache, apt packages, and 1 GB to spare.
REL_MB=$(du -sm "$REL" | cut -f1)
VENV_MB=1300; [ "$EDITION" = full ] && VENV_MB=2300
NEED_MB=$((REL_MB + VENV_MB + 600 + 400 + 1024))
FREE_MB=$(df -Pm "$HOME" | awk 'NR==2{print $4}')
[ "$FREE_MB" -ge "$NEED_MB" ] && ok "${FREE_MB} MB free, about ${NEED_MB} MB needed" \
    || problem "${FREE_MB} MB free, about ${NEED_MB} MB needed"

say "Existing installation (identified before anything is replaced)"
if [ -d "$BASE" ]; then
    ls -la "$BASE"
    [ -f "$BASE/app/RELEASE" ] && echo "installed release: $(tr '\n' ' ' <"$BASE/app/RELEASE")"
    [ -f "$BASE/edition" ] && echo "installed edition: $(cat "$BASE/edition")"
    [ -f "$BASE/.env" ] && echo ".env present (kept; contents not shown)"
    [ -d "$BASE/data" ] && echo "data: $(du -sh "$BASE/data" | cut -f1) (kept)"
    [ -d "$BASE/venv" ] && echo "venv present (kept; setup_pi.sh decides about it)"
    CHANGED=0
    if [ -d "$BASE/models" ]; then
        while read -r digest file; do
            [ -e "$BASE/models/$file" ] || continue
            [ "$(sha256sum "$BASE/models/$file" | cut -d' ' -f1)" = "$digest" ] || CHANGED=$((CHANGED + 1))
        done <"$REL/models/MANIFEST.sha256"
        echo "model files that would be replaced (old copies go to the backup): $CHANGED"
    fi
else
    echo "No $BASE: first installation, nothing will be replaced."
fi
if service_active; then
    problem "basira.service is running: stop it first (sudo systemctl stop basira)"
fi

if [ "$PROBLEMS" -gt 0 ]; then
    say "$PROBLEMS problem(s): nothing was changed"
    exit 1
fi
if [ "$MODE" = check ]; then
    say "Preflight passed. Nothing was changed. Next: rerun with --install"
    exit 0
fi

# ── install ──────────────────────────────────────────────────────────────────
STAMP=$(date +%Y%m%d_%H%M%S)
BACKUP="$BASE/backups/$STAMP"
mkdir -p "$BASE/models" "$BASE/data" "$BACKUP"
chmod 700 "$BASE/data"

say "Backing up into $BACKUP"
[ -d "$BASE/app" ] && mv "$BASE/app" "$BACKUP/app" && echo "moved the previous app"
[ -f "$BASE/edition" ] && cp -p "$BASE/edition" "$BACKUP/edition"
[ -f "$BASE/.env" ] && install -m 600 "$BASE/.env" "$BACKUP/env.backup" && echo "copied .env (mode 600)"
if [ -f "$BASE/data/basira.sqlite3" ] && command -v sqlite3 >/dev/null; then
    sqlite3 "$BASE/data/basira.sqlite3" ".backup '$BACKUP/basira.sqlite3'"
    [ "$(sqlite3 "$BACKUP/basira.sqlite3" 'PRAGMA integrity_check')" = ok ] && echo "copied the SOS database (integrity ok)"
fi
MOVED=0
while read -r digest file; do
    old="$BASE/models/$file"
    if [ -e "$old" ] && [ "$(sha256sum "$old" | cut -d' ' -f1)" != "$digest" ]; then
        mkdir -p "$BACKUP/models/$(dirname "$file")"
        mv "$old" "$BACKUP/models/$file"
        MOVED=$((MOVED + 1))
    fi
done <"$REL/models/MANIFEST.sha256"
echo "moved $MOVED changed model file(s)"
# The old manifest describes the old model set; rollback needs it back to verify that set.
if [ -f "$BASE/models/MANIFEST.sha256" ] && ! cmp -s "$BASE/models/MANIFEST.sha256" "$REL/models/MANIFEST.sha256"; then
    mkdir -p "$BACKUP/models"
    mv "$BASE/models/MANIFEST.sha256" "$BACKUP/models/MANIFEST.sha256"
fi

say "Activating release $REVISION ($EDITION)"
cp -a "$REL/app" "$BASE/app"
(cd "$REL/models" && find . -type f -print) | while IFS= read -r f; do
    f=${f#./}
    if [ ! -e "$BASE/models/$f" ] || ! cmp -s "$REL/models/$f" "$BASE/models/$f"; then
        mkdir -p "$BASE/models/$(dirname "$f")"
        cp -p "$REL/models/$f" "$BASE/models/$f"
    fi
done
ln -sfn "$BASE/models" "$BASE/app/models"
(cd "$BASE/app" && sha256sum --quiet -c MANIFEST.sha256) || fail "installed app does not match its manifest; roll back with: bash $BASE/release-tool.sh --rollback $STAMP"
(cd "$BASE/models" && sha256sum --quiet -c MANIFEST.sha256) || fail "installed models do not match; roll back with: bash $BASE/release-tool.sh --rollback $STAMP"
ok "installed files match their manifests"
install -m 755 "$BASE/app/scripts/deploy/install_release.sh" "$BASE/release-tool.sh"
[ -f "$BASE/app/scripts/deploy/health_gate.sh" ]     && install -m 755 "$BASE/app/scripts/deploy/health_gate.sh" "$BASE/health-gate.sh"
printf '%s install %s %s backup=%s\n' "$(date -Is)" "$EDITION" "$REVISION" "$STAMP" >>"$BASE/install-history.log"
rmdir "$BACKUP" 2>/dev/null && echo "(nothing needed backing up)" || true

say "Installed. Next steps on the Pi"
cat <<EOF
    cd ~/basira/app
    bash scripts/deploy/setup_pi.sh --edition $EDITION            # packages + venv (no service yet)
    bash scripts/deploy/verify_pi.sh
Once the service is installed (setup_pi.sh --service), start it with a health check that rolls
back automatically if this release does not come up healthy:
    bash ~/basira/release-tool.sh --start
Roll back the files at any time with:
    bash ~/basira/release-tool.sh --rollback
EOF
