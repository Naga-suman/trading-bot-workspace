"""Start, check and stop the trading-bot services on this PC.

    python run.py                  start everything, show the status and the next steps
    python run.py start kite ui    start only these (services already running are left alone)
    python run.py status           show the status and the next steps
    python run.py stop [names]     stop everything, or only these
    python run.py restart [names]  stop, then start
    python run.py token <value>    connect Kite by hand: the request_token, or the whole URL
                                   Zerodha sent you to

Names: kite, ui, analysis, logs, ai, news. Settings come from .env in this folder.
The services keep running after this script ends. Their output goes to logs\\<name>.log.
Uses only the Python standard library, so any Python 3.10+ can run it.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parent
LOGS = ROOT / "logs"
PID_FILE = LOGS / "pids.json"
LOW_MEMORY_GB = 2.5
# Local calls only, so never go through a system proxy.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- settings
def read_env() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.exists():
        sys.exit(f"Missing {path}. Every service reads its settings from it.")
    env = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = re.match(r"\s*([A-Za-z_]\w*)\s*=\s*(.*?)\s*$", line)
        if match:
            value = match[2]
            if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
                value = value[1 : value.find(value[0], 1)]
            else:
                value = re.sub(r"(^|\s)#.*$", "", value).strip()
            env[match[1]] = value
    return env


ENV = read_env()


def port_of(name: str, default: int) -> int:
    return urlsplit(ENV.get(name, "")).port or default


@dataclass(frozen=True)
class Service:
    name: str
    folder: str
    port: int
    timeout: int  # seconds to wait for it to answer

    @property
    def url(self) -> str:
        # Vite listens on "localhost", which can mean ::1 only; uvicorn listens on 127.0.0.1.
        return f"http://{'localhost' if self.name == 'ui' else '127.0.0.1'}:{self.port}"

    @property
    def log(self) -> Path:
        return LOGS / f"{self.name}.log"


# In start order. Kite is first because the others call it; news is last because it needs the most memory.
SERVICES = {
    s.name: s
    for s in (
        Service("kite", "kite-connect-analysis", port_of("KITE_API_URL", 8001), 90),
        Service("ui", "trading-bot-ui", int(ENV.get("UI_PORT") or 5173), 60),
        Service("analysis", "analysis-service", port_of("ANALYSIS_API_URL", 8002), 90),
        Service("logs", "logging-service", port_of("LOGGING_API_URL", 8003), 90),
        Service("ai", "ai-trade-decision-service", port_of("AI_API_URL", 8090), 120),
        Service("news", "news-signals", port_of("NEWS_API_URL", 8081), 300),
    )
}
UI_URL = SERVICES["ui"].url


# ---------------------------------------------------------------- Windows helpers
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]


def created_at(pid: int) -> int | None:
    """When a running process was created, or None if it is gone.

    Windows reuses process ids, so the id alone does not prove a process is ours.
    """
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        code, times = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        if not kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return None
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


def free_memory_gb() -> float:
    class Status(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "free", "tpage", "fpage", "tvirt", "fvirt", "ext")
        ]

    status = Status(length=ctypes.sizeof(Status))
    kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.free / 1024**3


# ---------------------------------------------------------------- processes
def load_pids() -> dict[str, dict[str, int]]:
    try:
        return json.loads(PID_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_pid(name: str, pid: int | None) -> None:
    pids = load_pids()
    pids.pop(name, None)
    if pid is not None:
        pids[name] = {"pid": pid, "created": created_at(pid) or 0}
    PID_FILE.write_text(json.dumps(pids, indent=2))


def our_pid(name: str) -> int | None:
    """The process this script started for a service, if it is still running."""
    entry = load_pids().get(name)
    return entry["pid"] if entry and created_at(entry["pid"]) == entry["created"] else None


def find_node() -> str:
    """Vite 7 needs Node 20.19+ or 22.12+, which may not be the version nvm has active."""
    nvm = Path(os.environ.get("NVM_HOME") or Path.home() / "AppData/Local/nvm")
    found = []
    for exe in ["node", *map(str, nvm.glob("v*/node.exe"))]:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        match = re.match(r"v(\d+)\.(\d+)", out)
        if match:
            version = (int(match[1]), int(match[2]))
            if (20, 19) <= version < (21, 0) or version >= (22, 12):
                if exe == "node":
                    return exe
                found.append((version, exe))
    if not found:
        raise RuntimeError("needs Node 20.19+ or 22.12+ (nvm install 22.18.0)")
    return max(found)[1]


def command(service: Service) -> list[str]:
    folder = ROOT / service.folder
    if service.name == "ui":
        vite = folder / "node_modules/vite/bin/vite.js"
        if not vite.exists():
            raise RuntimeError(f"packages are not installed: run npm install in {service.folder}")
        return [find_node(), str(vite)]
    python = folder / ".venv/Scripts/python.exe"
    if not python.exists():
        raise RuntimeError(f"no .venv in {service.folder}: see its README")
    return [str(python), "-m", "uvicorn", "app.main:app", "--port", str(service.port)]


def launch(service: Service) -> subprocess.Popen:
    if service.log.exists():
        service.log.replace(service.log.with_suffix(".previous.log"))
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    with service.log.open("wb") as log:
        return subprocess.Popen(
            command(service),
            cwd=ROOT / service.folder,
            env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"},
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )


# ---------------------------------------------------------------- checks
def call(url: str, *, key: bool = False, body: dict | None = None, timeout: float = 15) -> tuple[int | None, Any]:
    """(status code, parsed body). The code is None when nothing answered."""
    request = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    if key:
        request.add_header("X-API-Key", ENV.get("SERVICE_API_KEY", ""))
    try:
        with HTTP.open(request, timeout=timeout) as response:
            code, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        code, raw = exc.code, exc.read()
    except (OSError, ValueError):
        return None, None
    try:
        return code, json.loads(raw)
    except ValueError:
        return code, raw.decode("utf-8", "replace")


def is_this_service(service: Service, code: int | None, body: Any) -> bool:
    """Another program may hold the port, so look at what the answer contains."""
    if code is None:
        return False
    if service.name == "ui":
        return "/@vite/client" in str(body)
    return isinstance(body, dict) and "status" in body and ("app" in body or "checks" in body)


def health(service: Service, timeout: float = 15) -> tuple[int | None, Any]:
    return call(service.url + ("/" if service.name == "ui" else "/health"), timeout=timeout)


def check(service: Service) -> tuple[str, str]:
    """(state, detail) for the status table."""
    code, body = health(service)
    if code is None:
        if our_pid(service.name):
            return "NOT READY", f"running but not answering; see logs\\{service.log.name}"
        return "STOPPED", f"see logs\\{service.log.name}" if service.log.exists() else ""
    if not is_this_service(service, code, body):
        return "PORT TAKEN", f"another program is using port {service.port}"
    if service.name == "ui":
        return "OK", ""
    notes = []
    checks = body.get("checks") or {}
    for part in ("postgres", "database", "pgvector", "redis", "scheduler"):
        value = checks.get(part)
        if value and not str(value).startswith("ok"):
            notes.append(f"{part}: {value}")
    if service.name == "logs" and checks.get("last_error"):
        notes.append(checks["last_error"])
    if service.name == "ai":
        notes.append(f"{checks.get('ai_voters', 0)} AI models")
        notes.append("dry run, no real orders" if checks.get("dry_run") else "LIVE: can place real orders")
        notes += checks.get("warnings") or []
    return {"ok": "OK", "degraded": "WARNING"}.get(body["status"], "UNHEALTHY"), "; ".join(notes)


def kite_login() -> tuple[str, str]:
    """(state, detail): CONNECTED, LOGIN NEEDED, BAD KEY or UNKNOWN."""
    code, body = call(SERVICES["kite"].url + "/api/v1/user/profile", key=True, timeout=30)
    detail = str(body.get("detail") or "") if isinstance(body, dict) else ""
    if code == 200:
        return "CONNECTED", ""
    if code == 401 and "missing API key" in detail:
        return "BAD KEY", "the Kite service refused SERVICE_API_KEY; restart it if you changed .env"
    if code in (401, 403, 502):
        return "LOGIN NEEDED", "Zerodha needs a new login every morning"
    return "UNKNOWN", detail or "the Kite service did not answer"


# ---------------------------------------------------------------- commands
def start(services: list[Service]) -> None:
    LOGS.mkdir(exist_ok=True)
    free = free_memory_gb()
    if free < LOW_MEMORY_GB and any(s.name == "news" for s in services):
        print(f"Low memory: {free:.1f} GB free. news alone can need about 1.5 GB, so this may be slow.")
        print("Close what you don't need, or leave news out: python run.py start kite ui analysis logs ai\n")
    for service in services:
        print(f"  {service.name:<9} ", end="", flush=True)
        print(start_one(service), flush=True)


def start_one(service: Service) -> str:
    code, body = health(service, timeout=5)
    if is_this_service(service, code, body):
        return "already running"
    if code is not None:
        return f"NOT STARTED: another program is using port {service.port}"
    if our_pid(service.name):
        return "already started, but not answering yet"
    try:
        process = launch(service)
    except (RuntimeError, OSError) as exc:
        return f"NOT STARTED: {exc}"
    save_pid(service.name, process.pid)
    began = time.monotonic()
    while time.monotonic() - began < service.timeout:
        if process.poll() is not None:
            save_pid(service.name, None)
            return f"FAILED: it exited with code {process.returncode}\n{log_tail(service)}"
        code, body = health(service, timeout=5)
        if is_this_service(service, code, body):
            return f"started in {time.monotonic() - began:.0f}s"
        time.sleep(1)
    return f"no answer after {service.timeout}s; it is still running, so check the status again shortly"


def log_tail(service: Service, lines: int = 8) -> str:
    text = service.log.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(f"      | {line}" for line in text[-lines:])


def stop(services: list[Service]) -> None:
    for service in reversed(services):
        pid = our_pid(service.name)
        if pid:
            # /T: a venv's python.exe runs the real Python as a child process.
            done = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
            if done.returncode == 0:
                save_pid(service.name, None)
                result = "stopped"
            else:
                result = f"could not stop it: {done.stderr.strip()}"
        elif is_this_service(service, *health(service, timeout=5)):
            result = "running, but not started by this script: stop it in its own window"
        else:
            result = "not running"
        print(f"  {service.name:<9} {result}")


def show_status() -> bool:
    """Print the table and the next steps. True when every service is up."""
    states = {}
    print(f"\n  {'SERVICE':<9} {'STATUS':<13} {'ADDRESS':<24} DETAILS")
    print("  " + "-" * 76)
    for service in SERVICES.values():
        states[service.name], detail = check(service)
        print(f"  {service.name:<9} {states[service.name]:<13} {service.url:<24} {detail}")
    up = {name for name, state in states.items() if state in ("OK", "WARNING")}
    login, detail = kite_login() if "kite" in up else ("UNKNOWN", "the Kite service is not running")
    print(f"\n  Zerodha login: {login}" + (f" ({detail})" if detail else ""))

    print("\nNEXT STEPS")
    steps = []
    down = [name for name in SERVICES if name not in up]
    if down:
        steps.append(
            f"Not running: {', '.join(down)}. Start with: python run.py restart {' '.join(down)}\n"
            "     If one fails again, its log in the logs folder says why."
        )
    if login == "CONNECTED":
        steps.append(f"Nothing to log in to. Open {UI_URL}")
    elif login == "BAD KEY":
        steps.append("Run: python run.py restart kite")
    elif {"kite", "ui"} <= up:
        steps.append(
            f"Open {UI_URL} and sign in.\n"
            "     Access key: the SERVICE_API_KEY value in .env. Tick \"Remember on this device\"."
        )
        step = (
            "Open this link in the same browser and log in to Zerodha:\n"
            f"     https://kite.zerodha.com/connect/login?v=3&api_key={ENV.get('KITE_API_KEY', '')}"
        )
        if "ai" in up:
            minutes = int(ENV.get("MAX_DATA_RETRIES") or 5) * int(ENV.get("DATA_RETRY_MINUTES") or 3)
            step += f"\n     Do it soon: without Kite prices, the AI service drops an alert after about {minutes} minutes."
        steps.append(step)
        steps.append(
            "Zerodha sends you back to the UI, which takes the token and shows \"Kite connected\".\n"
            f"     This needs the app's Redirect URL at developers.kite.trade to be {UI_URL}/kite/callback\n"
            "     If you land on another page, copy its whole address within a few minutes and run:\n"
            '     python run.py token "<address>"'
        )
        steps.append("Confirm it worked: python run.py status")
    for number, step in enumerate(steps, 1):
        print(f"  {number}. {step}")
    print("\n  Stop everything: python run.py stop")
    return not down


def submit_token(value: str) -> bool:
    token = parse_qs(urlsplit(value).query).get("request_token", [""])[0] if "://" in value else value.strip()
    if not token:
        print("That address has no request_token in it. Log in to Zerodha again and copy the new address.")
        return False
    code, body = call(SERVICES["kite"].url + "/api/v1/auth/session", key=True, body={"request_token": token}, timeout=30)
    if code == 200:
        print("Kite connected.")
        return True
    if code is None:
        print("The Kite service did not answer. Start it: python run.py start kite")
    else:
        reason = body.get("detail") if isinstance(body, dict) else body
        print(f"Kite refused the token: {reason}\nA token works once and only for a few minutes. Log in again for a new one.")
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="start", choices=["start", "status", "stop", "restart", "token"])
    parser.add_argument("values", nargs="*", metavar="name", help="service names, or the token")
    args = parser.parse_args()

    if args.command == "token":
        if len(args.values) != 1:
            parser.error('token needs one value, in quotes: python run.py token "<address>"')
        return 0 if submit_token(args.values[0]) else 1
    unknown = [v for v in args.values if v not in SERVICES]
    if unknown:
        parser.error(f"unknown service: {', '.join(unknown)} (choose from {', '.join(SERVICES)})")
    chosen = [s for s in SERVICES.values() if not args.values or s.name in args.values]

    if args.command in ("stop", "restart"):
        print("Stopping")
        stop(chosen)
        if args.command == "stop":
            return 0
    if args.command in ("start", "restart"):
        print("Starting")
        start(chosen)
    return 0 if show_status() else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nInterrupted. Services already started keep running: python run.py status")
        sys.exit(130)
