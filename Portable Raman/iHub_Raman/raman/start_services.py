"""Start the local Portable Raman web and messaging infrastructure on Windows."""
import http.client
import ntpath
import os
from pathlib import Path
import subprocess
import time


DOCKER = Path(r"D:\Program Files\Docker\resources\bin\docker.exe")
DESKTOP = Path(r"D:\Program Files\Docker\Docker Desktop.exe")
PLATFORM = Path(r"D:\PCL\PCL_iHub_Local\platform")
ROOT = Path(__file__).resolve().parents[2]
STACK = ROOT / "Portable_Raman_Docker"
PROJECT_PATH = "/hub/project/00000000-0000-4000-8000-000000000001"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# The existing Nginx server resolves these shared upstreams on startup.
# Do not run project initialization jobs or other instruments' workers.
FOUNDATION = ("ihub-database", "ihub-redis", "ihub-broker")
UPSTREAMS = ("ihub-server", "ihub-ui", "ihub-marketplace", "ihub-docs",
             "ihub-mcp", "ihub-keycloak", "ihub-jupyterhub")
PROXY = ("ihub-nginx",)
DEDICATED = ("portable-raman-broker", "portable-raman-orchestrator", "portable-raman-ui")
HEALTH = {"ihub-database", "ihub-broker", "ihub-server", *DEDICATED}
OWNERS = {name: ("ihub-services", PLATFORM) for name in FOUNDATION + UPSTREAMS + PROXY}
OWNERS.update({name: ("portable-raman", STACK) for name in DEDICATED[:2]})
OWNERS[DEDICATED[2]] = ("portable-raman-ui", ROOT / "Portable_Raman_UI")
FORMAT = ('{{.Names}}|{{.State}}|{{.Status}}|{{.Label "com.docker.compose.project"}}|'
          '{{.Label "com.docker.compose.project.working_dir"}}')


def _run(args, env, *, timeout=20, optional=False):
    try:
        process = subprocess.run(args, env=env, cwd=STACK, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 encoding="utf-8", errors="replace", timeout=timeout,
                                 creationflags=HIDDEN)
    except subprocess.TimeoutExpired:
        if optional:
            return ""
        raise RuntimeError(f"{Path(args[0]).name} timed out. Check Docker Desktop.") from None
    except OSError as exc:
        raise RuntimeError(f"Could not run {args[0]} from {STACK}. {exc}") from None
    if process.returncode:
        if optional:
            return ""
        # Avoid echoing environment or resolved Compose output from subprocesses.
        raise RuntimeError(f"{Path(args[0]).name} exited with code {process.returncode}. "
                           f"Check Docker Desktop and {STACK / 'Start_Services.cmd'}.")
    return process.stdout.strip()


def local_context():
    env = os.environ.copy()
    if env.get("DOCKER_HOST"):
        raise RuntimeError("Clear DOCKER_HOST and select the local Docker Desktop Linux context.")
    for key in list(env):
        if key.upper().startswith("COMPOSE_"):
            del env[key]
    env["PATH"] = str(DOCKER.parent) + os.pathsep + env.get("PATH", "")
    profile = _run([DOCKER, "context", "inspect", "--format",
                    "{{.Name}}|{{.Endpoints.docker.Host}}"], env)
    name, _, endpoint = profile.partition("|")
    if not name or not endpoint.lower().startswith("npipe:////./pipe/"):
        raise RuntimeError("Select a local Windows named-pipe Docker Desktop context.")
    env["DOCKER_CONTEXT"] = name
    return env


def _local_docker(report):
    env = local_context()
    deadline = time.monotonic() + 180
    started = False
    while True:
        engine = _run([DOCKER, "info", "--format", "{{.OSType}}"], env, timeout=8, optional=True)
        if engine == "linux":
            return env
        if engine:
            raise RuntimeError("Switch Docker Desktop to Linux containers.")
        if not started:
            report("Waiting for Docker Desktop...")
            try:
                startup = None
                if os.name == "nt":
                    startup = subprocess.STARTUPINFO()
                    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    startup.wShowWindow = subprocess.SW_HIDE
                subprocess.Popen([DESKTOP], env=env, creationflags=HIDDEN, startupinfo=startup,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
            except OSError as exc:
                raise RuntimeError(f"Could not start Docker Desktop. {exc}") from None
            started = True
        if time.monotonic() >= deadline:
            raise RuntimeError("Docker Desktop did not start within three minutes.")
        time.sleep(3)


def _inventory(env):
    rows = {}
    for line in _run([DOCKER, "ps", "-a", "--format", FORMAT], env).splitlines():
        fields = line.split("|", 4)
        if len(fields) != 5:
            raise RuntimeError("Could not read local Docker container status.")
        name, state, status, owner, directory = fields
        if name not in OWNERS:
            continue
        project, folder = OWNERS[name]
        if owner != project or ntpath.normcase(ntpath.normpath(directory)) != ntpath.normcase(str(folder)):
            raise RuntimeError(f"Unexpected Compose project or installation folder for {name}.")
        if state not in ("created", "exited", "running", "restarting"):
            raise RuntimeError(f"Check {name} in Docker Desktop. Its state is {state}.")
        rows[name] = state, "(healthy)" in status
    return rows


def _ready(rows, name):
    state, healthy = rows.get(name, ("missing", False))
    return state == "running" and (name not in HEALTH or healthy)


def _wait_for(env, rows, names):
    deadline = time.monotonic() + 120
    while pending := [name for name in names if not _ready(rows, name)]:
        if time.monotonic() >= deadline:
            raise RuntimeError("Containers did not become ready. Check " + ", ".join(pending) + ".")
        time.sleep(2)
        rows = _inventory(env)
    return rows


def _http_ready(path, *, project=False):
    # Probe the loopback listener directly. Never follow sign-in redirects or use a proxy.
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=3)
    try:
        conn.request("GET", path, headers={"Host": "localhost:8080"})
        response = conn.getresponse()
        if project:
            return (response.getheader("X-Portable-Raman-UI") == "1"
                    and response.status in (200, 302, 303, 307, 308))
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def ensure_services(report=print):
    """Bring up missing Portable Raman services and resume stopped shared prerequisites."""
    report("Checking local Docker Desktop...")
    env = _local_docker(report)
    rows = _inventory(env)
    missing = [name for name in FOUNDATION + UPSTREAMS + PROXY if name not in rows]
    if missing:
        raise RuntimeError("Local iHub installation is incomplete. Missing " + ", ".join(missing) + ".")
    report("Checking Portable Raman broker, orchestrator and project UI...")
    if any(name not in rows or rows[name][0] in ("created", "exited") for name in DEDICATED):
        report("Starting Portable Raman services...")
        cmd = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "cmd.exe"
        _run([cmd, "/d", "/c", "Start_Services.cmd"], env, timeout=200)
        rows = _inventory(env)
    rows = _wait_for(env, rows, DEDICATED)
    report("Checking shared iHub services...")
    for group in (FOUNDATION, UPSTREAMS, PROXY):
        stopped = [n for n in group if n in rows and rows[n][0] in ("created", "exited")]
        if stopped:
            report("Starting " + ", ".join(stopped) + "...")
            _run([DOCKER, "start", *stopped], env, timeout=90)
            rows = _inventory(env)
        rows = _wait_for(env, rows, group)
    deadline = time.monotonic() + 60
    while not (_http_ready("/api/v1/healthcheck/live") and _http_ready(PROJECT_PATH, project=True)):
        if time.monotonic() >= deadline:
            raise RuntimeError("Check the iHub API and Portable Raman project route on localhost:8080.")
        time.sleep(2)
    report("Portable Raman services are ready.")
