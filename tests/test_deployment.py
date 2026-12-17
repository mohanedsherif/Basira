"""Deployment scripts, run for real against a sandbox home directory.

A fake `ssh` executes the remote commands locally with HOME set to the sandbox, so backup,
transfer, checksum and activation logic all run. This proves the scripts' behaviour; the first
run against a real Raspberry Pi can still find what a sandbox cannot (apt, systemd, permissions).
"""

import os
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

import build_release

GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
BASH = str(GIT_BASH) if GIT_BASH.exists() else shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash is not available")

FAKE_SSH = r"""#!/usr/bin/env bash
# rsync turns user@host into "-l user host", so accept options in either form.
while [ "$1" = "-o" ] || [ "$1" = "-l" ]; do shift 2; done
shift                                    # the host argument
export HOME="$SANDBOX_HOME" PATH="$SANDBOX_BIN:$PATH"
cd "$HOME"
[ -f "$SANDBOX_FAIL_ON" ] && grep -q "$(cat "$SANDBOX_FAIL_ON")" <<<"$*" && exit 255
exec bash -c "$*"
"""
FAKE_UNAME = '#!/usr/bin/env bash\n[ "$1" = "-m" ] && echo aarch64 || echo Linux\n'
FAKE_SQLITE = r"""#!/usr/bin/env bash
case "$2" in
  .backup*) dest=${2#.backup }; dest=${dest//\"/}; cp "$1" "$dest" ;;
  *integrity_check*) echo ok ;;
esac
"""


VOICE_EN = "piper/en_US-lessac-medium.onnx"


def write_fake_models(models_root, edition, version=b"v1"):
    """Small files that pass build_release's structural checks for every model of an edition."""
    for model in build_release.models_for(edition):
        for relative in model.files:
            path = models_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if relative.endswith(".param"):
                path.write_bytes(build_release.NCNN_PARAM_MAGIC + b"\n" + version)
            elif relative.endswith(".json"):
                path.write_text('{"audio": {"sample_rate": 22050}}', encoding="utf-8")
            elif relative.endswith(".yaml"):
                path.write_text("names: {0: person}\n", encoding="utf-8")
            else:
                path.write_bytes(version * 2048)


def executable(path, text):
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def posix(path):
    path = str(path).replace("\\", "/")
    return f"/{path[0].lower()}{path[2:]}" if len(path) > 1 and path[1] == ":" else path


class _ProcessGroup:
    """Everything a sandboxed script starts, so a timeout can kill all of it.

    subprocess.run's timeout kills only the direct child: a script's pip, sleep or curl keeps
    running after the test gave up. On POSIX (the Pi) the child leads a new session and the
    whole process group is killed. On Windows, Git Bash re-spawns exec'd programs outside the
    Windows parent tree, so `taskkill /T` misses them; a Job Object holds every descendant.
    """

    def __init__(self, kwargs):
        self.job = None
        if os.name != "nt":
            kwargs["start_new_session"] = True
            return
        import ctypes
        from ctypes import wintypes
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", ctypes.c_ulonglong * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.k32.CreateJobObjectW.restype = wintypes.HANDLE
        self.k32.OpenProcess.restype = wintypes.HANDLE
        self.job = self.k32.CreateJobObjectW(None, None)
        info = Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000            # KILL_ON_JOB_CLOSE
        if not self.k32.SetInformationJobObject(wintypes.HANDLE(self.job), 9,   # ExtendedLimitInformation
                                                ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        # Start suspended so nothing can be spawned before the child is inside the job.
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x4    # CREATE_SUSPENDED

    def adopt(self, proc):
        if self.job is None:
            return
        import ctypes
        from ctypes import wintypes
        # PROCESS_SET_QUOTA | PROCESS_SUSPEND_RESUME | PROCESS_TERMINATE
        handle = wintypes.HANDLE(self.k32.OpenProcess(0x0100 | 0x0800 | 0x0001, False, proc.pid))
        try:
            if not self.k32.AssignProcessToJobObject(wintypes.HANDLE(self.job), handle):
                proc.kill()
                raise ctypes.WinError(ctypes.get_last_error())
            ctypes.WinDLL("ntdll").NtResumeProcess(handle)
        finally:
            self.k32.CloseHandle(handle)

    def kill(self, proc):
        if self.job is not None:
            from ctypes import wintypes
            self.k32.TerminateJobObject(wintypes.HANDLE(self.job), 1)
        else:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            proc.kill()
        except OSError:
            pass

    def close(self):
        if self.job is not None:
            from ctypes import wintypes
            self.k32.CloseHandle(wintypes.HANDLE(self.job))     # kills anything still left
            self.job = None


def run_group(args, *, timeout, capture_output=True, **kwargs):
    """subprocess.run with the child in its own process group (POSIX) or job object (Windows).
    On timeout everything it started is killed, then TimeoutExpired is raised as usual."""
    group = _ProcessGroup(kwargs)
    if capture_output:
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    try:
        with subprocess.Popen(args, **kwargs) as proc:
            group.adopt(proc)
            try:
                out, err = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                group.kill(proc)
                try:
                    out, err = proc.communicate(timeout=10)
                except subprocess.TimeoutExpired:     # a survivor still holds the pipes
                    out = err = None
                raise subprocess.TimeoutExpired(args, timeout, out, err) from None
        return subprocess.CompletedProcess(args, proc.returncode, out, err)
    finally:
        group.close()


@pytest.fixture
def world(tmp_path, root):
    """A tiny project next to an empty sandbox Pi."""
    project = tmp_path / "project"
    (project / "scripts" / "deploy").mkdir(parents=True)
    for name in ("deploy_pi.sh", "build_release.py", "health_gate.sh"):
        shutil.copy(root / "scripts" / "deploy" / name, project / "scripts" / "deploy" / name)
    (project / "src" / "basira").mkdir(parents=True)
    (project / "src" / "basira" / "app.py").write_text("print('v1')\n", encoding="utf-8")
    (project / "requirements-pi.txt").write_text("numpy\n", encoding="utf-8")
    (project / ".env.example").write_text("BASIRA_API_TOKEN=\n", encoding="utf-8")
    (project / ".env").write_text("BASIRA_TELEGRAM_BOT_TOKEN=do-not-copy-me\n", encoding="utf-8")
    write_fake_models(project / "models", "core")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable(bin_dir / "ssh", FAKE_SSH)
    remote_bin = tmp_path / "remote_bin"
    remote_bin.mkdir()
    executable(remote_bin / "uname", FAKE_UNAME)
    executable(remote_bin / "sqlite3", FAKE_SQLITE)
    home = tmp_path / "pi_home"
    home.mkdir()
    return project, home, tmp_path, bin_dir, remote_bin


def deploy(world, *args):
    project, home, tmp_path, bin_dir, remote_bin = world
    env = {**os.environ, "SANDBOX_HOME": posix(home), "SANDBOX_BIN": posix(remote_bin),
           "SANDBOX_FAIL_ON": posix(tmp_path / "fail_on"), "PYTHON": sys.executable.replace("\\", "/"),
           "PYTHONIOENCODING": "utf-8"}
    command = f'export PATH="{posix(bin_dir)}:$PATH"; hash -r; bash scripts/deploy/deploy_pi.sh pi@sandbox {" ".join(args)}'
    return run_group([BASH, "-c", command], cwd=project, env=env,
                     text=True, encoding="utf-8", errors="replace", timeout=120)


@needs_bash
def test_first_deploy_installs_and_verifies(world):
    project, home, *_ = world
    done = deploy(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "All files match" in done.stdout
    assert (home / "basira/app/src/basira/app.py").read_text() == "print('v1')\n"
    assert (home / "basira/models" / VOICE_EN).read_bytes() == b"v1" * 2048
    assert (home / "basira/app/MANIFEST.sha256").exists()
    # Release metadata survives the stale-file cleanup because the manifests list it.
    assert "edition=core" in (home / "basira/app/RELEASE").read_text()
    assert (home / "basira/models/MODEL_MANIFEST.json").exists()


@needs_bash
def test_local_secrets_are_not_sent(world):
    _, home, *_ = world
    assert deploy(world).returncode == 0
    assert not (home / "basira/app/.env").exists()
    assert "do-not-copy-me" not in "".join(
        p.read_text(errors="ignore") for p in home.rglob("*") if p.is_file())


@needs_bash
def test_dry_run_changes_nothing(world):
    _, home, *_ = world
    done = deploy(world, "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (home / "basira").exists()


def seed_runtime_data(home):
    (home / "basira/data/faces").mkdir(parents=True, exist_ok=True)
    (home / "basira/data/faces/ahmed.npz").write_bytes(b"embedding")
    (home / "basira/data/basira.sqlite3").write_bytes(b"sos history")
    (home / "basira/.env").write_text("BASIRA_API_TOKEN=keep-me\n", encoding="utf-8")


@needs_bash
def test_redeploy_keeps_data_and_backs_everything_up(world):
    project, home, *_ = world
    assert deploy(world).returncode == 0
    seed_runtime_data(home)
    (project / "src/basira/app.py").write_text("print('v2')\n", encoding="utf-8")

    done = deploy(world)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (home / "basira/app/src/basira/app.py").read_text() == "print('v2')\n"
    assert (home / "basira/data/faces/ahmed.npz").read_bytes() == b"embedding"
    assert (home / "basira/data/basira.sqlite3").read_bytes() == b"sos history"
    assert (home / "basira/.env").read_text() == "BASIRA_API_TOKEN=keep-me\n"

    backup = next((home / "basira/backups").iterdir())
    assert {p.name for p in backup.iterdir()} == {"app.tar.gz", "basira.sqlite3", "faces.tar.gz", "env.backup"}
    assert (backup / "basira.sqlite3").read_bytes() == b"sos history"


@needs_bash
def test_previous_release_is_kept_for_rollback(world):
    project, home, *_ = world
    assert deploy(world).returncode == 0
    (project / "src/basira/app.py").write_text("print('v2')\n", encoding="utf-8")
    assert deploy(world).returncode == 0
    assert (home / "basira/app.previous/src/basira/app.py").read_text() == "print('v1')\n"


@needs_bash
def test_files_removed_locally_disappear_from_the_release(world):
    project, home, *_ = world
    (project / "src/basira/old.py").write_text("x = 1\n", encoding="utf-8")
    assert deploy(world).returncode == 0
    (project / "src/basira/old.py").unlink()
    assert deploy(world).returncode == 0
    assert not (home / "basira/app/src/basira/old.py").exists()


@needs_bash
def test_failed_checksum_leaves_the_running_release_alone(world):
    project, home, tmp_path, *_ = world
    assert deploy(world).returncode == 0
    (project / "src/basira/app.py").write_text("print('v2')\n", encoding="utf-8")
    # Corrupt the transfer: sha256sum on the Pi reports a mismatch.
    remote_bin = tmp_path / "remote_bin"
    executable(remote_bin / "sha256sum",
               '#!/usr/bin/env bash\n[ "$1" = "--quiet" ] && { echo "app.py: FAILED"; exit 1; }\n'
               'exec /usr/bin/sha256sum "$@"\n')
    done = deploy(world)
    assert done.returncode != 0
    assert "Activating" not in done.stdout
    assert (home / "basira/app/src/basira/app.py").read_text() == "print('v1')\n"


@needs_bash
def test_32_bit_os_is_refused(world):
    _, home, tmp_path, *_ = world
    executable(tmp_path / "remote_bin" / "uname", '#!/usr/bin/env bash\necho armv7l\n')
    done = deploy(world)
    assert done.returncode != 0 and "64-bit" in done.stdout
    assert not (home / "basira").exists()


@needs_bash
def test_no_ssh_access_stops_at_once(world):
    _, home, tmp_path, *_ = world
    (tmp_path / "fail_on").write_text("true", encoding="utf-8")
    done = deploy(world)
    assert done.returncode != 0 and "ssh-copy-id" in done.stdout
    assert not (home / "basira").exists()


@needs_bash
def test_data_migration_refuses_to_overwrite(world):
    project, home, *_ = world
    (project / ".runtime/faces").mkdir(parents=True)
    (project / ".runtime/faces/new.npz").write_bytes(b"from pc")
    (home / "basira/data/faces").mkdir(parents=True)
    (home / "basira/data/faces/existing.npz").write_bytes(b"on pi")
    done = deploy(world, "--migrate-data")
    assert done.returncode != 0 and "Not overwriting" in done.stdout
    assert not (home / "basira/data/faces/new.npz").exists()


@needs_bash
def test_data_migration_copies_into_an_empty_device(world):
    project, home, *_ = world
    (project / ".runtime/faces").mkdir(parents=True)
    (project / ".runtime/faces/new.npz").write_bytes(b"from pc")
    done = deploy(world, "--migrate-data")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (home / "basira/data/faces/new.npz").read_bytes() == b"from pc"


@pytest.mark.parametrize("name", ["deploy_pi.sh", "setup_pi.sh", "verify_pi.sh", "run_pi_validation.sh",
                                  "install_release.sh", "health_gate.sh", "pair_phone.sh"])
@needs_bash
def test_shell_syntax(root, name):
    done = subprocess.run([BASH, "-n", f"scripts/deploy/{name}"], cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("name", ["deploy_pi.sh", "setup_pi.sh", "verify_pi.sh", "install_release.sh",
                                  "health_gate.sh", "pair_phone.sh", "run_pi_validation.sh",
                                  "demo_rehearsal.sh"])
def test_scripts_use_unix_line_endings(root, name):
    assert b"\r\n" not in (root / "scripts" / "deploy" / name).read_bytes()


def test_service_file_is_complete(root):
    text = (root / "deployment/basira.service").read_text(encoding="utf-8")
    for needle in ("Type=notify", "WatchdogSec=", "Restart=always", "StartLimitIntervalSec=0",
                   "RestartPreventExitStatus=2", "BASIRA_PROFILE=__PROFILE__",
                   "EnvironmentFile=", "__USER__", "__HOME__", "MemoryMax=", "XDG_RUNTIME_DIR=/run/user/__UID__"):
        assert needle in text


def test_health_probe_is_installed_root_owned_and_restarts_a_silent_api(root):
    probe = (root / "deployment/health_probe.sh").read_text(encoding="utf-8")
    timer = (root / "deployment/basira-health.timer").read_text(encoding="utf-8")
    unit = (root / "deployment/basira-health.service").read_text(encoding="utf-8")
    setup = (root / "scripts/deploy/setup_pi.sh").read_text(encoding="utf-8")
    for name in ("health_probe.sh", "basira-health.service", "basira-health.timer"):
        assert b"\r\n" not in (root / "deployment" / name).read_bytes()
    assert "/health" in probe and "systemctl restart --no-block" in probe and "is-failed" in probe
    assert "install_release" in probe                         # never fights a release install
    assert "OnUnitActiveSec=30" in timer and "WantedBy=timers.target" in timer
    assert "ExecStart=/usr/local/lib/basira/health_probe.sh" in unit and "User=" not in unit
    assert "-o root -g root -m 755 \"$APP/deployment/health_probe.sh\" /usr/local/lib/basira/" in setup
    assert "enable --now basira-health.timer" in setup


def test_release_allow_list_excludes_private_and_windows_files(tmp_path):
    source = tmp_path / "src"
    (source / "pkg" / "__pycache__").mkdir(parents=True)
    (source / "pkg" / "a.py").write_text("x = 1\n")
    (source / "pkg" / "__pycache__" / "a.pyc").write_bytes(b"x")
    (source / "pkg" / "b.pyd").write_bytes(b"x")
    (source / ".env").write_text("SECRET=1\n")
    count = build_release.stage(source, ["pkg"], tmp_path / "out")
    assert count == 1 and not (tmp_path / "out" / ".env").exists()


def test_release_manifest_verifies(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "a.txt").write_text("hello\n")
    build_release.stage(source, ["a.txt"], tmp_path / "out")
    line = (tmp_path / "out" / "MANIFEST.sha256").read_text()
    assert line == f"{build_release.sha256(source / 'a.txt')}  a.txt\n"


# Assembled at run time, so this file does not itself look like it holds a secret.
@pytest.mark.parametrize("content", [
    "token = " + "1234567890" + ":" + "AAExample" * 4,
    "API" + "_KEY = '" + "abcdefgh" * 3 + "'",
    "-----BEGIN RSA " + "PRIVATE KEY-----",
])
def test_release_refuses_files_containing_secrets(tmp_path, content):
    source = tmp_path / "src"
    source.mkdir()
    (source / "config.py").write_text(content)
    with pytest.raises(SystemExit, match="secrets"):
        build_release.stage(source, ["config.py"], tmp_path / "out", scan=True)


def test_repository_passes_its_own_secret_scan(root):
    hits = []
    for entry in build_release.APP_INCLUDE:
        path = root / entry
        if path.exists():
            for file in build_release.walk(path):
                hits += [f"{file}: {p}" for p in build_release.scan_for_secrets(file)]
    assert hits == []
