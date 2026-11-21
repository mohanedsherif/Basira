#!/usr/bin/env bash
# Run ON the Raspberry Pi after starting basira.service. Exit 0 only when the service is
# active, has not restarted, and its API answers /health continuously for STABLE seconds,
# all within TIMEOUT seconds. Used by deploy_pi.sh and install_release.sh --start to decide
# whether a new release stays or is rolled back. Changes nothing.
#
#   bash health_gate.sh            # BASIRA_HEALTH_TIMEOUT (90) and BASIRA_HEALTH_STABLE (20)
#
# "Healthy" here means the process runs and answers: the detector loaded its model (the
# service only reports ready after that) and the watchdog has not killed it. It does not
# prove the camera sees or the speaker is audible; verify_pi.sh and the hardware checklist do.
set -uo pipefail

TIMEOUT=${BASIRA_HEALTH_TIMEOUT:-90}
STABLE=${BASIRA_HEALTH_STABLE:-20}
PORT=${BASIRA_API_PORT:-8765}
SERVICE=basira.service

restarts() { systemctl show -p NRestarts --value "$SERVICE" 2>/dev/null || echo 0; }
answering() { curl -fsS --max-time 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; }

START=$(date +%s)
BASELINE=$(restarts)
GOOD_SINCE=""
echo "Health check: $SERVICE must stay up and answer for ${STABLE}s (giving up after ${TIMEOUT}s)"
while :; do
    NOW=$(date +%s)
    if [ "$(restarts)" != "$BASELINE" ]; then
        echo "UNHEALTHY: $SERVICE restarted during the check (it crashed or the watchdog killed it)"
        systemctl --no-pager status "$SERVICE" 2>/dev/null | tail -n 15
        exit 1
    fi
    if systemctl is-active --quiet "$SERVICE" && answering; then
        [ -n "$GOOD_SINCE" ] || GOOD_SINCE=$NOW
        if [ $((NOW - GOOD_SINCE)) -ge "$STABLE" ]; then
            echo "HEALTHY: active and answering for ${STABLE}s"
            exit 0
        fi
    else
        GOOD_SINCE=""
    fi
    if [ $((NOW - START)) -ge "$TIMEOUT" ]; then
        echo "UNHEALTHY: not active and answering for ${STABLE}s within ${TIMEOUT}s"
        systemctl --no-pager status "$SERVICE" 2>/dev/null | tail -n 15
        echo "Recent log: journalctl -u basira -n 50 --no-pager"
        exit 1
    fi
    sleep 1
done
