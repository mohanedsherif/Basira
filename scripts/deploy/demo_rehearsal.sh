#!/usr/bin/env bash
# Run ON the Raspberry Pi to rehearse the graduation demonstration's start-up and recovery.
# Writes a report to ~/basira/data/validation/rehearsal-<time>.txt (send that file back).
#
#   bash ~/basira/app/scripts/deploy/demo_rehearsal.sh            # checks + crash and hang recovery
#   bash ~/basira/app/scripts/deploy/demo_rehearsal.sh --checks   # checks only, changes nothing
#   sudo reboot   # then, without logging in on a screen, over SSH:
#   bash ~/basira/app/scripts/deploy/demo_rehearsal.sh --after-reboot
#
# The recovery tests interrupt the glasses for up to ~2 minutes each: obstacle warnings stop
# meanwhile. Nothing here sends an SOS, reads text (no OpenAI cost) or changes a setting.
set -uo pipefail

MODE=full
case "${1:-}" in
    --checks) MODE=checks ;;
    --after-reboot) MODE=reboot ;;
    "") ;;
    *) sed -n '2,12p' "$0"; exit 2 ;;
esac

BASE="$HOME/basira"
SERVICE=basira.service
PORT=$(sed -n 's/^BASIRA_API_PORT=\([0-9]\{1,5\}\)[[:space:]]*$/\1/p' "$BASE/.env" 2>/dev/null | tail -n 1 || true)
PORT=${PORT:-8765}
OUT_DIR="$BASE/data/validation"
mkdir -p "$OUT_DIR"
REPORT="$OUT_DIR/rehearsal-$(date +%Y%m%d-%H%M%S).txt"
PASS=0
FAIL=0
exec > >(tee "$REPORT") 2>&1

ok()   { echo "PASS  $*"; PASS=$((PASS + 1)); }
bad()  { echo "FAIL  $*"; FAIL=$((FAIL + 1)); }
info() { echo "      $*"; }
check() { local name=$1; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
health() { curl -fsS --max-time 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; }
main_pid() { systemctl show -p MainPID --value "$SERVICE" 2>/dev/null; }
restarts() { systemctl show -p NRestarts --value "$SERVICE" 2>/dev/null || echo 0; }

# Wait until the service is active and /health answers, up to $1 seconds. Prints the seconds taken.
wait_healthy() {
    local limit=$1 start now
    start=$(date +%s)
    while :; do
        now=$(date +%s)
        if systemctl is-active --quiet "$SERVICE" && health; then echo $((now - start)); return 0; fi
        [ $((now - start)) -ge "$limit" ] && return 1
        sleep 1
    done
}

echo "BASIRA demonstration rehearsal ($MODE) on $(hostname) at $(date -Is)"
echo "Release: $(sed -n 's/^source_revision=//p' "$BASE/app/RELEASE" 2>/dev/null || echo unknown)"
echo "Uptime: $(uptime -p)   Addresses: $(hostname -I 2>/dev/null)"
echo

echo "== Start at boot"
check "basira.service is enabled at boot" systemctl is-enabled --quiet "$SERVICE"
check "basira-health.timer is enabled at boot" systemctl is-enabled --quiet basira-health.timer
check "basira-health.timer is active" systemctl is-active --quiet basira-health.timer
check "the health probe is root-owned" test "$(stat -c %U /usr/local/lib/basira/health_probe.sh 2>/dev/null)" = root
check "user lingering is on (audio without a login)" test -f "/var/lib/systemd/linger/$USER"
grep -q '^Restart=always' /etc/systemd/system/basira.service && ok "installed unit restarts always" \
    || bad "installed unit is older: run setup_pi.sh --edition full --service-only"

echo
echo "== Running now"
check "basira.service is active" systemctl is-active --quiet "$SERVICE"
check "API answers /health" health
CH=00112233445566778899aabbccddeeff
if curl -fsS --max-time 3 "http://127.0.0.1:$PORT/health?challenge=$CH" 2>/dev/null | grep -q '"service": "basira"'; then
    ok "API answers the app's discovery challenge"
else
    bad "API does not answer the discovery challenge (older release?)"
fi
info "Last health probe: $(systemctl show -p LastTriggerUSec --value basira-health.timer 2>/dev/null)"
info "Restarts so far: $(restarts)"

echo
echo "== Features (unvalidated ones must be off)"
EDITION=$(cat "$BASE/edition" 2>/dev/null || echo core)
FLAGS=$(BASIRA_PROFILE="basira-$EDITION" BASIRA_RUNTIME_DIR="$BASE/data" BASIRA_MODELS_DIR="$BASE/models" \
    BASIRA_ENV_FILE="$BASE/.env" PYTHONPATH="$BASE/app/src" "$BASE/venv/bin/python" - <<'PY' 2>/dev/null
from basira.config import Config as C
for name in ("FACE_RECOGNITION", "DEPTH_ESTIMATION", "DEPTH_METRIC_FUSION", "CLOTHING_COLOR_ENABLED",
             "COLOR_DETECTION", "CURRENCY_DETECTION", "EMOTION_DETECTION", "SCENE_VLM_ENABLED"):
    print(f"{name}={bool(getattr(C, name, False))}")
print(f"DISTANCE_MODE={getattr(C, 'DISTANCE_MODE', 'off')}")
print(f"SOS_DRY_RUN={bool(getattr(C, 'SOS_DRY_RUN', True))}")
print(f"OCR_PROVIDER={C.OCR_PROVIDER}")
print(f"API_HOST={C.API_HOST}")
PY
)
if [ -z "$FLAGS" ]; then
    bad "could not read the configuration"
else
    for flag in FACE_RECOGNITION DEPTH_ESTIMATION DEPTH_METRIC_FUSION CLOTHING_COLOR_ENABLED COLOR_DETECTION \
                CURRENCY_DETECTION EMOTION_DETECTION SCENE_VLM_ENABLED; do
        echo "$FLAGS" | grep -qx "$flag=False" && ok "$flag off" || bad "$flag is ON (unvalidated)"
    done
    echo "$FLAGS" | grep -qx "DISTANCE_MODE=off" && ok "spoken distance off" || bad "spoken distance is on (unvalidated)"
    echo "$FLAGS" | grep -qx "SOS_DRY_RUN=True" && ok "SOS in dry run (nothing is sent)" || bad "SOS sends for real"
    echo "$FLAGS" | grep -qx "OCR_PROVIDER=mobile_cloud" && ok "reading goes through the phone (mobile_cloud)" \
        || bad "BASIRA_OCR_PROVIDER is not mobile_cloud in ~/basira/.env"
    echo "$FLAGS" | grep -qx "API_HOST=lan" && ok "API reachable from the phone (lan)" || bad "API_HOST is not lan"
fi

if [ "$MODE" = reboot ]; then
    echo
    echo "== After a reboot"
    BOOT=$(systemctl show -p ActiveEnterTimestampMonotonic --value "$SERVICE")
    info "basira.service became active $((BOOT / 1000000)) s after boot"
    [ "$BOOT" -gt 0 ] && [ $((BOOT / 1000000)) -lt 240 ] && ok "started on its own within 4 min of boot" \
        || bad "did not start within 4 min of boot"
    journalctl -u "$SERVICE" -b --no-pager 2>/dev/null | grep -q "Camera active" \
        && ok "camera delivered frames this boot" || bad "no 'Camera active' in this boot's log"
fi

if [ "$MODE" = full ]; then
    echo
    echo "== Recovery 1: the process is killed (crash)"
    BEFORE=$(restarts)
    PID=$(main_pid)
    if [ "${PID:-0}" -gt 0 ]; then
        sudo kill -9 "$PID"
        if T=$(wait_healthy 120); then ok "back and answering ${T} s after a crash"; else bad "not back within 120 s after a crash"; fi
        [ "$(restarts)" -gt "$BEFORE" ] && ok "systemd counted the restart" || bad "no restart recorded"
    else
        bad "no running process to test"
    fi

    echo
    echo "== Recovery 2: the process hangs (frozen, watchdog)"
    sleep 25          # let the new process finish loading before freezing it
    PID=$(main_pid)
    if [ "${PID:-0}" -gt 0 ]; then
        sudo kill -STOP "$PID"
        info "froze PID $PID; the 30 s watchdog should kill and restart it"
        sleep 5
        if T=$(wait_healthy 180); then
            NEW=$(main_pid)
            [ "$NEW" != "$PID" ] && ok "watchdog replaced the frozen process (back ${T} s later)" \
                || bad "same PID answering: the hang was not detected"
        else
            bad "not back within 180 s after a hang"
            sudo kill -CONT "$PID" 2>/dev/null || true
        fi
    else
        bad "no running process to test"
    fi
    echo
    info "Watchdog and probe log lines:"
    journalctl -u "$SERVICE" -u basira-health --since "-6 min" --no-pager 2>/dev/null \
        | grep -iE "watchdog|restart|health|Started|Stopped|failed" | tail -n 15 | sed 's/^/      /'
fi

echo
echo "Result: $PASS passed, $FAIL failed. Report: $REPORT"
[ "$FAIL" -eq 0 ]
