#!/usr/bin/env bash
# READ-ONLY first look at a Raspberry Pi before anything is transferred or installed.
# Nothing is copied to the Pi: the script is streamed over SSH and the report comes back.
# From Windows, in CMD (PowerShell does not support "<" redirection):
#
#   cd /d "C:\Users\<you>\dev\graduationProject"
#   ssh mohaned@192.168.100.193 "bash -s" < scripts\deploy\pi_readonly_inspect.sh > pi_inspection.txt
#
# It installs, writes, starts and stops nothing and never uses sudo. It does not print .env files,
# environment variables, shell history, SSH keys or full process command lines. Index URLs in pip
# configuration are shown with any user:password part masked.
set -u

section() { printf '\n=== %s\n' "$*"; }
run() { printf '$ %s\n' "$*"; "$@" 2>&1 | head -n "${LINES_MAX:-40}"; }
have() { command -v "$1" >/dev/null 2>&1; }
mask() { sed -E 's#(://)[^/@[:space:]]+@#\1***@#g; s#((password|token|secret)[[:space:]]*[=:][[:space:]]*).*#\1***#Ig'; }

section "Inspection"
date -Is
echo "user: $(id -un)  home: $HOME"

section "Device"
printf 'model: %s\n' "$(tr -d '\0' </proc/device-tree/model 2>/dev/null || echo unknown)"
printf 'revision: %s\n' "$(awk '/^Revision/{print $3}' /proc/cpuinfo 2>/dev/null)"
awk '/^MemTotal/{printf "RAM (MemTotal): %.1f GiB\n", $2/1048576}' /proc/meminfo
run uname -a
printf 'userland: %s-bit\n' "$(getconf LONG_BIT)"
run nproc

section "Operating system"
run cat /etc/os-release
run cat /etc/debian_version
[ -f /etc/rpi-issue ] && run cat /etc/rpi-issue
run ldd --version
run python3 --version
run python3 -c 'import sys, sysconfig; print(sys.executable); print("site:", sysconfig.get_paths()["purelib"]); print("externally-managed:", __import__("os").path.exists(sysconfig.get_paths()["stdlib"] + "/EXTERNALLY-MANAGED"))'
echo "Other Python interpreters:"; ls -1 /usr/bin/python3* /usr/local/bin/python3* 2>/dev/null
have pyenv && echo "pyenv present"
have conda && echo "conda present"

section "CPU and memory usage now"
run uptime
run free -h
run swapon --show
run vmstat 1 3
echo "Top memory users (process names only):"
ps -eo pid,user,comm,%cpu,%mem,rss --sort=-rss 2>/dev/null | head -n 12

section "Storage"
run df -h / "$HOME" /tmp /boot/firmware
run lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT

section "Power and temperature"
if have vcgencmd; then
    run vcgencmd measure_temp
    run vcgencmd get_throttled
    run vcgencmd pmic_read_adc EXT5V_V
    run vcgencmd measure_clock arm
else
    echo "vcgencmd not available"
fi
[ -r /sys/class/thermal/thermal_zone0/temp ] && awk '{printf "thermal_zone0: %.1f C\n", $1/1000}' /sys/class/thermal/thermal_zone0/temp
for f in /sys/class/hwmon/hwmon*/name; do [ -r "$f" ] && printf '%s: %s\n' "$f" "$(cat "$f")"; done 2>/dev/null
cat /sys/devices/platform/cooling_fan/hwmon/*/fan1_input 2>/dev/null | sed 's/^/fan rpm: /'

section "Python packages Basira cares about (system Python; versions and locations only, nothing imported)"
python3 - <<'PY'
import importlib.metadata as md, importlib.util as iu
dists = ["numpy", "picamera2", "opencv-python", "opencv-python-headless", "torch", "torchvision",
         "ultralytics", "ncnn", "piper-tts", "onnxruntime", "pygame", "easyocr", "simplejpeg", "av"]
for d in dists:
    try:
        dist = md.distribution(d)
        print(f"{d:24} {dist.version:16} {dist.locate_file('')}")
    except md.PackageNotFoundError:
        print(f"{d:24} -")
for mod in ("cv2", "libcamera", "torch", "numpy"):
    spec = iu.find_spec(mod)
    print(f"module {mod:10} {spec.origin if spec else '-'}")
PY
echo "User-site packages (~/.local), which the system Python sees:"
ls -1d "$HOME"/.local/lib/python3*/site-packages/*.dist-info 2>/dev/null | sed 's#.*/##' | head -n 40 || true

section "pip configuration (indexes decide which wheels are picked)"
for f in /etc/pip.conf "$HOME/.config/pip/pip.conf" "$HOME/.pip/pip.conf"; do
    [ -r "$f" ] && { echo "--- $f"; mask <"$f"; }
done
echo "PIP_* variables set: $(env | sed -n 's/^\(PIP_[A-Z_]*\)=.*/\1/p' | tr '\n' ' ')"

section "Existing Python environments in your home folder"
find "$HOME" -maxdepth 4 -name pyvenv.cfg -not -path '*/.cache/*' 2>/dev/null | while IFS= read -r cfg; do
    printf '%s: %s\n' "$(dirname "$cfg")" "$(grep -E '^(version|version_info|include-system-site-packages)' "$cfg" | tr '\n' ' ')"
done

section "Camera"
if have rpicam-hello; then run rpicam-hello --list-cameras
elif have libcamera-hello; then run libcamera-hello --list-cameras
else echo "no rpicam-hello/libcamera-hello"; fi
ls -l /dev/video* /dev/media* 2>/dev/null | awk '{print $1, $3, $4, $NF}' | head -n 30
echo "Processes that may hold the camera:"; pgrep -l -f 'rpicam|libcamera|motion|picamera' || echo "none"

section "Audio"
have aplay && run aplay -l
have arecord && run arecord -l
have wpctl && run wpctl status
have pactl && LINES_MAX=20 run pactl list short sinks
have pactl && LINES_MAX=20 run pactl list short sources

section "System packages that matter to Basira (installed state only)"
dpkg-query -W -f='${Package} ${Version} ${db:Status-Abbrev}\n' \
    python3 python3-venv python3-dev python3-pip python3-numpy python3-picamera2 python3-libcamera \
    python3-gpiozero python3-lgpio python3-opencv 'python3-torch*' 'python3-torchvision*' \
    libcamera0.5 libcamera0.4 libcamera-ipa rpicam-apps rpicam-apps-lite \
    libgl1 libglib2.0-0t64 libglib2.0-0 libsdl2-mixer-2.0-0 espeak-ng alsa-utils sqlite3 rsync curl \
    pipewire wireplumber pulseaudio 2>&1 | sed 's/^dpkg-query: no packages found matching /NOT INSTALLED: /'

section "Network and SSH"
run hostname
run ip -br addr
run ip route
have iwgetid && run iwgetid -r
have iw && run iw dev wlan0 link
have nmcli && run nmcli -t -f DEVICE,TYPE,STATE,CONNECTION device
run systemctl is-active ssh
grep -hiE '^[[:space:]]*(PasswordAuthentication|PubkeyAuthentication|PermitRootLogin)' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf 2>/dev/null || true
echo "Listening TCP ports (Basira's API uses 8765):"; ss -tln 2>/dev/null | head -n 25
run timedatectl show -p NTPSynchronized -p Timezone
echo "Name resolution for the package indexes:"
for h in pypi.org files.pythonhosted.org download.pytorch.org archive.raspberrypi.com; do
    printf '  %-26s %s\n' "$h" "$(getent hosts "$h" | awk '{print $1; exit}' || true)"
done

section "Accelerators (AI HAT+ / Hailo)"
have lspci && run lspci
ls -l /dev/hailo* 2>/dev/null || echo "no /dev/hailo*"
have hailortcli && run hailortcli fw-control identify

section "User and groups"
run id
have loginctl && run loginctl show-user "$(id -un)" -p Linger

section "Existing Basira files (left untouched)"
for d in "$HOME/basira" "$HOME/basira-staging" /opt/basira; do
    [ -e "$d" ] && echo "exists: $d" || echo "absent: $d"
done
find "$HOME" -maxdepth 2 -iname '*basira*' 2>/dev/null | head -n 30
if [ -d "$HOME/basira" ]; then
    run ls -la "$HOME/basira"
    run du -sh "$HOME/basira"/*
    [ -f "$HOME/basira/edition" ] && run cat "$HOME/basira/edition"
    [ -f "$HOME/basira/app/RELEASE" ] && run cat "$HOME/basira/app/RELEASE"
    [ -f "$HOME/basira/.env" ] && echo ".env exists (contents not shown)"
    if [ -x "$HOME/basira/venv/bin/python" ]; then
        V="$HOME/basira/venv/bin/python"
        run "$V" --version
        LINES_MAX=200 run "$V" -m pip list --format=freeze
        # Import only: shows whether the old environment has the torchvision::nms problem.
        run "$V" -c 'import torch; print("torch", torch.__version__, torch.__file__)'
        run "$V" -c 'import torchvision, torch; print("torchvision", torchvision.__version__, torchvision.__file__); print("nms", torchvision.ops.nms(torch.tensor([[0.,0,1,1],[0,0,1,1]]), torch.tensor([1.,.5]), .5).tolist())'
    fi
fi
echo "Top-level entries in $HOME:"; ls -1A "$HOME"

section "Services"
run systemctl is-enabled basira.service
run systemctl is-active basira.service
[ -f /etc/systemd/system/basira.service ] && grep -E '^(User|WorkingDirectory|ExecStart|Environment=BASIRA_PROFILE)' /etc/systemd/system/basira.service

section "Possible conflicts (summary)"
python3 - "$HOME" <<'PY'
import importlib.metadata as md, subprocess, sys, os, glob
home = sys.argv[1]
issues = []
def have(d):
    try: return md.version(d)
    except md.PackageNotFoundError: return None
try:
    dq = subprocess.run(["dpkg-query", "-W", "-f=${Package} ${db:Status-Abbrev}\n", "python3-torch*",
                         "python3-torchvision*"], stdout=subprocess.PIPE, text=True).stdout
except OSError:
    dq = ""
deb_torch = [l.split()[0] for l in dq.splitlines() if l.split()[1:2] == ["ii"]]
if deb_torch: issues.append(f"Debian PyTorch packages installed ({', '.join(deb_torch)}): setup_pi.sh refuses until removed")
for d in ("torch", "torchvision", "ultralytics", "opencv-python", "opencv-python-headless"):
    v = have(d)
    if v: issues.append(f"{d} {v} visible to the system Python; the venv uses --system-site-packages, so the venv's own pin must win (setup checks this)")
if have("numpy") is None: issues.append("python3-numpy not importable by the system Python: Picamera2 needs it")
if have("picamera2") is None: issues.append("picamera2 not installed yet (setup_pi.sh installs the python3-picamera2 Debian package)")
for cfg in ("/etc/pip.conf", os.path.join(home, ".config/pip/pip.conf")):
    if os.path.exists(cfg) and "index" in open(cfg, errors="replace").read():
        issues.append(f"{cfg} adds a package index; setup_pi.sh ignores pip config files and uses only PyPI + the PyTorch CPU index")
if glob.glob(os.path.join(home, ".local/lib/python3*/site-packages/torch*")):
    issues.append("torch in ~/.local user site-packages (not seen by the venv, but can confuse manual tests)")
print("\n".join(f"- {i}" for i in issues) or "- none found")
PY

section "Done (nothing was changed)"
