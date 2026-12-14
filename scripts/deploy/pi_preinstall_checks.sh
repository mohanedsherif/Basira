#!/usr/bin/env bash
# READ-ONLY checks before Basira Core is installed, after pi_readonly_inspect.sh. From Windows CMD:
#
#   cd /d "C:\Users\<you>\dev\graduationProject"
#   ssh mohaned@192.168.100.193 "bash -s" < scripts\deploy\pi_preinstall_checks.sh > pi_preinstall.txt
#
# Answers:  1. who uses the Debian python3-torch / python3-torchvision packages
#           2. what removing them WOULD do (apt simulation only, -s) and what setup_pi.sh WILL add
#           3. what the existing ~/yolo virtual environments really import (torch pair, nms)
#           4. real HTTPS downloads from every index setup_pi.sh uses (nothing is saved)
#           5. which audio outputs exist for the voice
# It never uses sudo, never installs, removes, upgrades or writes files (Python is run with
# PYTHONDONTWRITEBYTECODE=1 so not even bytecode caches are written in the yolo environments).
set -u
export PYTHONDONTWRITEBYTECODE=1 LC_ALL=C

section() { printf '\n=== %s\n' "$*"; }
run() { printf '$ %s\n' "$*"; "$@" 2>&1 | head -n "${LINES_MAX:-60}"; }
have() { command -v "$1" >/dev/null 2>&1; }

section "Checks"
date -Is

section "1. Debian PyTorch packages and who depends on them"
dpkg-query -W -f='${Package} ${Version} ${db:Status-Abbrev}\n' 'python3-torch*' 'python3-torchvision*' 'libtorch*' 2>/dev/null | grep ' ii'
echo "Marked as installed by hand (not only as a dependency):"
apt-mark showmanual 2>/dev/null | grep -E '^(python3-torch|python3-torchvision|libtorch)' || echo "  none"
echo "Installed packages that depend on them (reverse dependencies):"
LINES_MAX=80 run apt-cache rdepends --installed --no-suggests --no-enhances python3-torch python3-torchvision
echo "When they were installed (apt history, readable by the adm group):"
for f in /var/log/apt/history.log /var/log/apt/history.log.1; do
    [ -r "$f" ] && grep -B3 -E 'Install: .*python3-torch' "$f" | grep -E '^(Start-Date|Commandline|Requested-By)' | head -n 6
done
zcat -f /var/log/apt/history.log.*.gz 2>/dev/null | grep -B3 -E 'Install: .*python3-torch' | grep -E '^(Start-Date|Commandline|Requested-By)' | head -n 6

section "2a. SIMULATION ONLY: what removing the Debian PyTorch packages would do"
LINES_MAX=80 run apt-get -s remove python3-torch python3-torchvision
section "2b. SIMULATION ONLY: what setup_pi.sh will install (missing packages, no upgrades)"
MISSING=""
for p in python3-venv python3-dev python3-picamera2 python3-libcamera python3-gpiozero python3-lgpio \
         libgl1 libglib2.0-0 libsdl2-mixer-2.0-0 espeak-ng alsa-utils sqlite3 rsync; do
    dpkg-query -W -f='${db:Status-Abbrev}' "$p" "${p}t64" 2>/dev/null | grep -q 'ii' || MISSING="$MISSING $p"
done
echo "missing:${MISSING:- none}"
# shellcheck disable=SC2086
[ -n "$MISSING" ] && LINES_MAX=80 run apt-get -s install --no-install-recommends --no-upgrade $MISSING
echo "Package lists last refreshed: $(ls -l --time-style=+%F_%T /var/lib/apt/lists/*InRelease 2>/dev/null | awk '{print $6}' | sort | tail -n 1)"

section "3. Existing Python environments under ~/yolo (read only)"
LINES_MAX=40 run ls -la "$HOME/yolo"
for cfg in "$HOME"/yolo/*/pyvenv.cfg; do
    [ -f "$cfg" ] || continue
    V=$(dirname "$cfg")
    echo "--- $V"
    grep -E '^(include-system-site-packages|version|command)' "$cfg"
    "$V/bin/python" -m pip list --format=freeze 2>/dev/null \
        | grep -iE '^(torch|torchvision|ultralytics|opencv|numpy|ncnn|onnxruntime|picamera2)' || echo "  (no matching pip packages inside this venv)"
    "$V/bin/python" - <<'PY' 2>&1 | head -n 12
import importlib.util as u
for m in ("torch", "torchvision", "ultralytics", "cv2", "numpy"):
    s = u.find_spec(m)
    print(f"  {m:12} from {s.origin if s else '-'}")
try:
    import torch, torchvision
    keep = torchvision.ops.nms(torch.tensor([[0., 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60]]),
                               torch.tensor([.9, .8, .7]), .5).tolist()
    print(f"  torch {torch.__version__} + torchvision {torchvision.__version__}: nms {keep}",
          "OK" if keep == [0, 2] else "WRONG")
except Exception as e:
    print(f"  torch/torchvision import or nms FAILED: {type(e).__name__}: {e}")
PY
done
echo "--- system Python (/usr/bin/python3), the Debian pair:"
/usr/bin/python3 -c 'import torch, torchvision; print("  torch", torch.__version__, "torchvision", torchvision.__version__, "nms", torchvision.ops.nms(torch.tensor([[0.,0,10,10],[1,1,11,11],[50,50,60,60]]), torch.tensor([.9,.8,.7]), .5).tolist())' 2>&1 | tail -n 2
echo "Services, timers or autostart entries that mention yolo or torch:"
systemctl list-unit-files --no-pager 2>/dev/null | grep -iE 'yolo|torch' || echo "  none in systemd"
grep -rlsiE 'yolo|torch' "$HOME/.config/autostart" /etc/xdg/autostart 2>/dev/null || echo "  none in autostart"
echo "Your crontab lines mentioning yolo/torch: $(crontab -l 2>/dev/null | grep -ciE 'yolo|torch')"

section "4. Real HTTPS to the package indexes (data is read and discarded)"
probe() {   # probe <label> <url> [curl options]
    local label=$1 url=$2; shift 2
    printf '%-34s ' "$label"
    curl -sS -o /dev/null --max-time 60 "$@" -w 'HTTP %{http_code}  ip %{remote_ip}  %{time_total}s  %{speed_download} B/s\n' "$url" 2>&1 | tail -n 1
}
probe "pypi.org simple index" https://pypi.org/simple/ultralytics/
probe "files.pythonhosted.org (1 MB)" "https://files.pythonhosted.org/packages/3e/51/82fed528b45173bf629fa44effb76dff8bc9f4eeaee759038362dfa60237/opencv_python-4.13.0.92-cp37-abi3-manylinux2014_aarch64.manylinux_2_17_aarch64.whl" -r 0-1048575
probe "download.pytorch.org index" https://download.pytorch.org/whl/cpu/torch/
probe "download.pytorch.org torch (5 MB)" "https://download.pytorch.org/whl/cpu/torch-2.12.1%2Bcpu-cp313-cp313-manylinux_2_28_aarch64.whl" -r 0-5242879
probe "archive.raspberrypi.com (apt)" https://archive.raspberrypi.com/debian/dists/trixie/InRelease
probe "deb.debian.org (apt)" http://deb.debian.org/debian/dists/trixie/InRelease
probe "pypi.org forced IPv4" https://pypi.org/simple/ultralytics/ -4
probe "pypi.org forced IPv6" https://pypi.org/simple/ultralytics/ -6
echo "IPv6 default route: $(ip -6 route show default 2>/dev/null | head -n 1 || true)"
echo "Python's own HTTPS (what pip uses):"
python3 - <<'PY'
import time, urllib.request
for url in ("https://pypi.org/simple/ultralytics/", "https://download.pytorch.org/whl/cpu/torchvision/"):
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            n = len(r.read())
        print(f"  {url}: HTTP {r.status}, {n} bytes, {time.time() - t:.1f}s")
    except Exception as e:
        print(f"  {url}: FAILED {type(e).__name__}: {e}")
PY

section "5. Audio outputs"
run cat /proc/asound/cards
dpkg-query -W -f='${Package} ${Version} ${db:Status-Abbrev}\n' pipewire-pulse pipewire-alsa libspa-0.2-bluetooth \
    libsdl2-2.0-0 2>&1 | sed 's/^dpkg-query: no packages found matching /NOT INSTALLED: /'
run aplay -L
have lsusb && run lsusb
have wpctl && run wpctl status
have pactl && run pactl get-default-sink
have bluetoothctl && { printf '$ bluetoothctl devices Connected\n'; timeout 5 bluetoothctl devices Connected 2>&1 | head -n 10; }
echo "HDMI connectors:"
for s in /sys/class/drm/card*-HDMI-A-*/status; do [ -r "$s" ] && printf '  %s: %s\n' "$s" "$(cat "$s")"; done

section "6. Time zone"
run timedatectl show -p Timezone -p NTPSynchronized
echo "Proposed (NOT applied): sudo timedatectl set-timezone Africa/Cairo"

section "Done (nothing was changed)"
