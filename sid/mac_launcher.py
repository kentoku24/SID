"""macOS host orchestration for SID.

The Android emulator and web server run directly on macOS; the virtual PC runs in Docker.
This module uses only the standard library so it can supervise setup before the application starts.
"""
import datetime
import os
import platform as host_platform
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


def output(args, env=None):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
    return p.stdout.strip() if p.returncode == 0 else ""


# ---- process identity ----
def process_stamp(pid):
    env = {**os.environ, "LC_ALL": "C", "TZ": "UTC0"}
    return " ".join(output(["ps", "-p", str(pid), "-o", "lstart="], env=env).split())


def pid_from_file(path):
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def write_pid_file(path, pid):
    stamp = process_stamp(pid)
    if not stamp:
        raise RuntimeError(f"process {pid} did not have a start timestamp")
    path.write_text(f"{pid}\n")
    Path(str(path) + ".start").write_text(stamp + "\n")


def pid_matches(path, needle):
    stamp_path = Path(str(path) + ".start")
    if not path.exists() or not stamp_path.exists():
        return False
    pid = pid_from_file(path)
    if pid is None:
        return False
    try:
        stamp = stamp_path.read_text().strip()
    except OSError:
        return False
    if not stamp:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if stamp != process_stamp(pid):
        return False
    return needle in output(["ps", "-p", str(pid), "-o", "command="])


def server_alive():
    return pid_matches(DATA / "server.pid", "sid/server.py")


def emulator_alive():
    path = DATA / "emulator.pid"
    return pid_matches(path, "qemu-system") and pid_matches(path, "-avd sid")


def signal_pid_file(path, sig):
    pid = pid_from_file(path)
    if pid is not None:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def stop_pid_file(path, alive):
    if not path.exists():
        return
    pid = pid_from_file(path)
    if pid is not None and alive():
        for _ in range(50):
            if not alive():
                break
            time.sleep(0.1)
        if alive():
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    path.unlink(missing_ok=True)
    Path(str(path) + ".start").unlink(missing_ok=True)


# ---- logs ----
def rotate_log(path):
    if not path.exists():
        return
    stamp = datetime.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
    path.rename(path.with_name(f"{path.stem}.{stamp}{path.suffix}"))


def prune_logs(name, data_dir=DATA):
    files = sorted(data_dir.glob(f"{name}.*.log"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for old in files[5:]:
        old.unlink(missing_ok=True)


def print_log_tail(path, lines=30):
    try:
        tail = path.read_text(errors="replace").splitlines()[-lines:]
    except OSError:
        return
    print("\n".join(tail), file=sys.stderr)


# ---- Docker virtual PC ----
def docker_output(args):
    return output(["docker", *args])


def pc_running():
    return docker_output(["inspect", "-f", "{{.State.Running}}", "sid-pc"]) == "true"


def remove_pc():
    subprocess.run(["docker", "rm", "-f", "sid-pc"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def pc_platform():
    arch = "arm64" if host_platform.machine().lower() in ("arm64", "aarch64") else "amd64"
    return os.environ.get("SID_PC_PLATFORM") or f"linux/{arch}"


def ensure_pc_image():
    subprocess.run(["docker", "build", "--platform", pc_platform(), "-t", "sid-pc:latest", str(ROOT / "desktop")],
                   check=True)


def write_token(path, token):
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")


def pc_token():
    token_file = DATA / "pcd.token"
    token = ""
    if pc_running():
        env = docker_output(["inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", "sid-pc"])
        token = next((line.removeprefix("SID_PCD_TOKEN=") for line in env.splitlines()
                      if line.startswith("SID_PCD_TOKEN=")), "")
    if not token:
        try:
            token = token_file.read_text().strip()
        except OSError:
            pass
    if not token:
        token = secrets.token_hex(32)
    try:
        existing = token_file.read_text().strip()
    except OSError:
        existing = ""
    if existing != token:
        write_token(token_file, token)
    else:
        os.chmod(token_file, 0o600)
    return token


def pc_port():
    if pc_running():
        published = docker_output([
            "inspect", "-f", "{{range $p, $bindings := .NetworkSettings.Ports}}{{range $bindings}}{{.HostPort}}{{end}}{{end}}",
            "sid-pc",
        ])
        m = re.search(r"\d+", published)
        if m:
            return m.group(0)
    return os.environ.get("SID_PCD_PORT") or "8765"


def pc_limits():
    cpus = os.environ.get("SID_PC_CPUS")
    if not cpus:
        available = int(docker_output(["info", "-f", "{{.NCPU}}"]) or 16)
        cpus = str(min(available, 16))
    memory = os.environ.get("SID_PC_MEMORY")
    if not memory:
        available = int(docker_output(["info", "-f", "{{.MemTotal}}"]) or 34359738368)
        memory = str(min(available, 34359738368))
    return cpus, memory


def start_pc():
    if pc_running():
        return
    remove_pc()
    cpus, memory = pc_limits()
    port = os.environ.get("SID_PCD_PORT") or "8765"
    token = pc_token()
    args = [
        "docker", "run", "-d", "--name", "sid-pc", "--restart", "unless-stopped", "--init",
        "--user", f"{os.getuid()}:{os.getgid()}", "--shm-size", "2g", "--platform", pc_platform(),
        "--cpus", cpus, "--memory", memory, "--security-opt", "no-new-privileges",
        "-e", "TZ=Asia/Tokyo", "-v", f"{ROOT}/pchome:/home/sid", "-v", f"{ROOT}/data/pcsock:/run/sid",
        "-e", f"SID_PCD_PORT={port}", "-e", f"SID_PCD_TOKEN={token}", "-p", f"127.0.0.1:{port}:{port}",
        "sid-pc:latest",
    ]
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode:
        raise RuntimeError("failed to start sid-pc: " + p.stderr.replace(token, "<redacted>")[-1000:])


# ---- Android SDK and emulator ----
def executable(path):
    return path.is_file() and os.access(path, os.X_OK)


def android_home():
    if os.environ.get("SID_ANDROID_HOME"):
        return os.environ["SID_ANDROID_HOME"]
    home = Path.home()
    for candidate in (
        Path("/opt/homebrew/share/android-commandlinetools"),
        Path("/usr/local/share/android-commandlinetools"),
        home / "Library/Android/sdk",
    ):
        if executable(candidate / "emulator/emulator") or executable(candidate / "cmdline-tools/latest/bin/sdkmanager"):
            return str(candidate)
    return str(ROOT / "sdk")


def android_env(home):
    return {
        **os.environ,
        "ANDROID_HOME": home,
        "ANDROID_SDK_ROOT": home,
        "ANDROID_AVD_HOME": str(ROOT / "avd"),
    }


EMULATOR_CONSOLE_PORT_MIN = 5554
EMULATOR_CONSOLE_PORT_MAX = 5584


def loopback_port_free(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def emulator_port_pair_free(port):
    return loopback_port_free(port) and loopback_port_free(port + 1)


def choose_emulator_port():
    requested = os.environ.get("SID_EMULATOR_PORT")
    if requested:
        try:
            port = int(requested)
        except ValueError:
            raise RuntimeError(f"invalid SID_EMULATOR_PORT: {requested}")
        if port % 2 or not EMULATOR_CONSOLE_PORT_MIN <= port <= EMULATOR_CONSOLE_PORT_MAX:
            raise RuntimeError(
                "SID_EMULATOR_PORT must be an even Android emulator console port "
                f"from {EMULATOR_CONSOLE_PORT_MIN} to {EMULATOR_CONSOLE_PORT_MAX}")
        if not emulator_port_pair_free(port):
            raise RuntimeError(f"Android emulator port pair {port}/{port + 1} is already in use")
        return port
    for port in range(EMULATOR_CONSOLE_PORT_MIN, EMULATOR_CONSOLE_PORT_MAX + 1, 2):
        if emulator_port_pair_free(port):
            return port
    raise RuntimeError(
        f"no free Android emulator console port pair from {EMULATOR_CONSOLE_PORT_MIN} to {EMULATOR_CONSOLE_PORT_MAX}")


def emulator_console_port():
    pid = pid_from_file(DATA / "emulator.pid")
    if pid is None:
        return 5554
    command = output(["ps", "-p", str(pid), "-o", "command="])
    match = re.search(r"(?:^|\s)-port\s+(\d+)(?:\s|$)", command)
    return int(match.group(1)) if match else 5554


def emulator_serial():
    return f"emulator-{emulator_console_port()}"


def avd_system_image(avd_home):
    try:
        lines = (avd_home / "sid.avd" / "config.ini").read_text().splitlines()
    except OSError:
        return ""
    for line in lines:
        if line.startswith("image.sysdir.") and "=" in line:
            image = line.split("=", 1)[1].strip().strip("/")
            if image:
                return image
    return ""


def sdk_package_for_image(image):
    return ";".join(part for part in image.split("/") if part)


def avd_image_missing(home, avd_home):
    image = avd_system_image(avd_home)
    return bool(image) and not (Path(home) / image / "system.img").is_file()


def setup_android():
    home = android_home()
    avd_home = ROOT / "avd"
    env = android_env(home)
    image_missing = avd_image_missing(home, avd_home)
    if not executable(Path(home) / "emulator/emulator") or not (avd_home / "sid.avd").is_dir() or image_missing:
        setup_env = {**env, "SID_ROOT": str(ROOT)}
        if image_missing:
            setup_env["SID_ANDROID_IMAGE"] = sdk_package_for_image(avd_system_image(avd_home))
        subprocess.run(["bash", str(ROOT / "docker/setup-sdk.sh")], env=setup_env, check=True)
        if image_missing and avd_image_missing(home, avd_home):
            raise RuntimeError(f"Android system image is not installed in {home}: {avd_system_image(avd_home)}")
    proto = DATA / "proto"
    proto.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, "-m", "grpc_tools.protoc", "-I", str(Path(home) / "emulator/lib"),
        f"--python_out={proto}", f"--grpc_python_out={proto}", "emulator_controller.proto",
    ], check=True)


def discovery_file(pid):
    return Path.home() / "Library/Caches/TemporaryItems/avd/running" / f"pid_{pid}.ini"


def emulator_token():
    if not emulator_alive():
        return ""
    pid = pid_from_file(DATA / "emulator.pid")
    if pid is None:
        return ""
    token = ""
    try:
        for line in discovery_file(pid).read_text().splitlines():
            if line.startswith("grpc.token="):
                token = line.removeprefix("grpc.token=")
    except OSError:
        pass
    if token:
        write_token(DATA / "emulator-grpc.token", f"{pid}\n{process_stamp(pid)}\n{token}")
        return token
    try:
        cached = (DATA / "emulator-grpc.token").read_text().splitlines()
    except OSError:
        return ""
    if len(cached) == 3 and cached[0] == str(pid) and cached[1] == process_stamp(pid):
        return cached[2]
    return ""


def parse_emulator_target(log):
    matches = re.findall(r"Started GRPC server at ([^,]*),", log)
    return matches[-1] if matches else "localhost:8554"


def emulator_target():
    try:
        return parse_emulator_target((DATA / "emulator.log").read_text(errors="replace"))
    except OSError:
        return "localhost:8554"


def start_emulator():
    if emulator_alive():
        return
    for path in (DATA / "emulator.pid", DATA / "emulator.pid.start"):
        path.unlink(missing_ok=True)
    for lock in (ROOT / "avd/sid.avd").glob("*.lock"):
        lock.unlink(missing_ok=True)
    rotate_log(DATA / "emulator.log")
    prune_logs("emulator")
    home = Path(android_home())
    env = android_env(str(home))
    subprocess.run([str(home / "platform-tools/adb"), "start-server"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, env=env)
    log_path = DATA / "emulator.log"
    port = choose_emulator_port()
    with open(log_path, "ab", buffering=0) as log:
        process = subprocess.Popen([
            str(home / "emulator/emulator"), "-avd", "sid", "-port", str(port), "-grpc", "auto", "-grpc-use-token",
            "-no-window", "-no-audio", "-no-boot-anim", "-no-snapshot", "-no-metrics", "-gpu",
            os.environ.get("SID_EMULATOR_GPU", "host"), "-feature", "-Vulkan", "-timezone", "Asia/Tokyo",
            "-change-locale", "ja-JP",
        ], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    write_pid_file(DATA / "emulator.pid", process.pid)
    discovery = discovery_file(process.pid)
    for _ in range(100):
        try:
            advertised = discovery.read_text(errors="replace") if discovery.exists() else ""
        except OSError:
            advertised = ""
        if "grpc.token=" in advertised:
            return
        if process.poll() is not None:
            print("Android emulator failed to start; last log lines:", file=sys.stderr)
            print_log_tail(log_path)
            raise RuntimeError("Android emulator failed to start")
        time.sleep(0.2)
    raise RuntimeError("Android emulator did not advertise its gRPC token")


# ---- SID server ----
def server_env(grpc_token, pc_port_value, pc_token_value, android_home_value, android_serial_value, llm_key=None):
    env = os.environ.copy()
    port = env.get("SID_PORT", "8620")
    ip = env.get("SID_BIND_HOST", "")
    name = env.get("SID_HOST_NAME", "")
    fqdn = env.get("SID_HOST_FQDN", "")
    if not ip:
        raise RuntimeError("SID_BIND_HOST must be the host Tailscale IPv4 address")
    if llm_key is None:
        llm_key = env.get("SID_LLM_KEY", "")
    env.update({
        "ANDROID_HOME": android_home_value,
        "ANDROID_SDK_ROOT": android_home_value,
        "ANDROID_AVD_HOME": str(ROOT / "avd"),
        "SID_PORT": port,
        "SID_BIND_HOST": ip,
        "SID_LLM_KEY": llm_key,
        "SID_COMPACT_TOKENS": env.get("SID_COMPACT_TOKENS", "65536"),
        "SID_LLM_URL": env.get("SID_LLM_URL", "http://127.0.0.1:8101/v1"),
        "SID_MODEL": env.get("SID_MODEL", "deepseek-v4.1-flash"),
        "SID_ALLOWED_HOSTS": f"{ip}:{port},{name}:{port},{fqdn}:{port}",
        "SID_PC_URL": f"http://127.0.0.1:{pc_port_value}",
        "SID_PC_TOKEN": pc_token_value,
        "SID_GRPC_TARGET": env.get("SID_GRPC_TARGET") or emulator_target(),
        "SID_GRPC_TOKEN": grpc_token,
        "SID_ANDROID_SERIAL": android_serial_value,
        "GRPC_ENABLE_FORK_SUPPORT": "0",
        "PATH": str(Path(android_home_value) / "platform-tools") + os.pathsep + env.get("PATH", ""),
    })
    return env


def start_server(llm_key=None):
    if server_alive():
        return
    grpc_token = emulator_token()
    if not grpc_token:
        raise RuntimeError("Android emulator gRPC token is not available")
    rotate_log(DATA / "server.log")
    prune_logs("server")
    log_path = DATA / "server.log"
    env = server_env(grpc_token, pc_port(), pc_token(), android_home(), emulator_serial(), llm_key)
    with open(log_path, "ab", buffering=0) as log:
        process = subprocess.Popen([sys.executable, "-u", str(ROOT / "sid/server.py")], stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    write_pid_file(DATA / "server.pid", process.pid)
    time.sleep(1)
    if process.poll() is not None:
        print("SID server failed to start; last log lines:", file=sys.stderr)
        print_log_tail(log_path)
        raise RuntimeError("SID server failed to start")


# ---- watchdog: restarts the host processes when they die ----
def watchdog_alive():
    return pid_matches(DATA / "watchdog.pid", "mac_launcher.py watchdog")


def watchdog_log(message):
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} watchdog: {message}", flush=True)


def watchdog_step(llm_key=None):
    """One supervision pass. The emulator allocates a new gRPC port and token every time it
    starts, so the server cannot survive an emulator restart: it goes down with it."""
    if emulator_alive():
        if not server_alive():
            watchdog_log("the server is down; restarting it")
            start_server(llm_key)
        return
    watchdog_log("the emulator is down; restarting it and the server")
    start_emulator()
    if server_alive():
        signal_pid_file(DATA / "server.pid", signal.SIGTERM)
        stop_pid_file(DATA / "server.pid", server_alive)
    start_server(llm_key)


def watchdog_loop(llm_key=None):
    pid = pid_from_file(DATA / "watchdog.pid")
    if watchdog_alive() and pid is not None and pid != os.getpid():
        return  # another watchdog is already supervising
    write_pid_file(DATA / "watchdog.pid", os.getpid())
    while True:
        time.sleep(5)
        try:
            watchdog_step(llm_key)
        except Exception as e:  # the supervisor must not die together with the supervised
            watchdog_log(f"error: {type(e).__name__}: {e}")


def start_watchdog(llm_key=None):
    if watchdog_alive():
        return
    rotate_log(DATA / "watchdog.log")
    prune_logs("watchdog")
    env = os.environ.copy()
    if llm_key is not None:
        env["SID_LLM_KEY"] = llm_key
    with open(DATA / "watchdog.log", "ab", buffering=0) as log:
        process = subprocess.Popen([sys.executable, "-u", str(ROOT / "sid/mac_launcher.py"), "watchdog"],
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   env=env, start_new_session=True)
    write_pid_file(DATA / "watchdog.pid", process.pid)


def stop_processes():
    if watchdog_alive():
        signal_pid_file(DATA / "watchdog.pid", signal.SIGTERM)
    stop_pid_file(DATA / "watchdog.pid", watchdog_alive)  # first, or it restarts what stop kills
    if server_alive():
        signal_pid_file(DATA / "server.pid", signal.SIGTERM)
    if emulator_alive():
        home = android_home()
        adb = Path(home) / "platform-tools/adb"
        try:
            stopped = subprocess.run([str(adb), "-s", emulator_serial(), "emu", "kill"], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, env=android_env(home))
            adb_failed = stopped.returncode != 0
        except OSError:
            adb_failed = True
        if adb_failed:
            signal_pid_file(DATA / "emulator.pid", signal.SIGTERM)
    stop_pid_file(DATA / "server.pid", server_alive)
    stop_pid_file(DATA / "emulator.pid", emulator_alive)


# ---- commands ----
def ensure_directories():
    for path in (ROOT / "pchome", DATA / "pcsock", ROOT / "avd"):
        path.mkdir(parents=True, exist_ok=True)


def host_url():
    port = os.environ.get("SID_PORT", "8620")
    ip = os.environ.get("SID_BIND_HOST", "")
    fqdn = os.environ.get("SID_HOST_FQDN", "")
    return f"http://{fqdn}:{port}/  (http://{ip}:{port}/)"


def start(llm_key=None):
    ensure_directories()
    setup_android()
    ensure_pc_image()
    start_pc()
    start_emulator()
    start_server(llm_key)
    start_watchdog(llm_key)
    print("SID: " + host_url())


def stop():
    stop_processes()
    remove_pc()


def restart_pc(llm_key=None):
    if server_alive() and not os.environ.get("SID_BIND_HOST"):
        raise RuntimeError("Tailscale IPv4 address not found; restart-pc would restart the SID server")
    ensure_pc_image()
    port_before, token_before = pc_port(), pc_token()
    remove_pc()
    ensure_directories()
    start_pc()
    if not server_alive():
        return
    if pc_port() == port_before and pc_token() == token_before:
        return  # the server still reaches the PC the same way: keep the conversation
    signal_pid_file(DATA / "server.pid", signal.SIGTERM)
    stop_pid_file(DATA / "server.pid", server_alive)
    if not watchdog_alive():  # otherwise the watchdog brings the server back within seconds
        start_server(llm_key)


def logs():
    rc = subprocess.run(["tail", "-f", str(DATA / "emulator.log"), str(DATA / "server.log")]).returncode
    return 128 - rc if rc < 0 else rc


def status():
    print(f"emulator: {'running' if emulator_alive() else 'stopped'}", flush=True)
    print(f"server: {'running' if server_alive() else 'stopped'}", flush=True)
    print(f"watchdog: {'running' if watchdog_alive() else 'stopped'}", flush=True)
    subprocess.run(["docker", "ps", "-a", "--filter", "name=^sid-pc$"])
    port = os.environ.get("SID_PORT", "8620")
    ip = os.environ.get("SID_BIND_HOST", "")
    if ip:
        try:
            with urllib.request.urlopen(f"http://{ip}:{port}/state", timeout=5) as response:
                print(response.read().decode().strip())
        except (OSError, urllib.error.URLError):
            pass


def main(argv):
    action = argv[0] if argv else "start"
    # The server needs the key, but the emulator, Docker and SDK tools do not.
    llm_key = os.environ.pop("SID_LLM_KEY", None)
    try:
        if action == "start":
            start(llm_key)
        elif action == "stop":
            stop()
        elif action == "restart":
            stop_processes()
            start(llm_key)
        elif action == "restart-pc":
            restart_pc(llm_key)
        elif action == "watchdog":  # internal: the supervisor process started by start
            watchdog_loop(llm_key)
        elif action == "logs":
            return logs()
        elif action == "status":
            status()
        else:
            print("usage: run.sh [start|stop|restart|restart-pc|logs|status]", file=sys.stderr)
            return 2
    except (RuntimeError, subprocess.CalledProcessError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
