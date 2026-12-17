#!/usr/bin/env bash
# Basira health probe, run as root every 30 s by basira-health.timer. Installed root-owned at
# /usr/local/lib/basira/health_probe.sh, so the unprivileged app user cannot change what root runs.
#
# - basira.service failed (it should not, with StartLimitIntervalSec=0): reset it and start it.
# - active for more than GRACE seconds but GET /health has not answered on FAILS probes in a row:
#   restart it. This catches a hung API that the in-process watchdog cannot see.
# - stopped on purpose (inactive, not failed): left alone, so `systemctl stop basira` still works.
# Every action is written to the journal: journalctl -u basira-health
set -uo pipefail

SERVICE=basira.service
PORT=${BASIRA_API_PORT:-8765}
GRACE=${BASIRA_PROBE_GRACE:-120}
FAILS=${BASIRA_PROBE_FAILS:-3}
STATE_DIR=${BASIRA_PROBE_STATE_DIR:-/run/basira-health}
STATE=$STATE_DIR/failures
mkdir -p "$STATE_DIR"

count() { cat "$STATE" 2>/dev/null || echo 0; }

# A release is being installed or rolled back: it stops and starts the service itself.
if pgrep -f 'install_release\.sh|deploy_pi\.sh' >/dev/null 2>&1; then
    echo 0 >"$STATE"
    exit 0
fi

if systemctl is-failed --quiet "$SERVICE"; then
    echo "basira.service had failed: resetting and starting it"
    systemctl reset-failed "$SERVICE"
    systemctl start --no-block "$SERVICE"
    echo 0 >"$STATE"
    exit 0
fi
if ! systemctl is-active --quiet "$SERVICE"; then
    echo 0 >"$STATE"                       # stopped on purpose, or still starting: nothing to do
    exit 0
fi

since=$(systemctl show -p ActiveEnterTimestampMonotonic --value "$SERVICE" 2>/dev/null || echo 0)
now=$(awk '{printf "%d", $1 * 1000000}' /proc/uptime)
if [ $(( (now - since) / 1000000 )) -lt "$GRACE" ]; then
    echo 0 >"$STATE"                       # models still loading after a (re)start
    exit 0
fi

if curl -fsS --max-time 5 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then
    echo 0 >"$STATE"
    exit 0
fi
n=$(( $(count) + 1 ))
echo "$n" >"$STATE"
echo "basira API did not answer /health ($n/$FAILS)"
if [ "$n" -ge "$FAILS" ]; then
    echo "basira API silent for $FAILS probes: restarting basira.service"
    echo 0 >"$STATE"
    systemctl restart --no-block "$SERVICE"
fi
exit 0
