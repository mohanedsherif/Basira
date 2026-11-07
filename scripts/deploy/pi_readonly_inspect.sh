#!/usr/bin/env bash
# READ-ONLY first look at a Raspberry Pi before anything is transferred or installed.
# Nothing is copied to the Pi; run it from the PC through SSH:
#
#   ssh basira 'bash -s' < scripts/deploy/pi_readonly_inspect.sh > pi_inspection.txt
#
# It installs, writes, starts and stops nothing (no sudo). The only devices it opens are the
# camera list query and a read of the existing virtual environment, if there is one.
set -u

section() { printf '\n=== %s\n' "$*"; }
run() { printf '$ %s\n' "$*"; "$@" 2>&1 | head -n "${LINES_MAX:-40}"; }
have() { command -v "$1" >/dev/null 2>&1; }

section "Device"
printf 'model: %s\n' "$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)"
printf 'revision: %s\n' "$(awk '/^Revision/{print $3}' /proc/cpuinfo 2>/dev/null)"
run uname -a
printf 'userland: %s-bit\n' "$(getconf LONG_BIT)"
run nproc

section "Operating system"
run cat /etc/os-release
run ldd --version
run python3 --version
run python3 -c 'import sys; print(sys.executable)'

section "Memory and storage"
run free -h
run df -h / "$HOME"
run swapon --show

section "Power and temperature"
if have vcgencmd; then
    run vcgencmd measure_temp
    run vcgencmd get_throttled
    run vcgencmd pmic_read_adc EXT5V_V
else
    echo "vcgencmd not available"
fi

section "Camera"
if have rpicam-hello; then run rpicam-hello --list-cameras
elif have libcamera-hello; then run libcamera-hello --list-cameras
else echo "no rpicam-hello/libcamera-hello"; fi
run python3 -c 'import picamera2, numpy; print("picamera2", getattr(picamera2, "__version__", "?"), "numpy", numpy.__version__)'

section "Audio"
have aplay && run aplay -l
have arecord && run arecord -l
have pactl && run pactl info
have wpctl && run wpctl status

section "Network"
run hostname
run hostname -I
have iwgetid && run iwgetid -r
have nmcli && run nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device

section "Accelerators (AI HAT+ / Hailo)"
have lspci && run lspci
ls -l /dev/hailo* 2>/dev/null || echo "no /dev/hailo*"
have hailortcli && run hailortcli fw-control identify

section "System packages that matter to Basira"
run dpkg-query -W -f='${Package} ${Version} ${Status}\n' \
    python3-picamera2 python3-libcamera python3-numpy python3-gpiozero python3-lgpio \
    python3-opencv 'python3-torch*' espeak-ng libsdl2-mixer-2.0-0 python3-venv

section "User and groups"
run id

section "Existing Basira installation (left untouched)"
if [ -d "$HOME/basira" ]; then
    run ls -la "$HOME/basira"
    run du -sh "$HOME/basira"/* 2>/dev/null
    [ -f "$HOME/basira/edition" ] && run cat "$HOME/basira/edition"
    [ -f "$HOME/basira/app/RELEASE" ] && run cat "$HOME/basira/app/RELEASE"
    if [ -x "$HOME/basira/venv/bin/python" ]; then
        V="$HOME/basira/venv/bin/python"
        run "$V" --version
        LINES_MAX=200 run "$V" -m pip list --format=freeze
        # Import only: shows whether the old environment has the torchvision::nms problem.
        run "$V" -c 'import torch; print("torch", torch.__version__, torch.__file__)'
        run "$V" -c 'import torchvision, torch; print("torchvision", torchvision.__version__, torchvision.__file__); print("nms", torchvision.ops.nms(torch.tensor([[0.,0,1,1],[0,0,1,1]]), torch.tensor([1.,.5]), .5).tolist())'
    fi
else
    echo "no ~/basira"
fi
echo "Other directories in $HOME:"; ls -1 "$HOME"

section "Services"
run systemctl is-enabled basira.service
run systemctl is-active basira.service
run systemctl is-enabled ssh

section "Done (nothing was changed)"
