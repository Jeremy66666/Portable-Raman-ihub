"""Raman Intelligence Lab. Local-only HTTP application for completed measurements."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(HOME))
import lab_data as data
from raman.ml_advanced import parse_settings
from raman.session_names import valid_session

NAME = "Raman Intelligence Lab"
PORT = 8767
HOSTS = {f"localhost:{PORT}", f"127.0.0.1:{PORT}"}
STATION = data.ROOT / "Portable_Raman_Environment" / "Scripts" / "python.exe"
RUNS = HOME / "runs"
WORKER = HOME / "lab_worker.py"
FILES = {"index.html": "text/html", "lab.css": "text/css", "lab.js": "text/javascript",
         "plots.js": "text/javascript", "pages.js": "text/javascript", "icon.svg": "image/svg+xml"}
BODY_LIMIT = 16384
POLICY = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
          "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; "
          "base-uri 'none'; object-src 'none'; form-action 'none'")


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def local_file(path):
    if not path.is_file() or path.resolve(strict=True) != path:
        raise ValueError("Expected a regular local file.")
    return path


class RequestError(Exception):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def unique_keys(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate request fields.")
    return fields


def validate(job):
    if not isinstance(job, dict) or job.keys() - {"action", "selections", "settings"}:
        raise ValueError("Unexpected request fields.")
    action, selections, settings = job.get("action"), job.get("selections", []), job.get("settings", {})
    if not isinstance(settings, dict) or not isinstance(selections, list):
        raise ValueError("Invalid settings or scan list.")
    if action in ("review", "retrain"):
        if selections:
            raise ValueError("The training pipeline uses the 15 frozen grids.")
        parse_settings(json.dumps(settings, allow_nan=False, separators=(",", ":")))
    elif action == "predict":
        if settings or not 1 <= len(selections) <= 3:
            raise ValueError("Prediction requires 1–3 scans and no training settings.")
        available = {s["id"]: s for s in data.catalog()}
        seen = set()
        for item in selections:
            if not isinstance(item, dict) or item.keys() - {"session_id", "truth"}:
                raise ValueError("Invalid scan selection.")
            sid = item.get("session_id")
            if not valid_session(sid) or sid not in available or sid in seen:
                raise ValueError("Select unique completed scans from the catalog.")
            seen.add(sid)
            scan, truth = available[sid], item.get("truth", "Unknown")
            if not scan["eligible"]:
                raise ValueError("Prediction requires calibrated High 300 ms scans.")
            if truth not in ("Unknown", "Methylene_Blue", "R6G", "DI_Water"):
                raise ValueError("Invalid sample label.")
            if scan["training"] and truth not in ("Unknown", scan["label"]):
                raise ValueError("The label differs from the known training label.")
    else:
        raise ValueError("Choose review, retrain or predict.")
    if len(encode(job)) > BODY_LIMIT:
        raise ValueError("Request too large.")


class Jobs:
    """One noninteractive worker at a time. Only the lab's own JSON records are written."""
    def __init__(self):
        self.lock = threading.Lock()
        self.active = None
        self.closing = False
        self.jobs = {}
        RUNS.mkdir(exist_ok=True)
        self.check_storage()
        for path in RUNS.glob("*.json"):
            if not re.fullmatch("[0-9a-f]{32}", path.stem):
                continue
            try:
                job = json.loads(local_file(path).read_bytes())
                if not isinstance(job, dict) or job.get("id") != path.stem or not isinstance(job.get("started"), str):
                    continue
            except (OSError, ValueError):
                continue
            if job.get("status") == "running":
                job.update(status="failed", finished=now(), error="The server stopped before receiving the result.")
                self.save(job)
            self.jobs[job["id"]] = self.summary(job)

    def check_storage(self):
        if not RUNS.is_dir() or RUNS.resolve(strict=True) != RUNS:
            raise ValueError("Use a plain local runs directory.")

    @staticmethod
    def summary(job):
        return {k: v for k, v in job.items() if k != "result"}

    def save(self, job):
        self.check_storage()
        tmp = RUNS / (uuid4().hex + ".tmp")
        with tmp.open("xb") as stream:
            stream.write(encode(job))
        os.replace(tmp, RUNS / (job["id"] + ".json"))
        self.jobs[job["id"]] = self.summary(job)

    def list(self):
        with self.lock:
            return sorted(self.jobs.values(), key=lambda j: j["started"], reverse=True)

    def get(self, key):
        with self.lock:
            if key not in self.jobs:
                raise RequestError(404, "Run not found.")
            if self.jobs[key]["status"] != "completed":
                return self.jobs[key]
            return json.loads(local_file(RUNS / (key + ".json")).read_bytes())

    def start(self, request):
        validate(request)
        with self.lock:
            if self.active or self.closing:
                raise RequestError(409, "A job is in progress or the server is stopping.")
            job = dict(id=uuid4().hex, action=request["action"], status="running", started=now(),
                       finished=None, request=request, progress=[], error=None)
            self.save(job)
            self.active = job["id"]
            threading.Thread(target=self.work, args=(job,), daemon=False).start()
            return dict(job)

    def work(self, job):
        result = None
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        try:
            command = [str(local_file(STATION)), "-I", "-B", "-X", "utf8", str(local_file(WORKER))]
            with subprocess.Popen(command, cwd=HOME, creationflags=flags, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
                with proc.stdin:
                    proc.stdin.write(encode(job["request"]))
                for line in proc.stdout:
                    progress = json.loads(line)
                    if "error" in progress:
                        raise ValueError(progress["error"])
                    if "progress" in progress:
                        with self.lock:
                            job["progress"] = [*job["progress"], progress["progress"]]
                            self.save(job)
                    elif "result" in progress:
                        result = progress["result"]
                if proc.wait() or not isinstance(result, dict) or result.get("action") != job["action"]:
                    raise ValueError("The local analysis worker ended without a valid result.")
            job.update(result=result, status="completed")
        except Exception as exc:
            job.update(status="failed", error=str(exc)[:500] if isinstance(exc, ValueError)
                       else "The local worker failed. Check the Raman environment and run storage.")
        finally:
            with self.lock:
                try:
                    job["finished"] = now()
                    self.save(job)
                except (ValueError, OSError):
                    job.update(status="failed", error="Could not save results in the lab runs directory.")
                    self.jobs[job["id"]] = self.summary(job)
                finally:
                    self.active = None


class Handler(BaseHTTPRequestHandler):
    server_version = "RamanLab"
    sys_version = ""
    timeout = 15

    def log_message(self, *args):
        pass  # Do not log scan names or query strings.

    def respond(self, code, value, mime="application/json"):
        body = value if isinstance(value, bytes) else encode(value)
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self.respond(code, {"error": self.responses.get(code, ("Invalid request",))[0]})

    def body(self):
        if (self.headers.get_all("X-Raman-Lab") != ["1"]
                or self.headers.get_content_type() != "application/json"
                or "Transfer-Encoding" in self.headers):
            raise RequestError(403, "Local JSON requests with the lab header only.")
        sizes = self.headers.get_all("Content-Length", [])
        if len(sizes) != 1 or not re.fullmatch("[0-9]{1,5}", sizes[0]) or not 0 < int(sizes[0]) <= BODY_LIMIT:
            raise RequestError(413, "A small JSON request body is required.")
        return json.loads(self.rfile.read(int(sizes[0])).decode("utf-8"), object_pairs_hook=unique_keys)

    def dispatch(self):
        hosts = self.headers.get_all("Host", [])
        if len(hosts) != 1 or hosts[0].lower() not in HOSTS:
            raise RequestError(403, "Loopback host required.")
        origins = self.headers.get_all("Origin", [])
        if origins and origins != ["http://" + hosts[0].lower()]:
            raise RequestError(403, "Cross-origin access denied.")
        target = urlsplit(self.path)
        if target.scheme or target.netloc or target.fragment:
            raise RequestError(400, "Invalid request path.")
        path, jobs = target.path, self.server.jobs
        if self.command == "POST":
            if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
                raise RequestError(403, "Cross-origin requests are blocked.")
            payload = self.body()
            if path == "/api/runs":
                return self.respond(202, jobs.start(payload))
            if path == "/api/stop":
                if payload != {} or any(k in self.headers for k in ("Origin", "Sec-Fetch-Site", "Referer")):
                    raise RequestError(403, "Use the local command-line stop action.")
                with jobs.lock:
                    if jobs.active:
                        raise RequestError(409, "Wait for the current run to finish.")
                    jobs.closing = True
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return self.respond(200, {"stopping": True})
            raise RequestError(404, "Unknown action.")
        name = "index.html" if path == "/" else path[1:]
        if name in FILES:
            return self.respond(200, local_file(HOME / name).read_bytes(), FILES[name])
        if path == "/api/health":
            value = dict(name=NAME, active=jobs.active)
        elif path == "/api/catalog":
            value = data.catalog()
        elif path in ("/api/spectrum", "/api/mapping"):
            params = parse_qs(target.query, strict_parsing=True, max_num_fields=2, keep_blank_values=True)
            if (params.keys() - {"session", "point"} or any(len(v) != 1 for v in params.values())
                    or not valid_session(params.get("session", [None])[0])):
                raise ValueError("Supply a single valid scan name.")
            sid = params["session"][0]
            if path == "/api/mapping":
                value = data.mapping(sid)
            else:
                point = params.get("point", ["1"])[0]
                if not re.fullmatch("[0-9]{1,3}", point):
                    raise ValueError("Invalid point index.")
                value = data.spectrum(sid, int(point))
        elif path == "/api/history":
            value = data.history()
        elif path == "/api/reference":
            ref = HOME / "ihub_reference.json"
            value = json.loads(local_file(ref).read_bytes()) if ref.exists() else None
        elif path == "/api/runs":
            value = jobs.list()
        elif re.fullmatch(r"/api/runs/[0-9a-f]{32}", path):
            value = jobs.get(path.rsplit("/", 1)[1])
        else:
            raise RequestError(404, "Not found.")
        self.respond(200, value)

    def do_GET(self):
        try:
            self.dispatch()
        except RequestError as exc:
            self.respond(exc.code, {"error": str(exc)})
        except (ConnectionError, TimeoutError):
            pass
        except (ValueError, RecursionError) as exc:
            self.respond(400, {"error": str(exc)[:320]})
        except Exception:
            self.respond(500, {"error": "Unable to read local Raman records. Check the files and environment."})

    do_HEAD = do_POST = do_GET


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    allow_reuse_port = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == "__main__":
    with Server(("127.0.0.1", PORT), Handler) as server:
        server.jobs = Jobs()
        print(f"{NAME}  http://127.0.0.1:{PORT}/", flush=True)
        server.serve_forever()
